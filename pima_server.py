#!/usr/bin/env python3
"""
JSON server module for PIMA alarms.
Uses pima.py to connect and control the alarm.

PIMA is a trademark of PIMA Electronic Systems Ltd, http://www.pima-alarms.com.
This module was built with no affiliation of PIMA Electronic Systems Ltd.

Copyright © 2019 Dror Eiger <droreiger@gmail.com>

This module is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This module is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import argparse
from collections import deque
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import logging
import os
import queue
import signal
import socket
import ssl
import threading
import time

import paho.mqtt.client as mqtt
import pima
from pima_config import Settings, load_settings

VERSION = '2027.01.01'
MAX_PAYLOAD = 4096
STATUS_TTL = 15
COMMAND_TTL = 5
CONFIRMATION_TIMEOUT = 6
RENEWAL_TARGET_SECONDS = 1.6
RENEWAL_MAX_WAIT = 0.2
RENEWAL_PATTERN_MS = 595_740
RENEWAL_TOLERANCE_MS = 20
_settings = Settings()
_pima_server = None
_mqtt_client = None
_mqtt_topics = {}
_commands = queue.Queue(maxsize=8)
_stop = threading.Event()


class CommandError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class RateLimit:
    def __init__(self, limit, period):
        self.limit, self.period = limit, period
        self.events = deque()
        self.lock = threading.Lock()

    def take(self):
        with self.lock:
            now = time.monotonic()
            while self.events and self.events[0] <= now - self.period:
                self.events.popleft()
            if len(self.events) >= self.limit:
                raise CommandError('Command rate limit exceeded.', 429)
            self.events.append(now)


_command_limit = RateLimit(30, 60)
_code_limit = RateLimit(5, 60)


def parse_command(payload):
    if len(payload) > MAX_PAYLOAD:
        raise CommandError('Payload too large.', 413)
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeError, RecursionError):
        raise CommandError('Invalid JSON.') from None
    if not isinstance(value, dict):
        raise CommandError('Expected a JSON object.')
    return value


def validate_command(query, *, from_mqtt=False):
    if not isinstance(query, dict):
        raise CommandError('Expected a command object.')
    command = query.get('command')
    if command == 'status':
        if set(query) != {'command'}:
            raise CommandError('Unexpected status fields.')
        return None, None
    if command != 'arm' or set(query) - {'command', 'mode', 'partitions', 'code'}:
        raise CommandError('Invalid command.')
    mode = query.get('mode')
    if not isinstance(mode, str) or mode.upper() not in pima.Arm.__members__:
        raise CommandError('Invalid arm mode.')
    mode = pima.Arm[mode.upper()]
    parts = query.get('partitions', [1])
    if (not isinstance(parts, list) or not 1 <= len(parts) <= 16
            or any(type(p) is not int or not 1 <= p <= 16 for p in parts)
            or len(set(parts)) != len(parts)):
        raise CommandError('Partitions must be distinct integers from 1 to 16.')
    if mode == pima.Arm.DISARM:
        if not _settings.allow_remote_disarm:
            raise CommandError('Remote disarming is disabled.', 403)
        # Only the MQTT callback may opt in. Never infer the source from JSON.
        if not from_mqtt and not _settings.command_code:
            raise CommandError('Disarming requires a configured command code.', 403)
    if _settings.command_code:
        _code_limit.take()
        code = query.get('code')
        if not isinstance(code, str) or not code.isascii() or not hmac.compare_digest(
                code, _settings.command_code):
            raise CommandError('Invalid command code.', 403)
    return mode, set(parts)


def RunJsonCommand(query):
    """Synchronous internal API with the same code requirements as HTTP."""
    mode, parts = validate_command(query)
    if _pima_server is None:
        raise CommandError('Alarm unavailable.', 503)
    if mode is None:
        return _pima_server.get_status()
    _command_limit.take()
    return _pima_server.arm(mode, parts)


def enqueue_command(query, *, from_mqtt=False):
    mode, parts = validate_command(query, from_mqtt=from_mqtt)
    if mode is None:
        raise CommandError('Only arm commands may be queued.')
    _command_limit.take()
    try:
        # Store only validated values, never the supplied code.
        _commands.put_nowait((time.monotonic(), mode, parts))
    except queue.Full:
        raise CommandError('Command queue is full.', 429) from None


def command_worker():
    while not _stop.is_set():
        try:
            created, mode, parts = _commands.get(timeout=0.2)
        except queue.Empty:
            continue
        try:
            deadline = created + COMMAND_TTL
            if time.monotonic() >= deadline:
                raise pima.CommandCancelled('Expired in queue.')
            if _pima_server is not None:
                # Queue, lock, initial read and any pre-dispatch LOGIN share one deadline.
                _pima_server.arm(mode, parts, deadline=deadline)
        except pima.CommandCancelled:
            if _pima_server is not None:
                _pima_server.request_status_refresh()
            logging.warning('Command expired or cancelled before transmission.')
        except pima.Error:
            logging.warning('Alarm command failed; it was not retried.')
        finally:
            _commands.task_done()


@dataclass(frozen=True)
class _Confirmation:
    mode: pima.Arm
    parts: frozenset[int]
    deadline: float

    def matches(self, status):
        return all(status['partitions'].get(p) == self.mode.name.lower() for p in self.parts)

    def defer_duplicate(self, previous, status):
        # HA displays partition 1. Keep a transient 'arming' indication only
        # while that partition is still waiting for its requested arm mode.
        if (self.mode == pima.Arm.DISARM or 1 not in self.parts
                or status['partitions'].get(1) == self.mode.name.lower()):
            return False
        # An ACK alone says nothing about the actual partition mode. Any
        # other change (including a disarm, fault or siren) must go through.
        return (previous | {'command ack': None}) == (status | {'command ack': None})


class AlarmServer(threading.Thread):
    def __init__(self):
        super().__init__(name='PIMA poller', daemon=True)
        self._alarm = None
        self._alarm_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._waiting_commands = 0
        self._probe_anchor = None
        self._status = None
        self._last_success = 0
        self._zones = None
        self._last_read = None
        self._online = None
        self._refresh_status = False
        self._pending = None
        self._halt = threading.Event()

    def stop(self):
        self._halt.set()

    def _disconnect(self):
        self._probe_anchor = None
        if self._alarm is not None:
            self._alarm._close()
            self._alarm = None

    def _fresh(self):
        # Called with _status_lock held. Only a complete sample authorizes commands.
        return self._status is not None and time.monotonic() - self._last_success < STATUS_TTL

    def _availability(self, available):
        if self._online != available:
            mqtt_publish_availability(available)
            self._online = available

    def _invalidate(self):
        with self._status_lock:
            self._fail_confirmation()
            self._status = self._zones = None
            self._last_success = 0
            self._availability(False)

    def check_availability(self):
        with self._status_lock:
            if not self._fresh():
                self._fail_confirmation()
                self._availability(False)
            else:
                # Never overwrite an external event with a cached snapshot.
                # The next complete reading will clear any deferred refresh.
                self._expire_confirmation()

    def republish(self):
        """Serialize MQTT reconnects with polling. Never timestamp a cached sample anew."""
        with self._status_lock:
            self._online = None
            self._availability(False)
            if self._last_read is not None:
                mqtt_publish_read(self._last_read)
            if self._fresh():
                if self._zones is not None:
                    mqtt_publish_zones(self._zones)
                mqtt_publish_status(self._status)
                self._availability(True)

    def is_available(self):
        with self._status_lock:
            return self._fresh()

    def get_status(self):
        with self._status_lock:
            if not self._fresh():
                raise pima.Error('Alarm status unavailable.')
            return copy.deepcopy(self._status)

    def request_status_refresh(self):
        # A transient arming/disarming message may have replaced the last
        # published mode. Only a fresh, complete sample can supersede it.
        with self._status_lock:
            self._expire_confirmation()
            self._pending = None
            self._refresh_status = True

    def _fail_confirmation(self, reason='status unavailable'):
        # All confirmation state is protected by _status_lock.
        if self._pending:
            self._pending = None
            logging.warning('Alarm command not confirmed (%s). No command replay.', reason)

    def _expire_confirmation(self):
        if self._pending and time.monotonic() >= self._pending.deadline:
            self._fail_confirmation('timeout')

    def _check_confirmation(self, command):
        self._expire_confirmation()
        if command is not None:
            mode, parts = command
            self._pending = _Confirmation(mode, frozenset(parts), time.monotonic() + CONFIRMATION_TIMEOUT)
        if not self._pending:
            return
        if self._pending.matches(self._status):
            self._pending = None
            logging.debug('Alarm command target confirmed by the latest status.')
        elif command is not None:
            logging.debug('Alarm command awaiting confirmation from normal polling.')

    def _set_status(self, status, outputs, sampled_at=None, *, command=None):
        if not status.get('logged in') or 'partitions' not in status:
            raise pima.Error('Unauthenticated or incomplete alarm status.')
        if outputs is None and _settings.poll_outputs:
            raise pima.Error('Missing required output sample.')
        status = copy.deepcopy(status)
        # A skipped read is unknown. An empty set means a verified all-off sample.
        status['outputs'] = None if outputs is None else set(outputs)
        with self._status_lock:
            previous = self._status if self._fresh() else None
            if previous is None:
                self._fail_confirmation()
            self._status = status
            self._last_success = time.monotonic() if sampled_at is None else sampled_at
            if not self._fresh():
                self._fail_confirmation()
                self._availability(False)
                return
            self._check_confirmation(command)
            # A broker may have restarted while the previous sample was stale.
            # Restore even unchanged zones before declaring the panel online.
            if self._online is False and self._zones is not None:
                mqtt_publish_zones(self._zones)
            if (self._refresh_status and self._pending and self._online and previous is not None
                    and self._pending.defer_duplicate(previous, status)):
                return
            if previous != status or self._refresh_status:
                mqtt_publish_status(status)
                self._refresh_status = False
            self._availability(True)

    def _process_status(self, status, *, command=None):
        # Never combine new zones with guessed or cached siren bits. The two
        # zone entities can update independently of the complete panel snapshot.
        def observe(sample):
            nonlocal status, sampled_at
            if not sample.get('logged in') or not sample.get('partitions'):
                raise pima.Error('Unauthenticated or incomplete alarm status.')
            status = sample
            sampled_at = time.monotonic()
            timestamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
            zones = {key: sample[key] for key in ('open zones', 'alarmed zones')}
            with self._status_lock:
                if self._zones != zones:
                    self._zones = zones
                    mqtt_publish_zones(zones)
                self._last_read = timestamp
                mqtt_publish_read(timestamp)

        sampled_at = None
        observe(status)
        outputs = self._alarm.get_outputs(on_status=observe) if _settings.poll_outputs else None
        self._set_status(status, outputs, sampled_at, command=command)

    def _poll(self):
        if self._alarm is None:
            self._alarm = pima.Alarm(_settings.zones, _settings.serialport or None,
                                     _settings.pima_host or None, _settings.pima_port)
        probe = False

        def claim_probe():
            nonlocal probe
            probe = self._claim_probe()
            return probe

        login = _settings.login if self.is_available() else ''
        serial_options = {}
        if login and not _settings.pima_host:
            if _settings.session_keepalive_interval and not _settings.poll_outputs:
                serial_options['claim_probe'] = claim_probe
            if _settings.adaptive_serial_renewal:
                serial_options['before_renewal'] = self._wait_for_renewal
        status = self._alarm.get_status(poll_login=login, **serial_options)
        for _ in range(3):
            if status.get('logged in'):
                break
            if self._halt.is_set():
                raise pima.Error('Stopping.')
            status = self._alarm.login(_settings.login)
        if not status.get('logged in'):
            raise pima.Error('Alarm login failed.')
        self._process_status(status)
        if self._probe_anchor is None:
            self._probe_anchor = time.monotonic()
        if probe:
            sample = self._alarm.read_probe_reply(_settings.login)
            if sample is not None:
                self._process_status(sample)

    def _can_delay_serial_reply(self):
        # A dequeued MQTT command stays unfinished until the worker returns.
        with _commands.all_tasks_done:
            if _commands.unfinished_tasks:
                return False
        with self._status_lock:
            return not self._waiting_commands and self._fresh()

    def _wait_for_renewal(self):
        # Hold the reply slot, but never sleep with the status or queue lock.
        start = time.monotonic()
        with self._status_lock:
            if not self._fresh():
                return
            age = start - self._last_success
        base_wait = min(RENEWAL_MAX_WAIT, max(0, RENEWAL_TARGET_SECONDS - age))
        extra = 0.0
        if _settings.renewal_pattern_extra_ms and age + RENEWAL_MAX_WAIT < STATUS_TTL:
            interval = self._alarm.serial_renewal_interval_ms
            if interval is not None and abs(interval - RENEWAL_PATTERN_MS) <= RENEWAL_TOLERANCE_MS:
                extra = min(RENEWAL_MAX_WAIT - base_wait, _settings.renewal_pattern_extra_ms / 1000)
                logging.debug('Serial renewal pattern: interval=%d ms, planned extra=%.0f ms.',
                              interval, extra * 1000)
        deadline = start + base_wait + extra
        while True:
            if self._halt.is_set() or _stop.is_set():
                raise pima.Error('Stopping.')
            if time.monotonic() >= deadline or not self._can_delay_serial_reply():
                break
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(remaining, 0.02))
        logging.debug('Serial renewal timing: previous sample age=%.3f s, wait=%.3f s.',
                      age, time.monotonic() - start)

    def _claim_probe(self):
        # Called under _alarm_lock at the actual reply slot, after validating SYSTEM.
        interval = _settings.session_keepalive_interval
        if self._probe_anchor is None:
            return False
        now = time.monotonic()
        if self._alarm.last_login_at is not None:
            self._probe_anchor = max(self._probe_anchor, self._alarm.last_login_at)
        if now - self._probe_anchor < interval or self._halt.is_set() or _stop.is_set():
            return False
        if not self._can_delay_serial_reply():
            return False
        # Even a lost reply uses up this interval. Never retry a probe on SYSTEM.
        self._probe_anchor = now
        return True

    def run(self):
        delay = 1
        try:
            while not self._halt.is_set():
                with self._alarm_lock:
                    try:
                        self._poll()
                        delay = 1
                    except pima.PollSilence:
                        # The next poll starts offline and cannot take this path
                        # again until a complete authenticated sample recovers it.
                        self._invalidate()
                        self._probe_anchor = None
                        logging.warning('Alarm unavailable; serial silence, listening once without reopening.')
                        delay = 0
                    except pima.Error:
                        # Invalidate before a waiting command can use this session.
                        self._invalidate()
                        self._disconnect()
                        delay = max(1, min(delay * 2, 60))
                        logging.warning('Alarm unavailable; reconnecting after backoff (%d s).', delay)
                self._halt.wait(delay)
        finally:
            self._invalidate()
            with self._alarm_lock:
                self._disconnect()

    def arm(self, mode, parts, *, deadline=None):
        if deadline is None:
            deadline = time.monotonic() + COMMAND_TTL

        def can_send():
            return (not self._halt.is_set() and not _stop.is_set()
                    and self._alarm is not None and self.is_available()
                    and time.monotonic() < deadline)

        with self._status_lock:
            self._waiting_commands += 1
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._alarm_lock.acquire(timeout=remaining):
                raise pima.CommandCancelled('Expired waiting for the alarm.')
        finally:
            with self._status_lock:
                self._waiting_commands -= 1
        try:
            if not can_send():
                raise pima.CommandCancelled('Command no longer valid.')
            # Supersede any previous target before touching the port. Never hold
            # the command worker or the port open to wait for a later poll.
            self.request_status_refresh()
            status = self._alarm.arm(mode, parts, can_send=can_send, serial_login=_settings.login)
            self._process_status(status, command=(mode, parts))
            self._probe_anchor = time.monotonic()
            return self.get_status()
        except pima.CommandCancelled:
            # No physical command was sent. Keep a healthy session intact.
            raise
        except pima.Error:
            self._invalidate()
            self._disconnect()
            raise
        finally:
            self._alarm_lock.release()


class JsonEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, set):
            return sorted(obj)
        return super().default(obj)


def to_json(data):
    return json.dumps(data, cls=JsonEncoder).encode('utf-8')


class BoundedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, tls_context=None):
        self.slots = threading.BoundedSemaphore(8)
        self.tls_context = tls_context
        if address[0] == '::1':
            self.address_family = socket.AF_INET6
        super().__init__(address, handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        # Absolute deadline covers slow headers, bodies and TLS handshakes.
        def expire():
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(10, expire)
        timer.daemon = True
        timer.start()
        try:
            request.settimeout(3)
            if self.tls_context:
                request = self.tls_context.wrap_socket(
                    request, server_side=True, do_handshake_on_connect=False)
                request.settimeout(3)
                request.do_handshake()
            super().process_request_thread(request, address)
        except (OSError, ssl.SSLError):
            self.shutdown_request(request)
        finally:
            timer.cancel()
            self.slots.release()

    def handle_error(self, request, address):
        # Never print request objects or arbitrary exception contents.
        logging.warning('HTTP request failed.')


class HTTPRequestHandler(BaseHTTPRequestHandler):
    server_version = 'PIMA'
    sys_version = ''

    def log_message(self, format, *args):
        # BaseHTTPRequestHandler otherwise logs the entire URL, including old keys.
        logging.debug('HTTP request completed.')

    def send_error(self, code, message=None, explain=None):
        self.write_json({'error': 'Invalid HTTP request.'}, code)

    def write_json(self, data, status=200):
        body = to_json(data)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.close_connection = True
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _authenticate(self):
        if self.path not in ('/pima', '/pima/status'):
            raise CommandError('Not found. Query-string credentials are not supported.', 404)
        supplied = self.headers.get_all('Authorization', [])
        expected = 'Bearer ' + _settings.key
        if (len(supplied) != 1 or not _settings.key or not hmac.compare_digest(
                supplied[0].encode('utf-8'), expected.encode('utf-8'))):
            raise CommandError('Unauthorized.', 401)

    def do_GET(self):
        try:
            self._authenticate()
            if self.path != '/pima/status':
                raise CommandError('Use POST for commands.', 405)
            self.write_json(RunJsonCommand({'command': 'status'}))
        except CommandError as exc:
            self.write_json({'error': str(exc)}, exc.status)
        except pima.Error:
            self.write_json({'error': 'Alarm unavailable.'}, 503)

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        try:
            self._authenticate()
            if self.path != '/pima':
                raise CommandError('Not found.', 404)
            if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                raise CommandError('One Content-Length is required.', 411)
            raw_length = self.headers['Content-Length']
            if len(raw_length) > 4:
                raise CommandError('Payload too large.', 413)
            if not raw_length.isascii() or not raw_length.isdigit():
                raise CommandError('Invalid Content-Length.')
            length = int(raw_length)
            if not 0 < length <= MAX_PAYLOAD:
                raise CommandError('Payload too large or empty.', 413)
            if self.headers.get_content_type() != 'application/json':
                raise CommandError('Expected application/json.', 415)
            body = self.rfile.read(length)
            if len(body) != length:
                raise CommandError('Incomplete body.')
            enqueue_command(parse_command(body))
            self.write_json({'accepted': True}, 202)
        except CommandError as exc:
            self.write_json({'error': str(exc)}, exc.status)


def mqtt_on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        logging.warning('MQTT connection refused.')
        return
    if _pima_server is not None:
        _pima_server.republish()
    mqtt_publish_discovery()
    client.subscribe(_mqtt_topics['sub'], qos=0)


def mqtt_on_message(client, userdata, message):
    # Neither a reconnect nor QoS redelivery may replay a physical command.
    if message.topic != _mqtt_topics['sub'] or message.retain or message.dup:
        return
    try:
        query = parse_command(message.payload)
        if query.get('command') == 'panel_request':
            logging.warning('Display-only panel action has no PIMA command. No action taken.')
            return
        if query.get('command') == 'status':
            validate_command(query)
            return  # Poller owns status; requests cannot overwrite retained state.
        enqueue_command(query, from_mqtt=True)
    except CommandError:
        logging.warning('MQTT command rejected.')
    except Exception:
        # Last-resort isolation of the MQTT network thread. Never log the payload.
        logging.error('MQTT command processing failed.')


def mqtt_on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    logging.warning('MQTT disconnected; automatic backoff will reconnect.')


def mqtt_publish_zones(zones):
    if _mqtt_client is not None:
        _mqtt_client.publish(_mqtt_topics['zones'], payload=to_json(zones), retain=True)


def mqtt_publish_read(timestamp):
    if _mqtt_client is not None:
        _mqtt_client.publish(_mqtt_topics['last_success'], payload=timestamp, retain=True)


def mqtt_publish_status(status):
    if _mqtt_client is not None and isinstance(status, dict) and 'partitions' in status:
        _mqtt_client.publish(_mqtt_topics['pub'], payload=to_json(status), retain=True)


def mqtt_publish_availability(available):
    if _mqtt_client is not None:
        _mqtt_client.publish(_mqtt_topics['lwt'],
                             payload='online' if available else 'offline', retain=True)


def panel_template(settings):
    """Select one authority for triggered while keeping the same MQTT panel."""
    if settings.poll_outputs and settings.trigger_from_outputs:
        # Never treat a missing output sample as confirmation that sirens are off.
        source = (
            "{% if value_json is not defined or value_json is not mapping "
            "or value_json.get('outputs') is not sequence "
            "or value_json.outputs is string or value_json.outputs is mapping %}unknown"
            "{% elif 0 in value_json.outputs or 1 in value_json.outputs %}triggered"
        )
    else:
        # A trusted automation publishes plain, non-retained events on /status.
        # Its mute decision must not be bypassed by either output or zone bits.
        source = (
            "{% if value is defined and value in ('triggered', 'arming', 'disarming') %}{{ value }}"
            "{% elif value_json is not defined or value_json is not mapping %}unknown"
        )
    return source + (
        "{% elif value_json.get('partitions') is not mapping %}unknown"
        "{% elif value_json.partitions.get('1') == 'home1' %}armed_home"
        "{% elif value_json.partitions.get('1') == 'home2' %}armed_night"
        "{% elif value_json.partitions.get('1') == 'full_arm' %}armed_away"
        "{% elif value_json.partitions.get('1') == 'disarm' %}disarmed"
        "{% else %}unknown{% endif %}"
    )


def _check_old_panel(client, canonical, legacy, expected):
    """Opt-in maintenance only, with discovery consumers disconnected.

    Read the specific retained records back from the broker. A local publish
    result or PUBACK alone cannot establish that the replacement was stored.
    Each clean-session reconnect installs a fresh check.
    """
    deadline = time.monotonic() + 15
    pending = {canonical, legacy}

    def stop():
        pending.clear()
        for topic in (canonical, legacy):
            client.message_callback_remove(topic)
        client.unsubscribe([canonical, legacy])

    def inspect_record(client, userdata, message):
        if not pending:
            return
        valid = (message.retain and not message.dup and message.topic in pending
                 and time.monotonic() < deadline)
        if valid and message.topic == canonical:
            valid = message.payload == expected
        elif valid:
            valid = _same_panel(message.payload, expected)
        if not valid:
            stop()
            logging.warning('Panel discovery cleanup skipped: retained records not verified.')
            return
        pending.remove(message.topic)
        if not pending:
            stop()
            # QoS 0 prevents Paho replaying a deletion after a reconnect.
            # A retry must first recheck both records in the new session.
            result = client.publish(legacy, payload=b'', qos=0, retain=True)
            if result.rc != mqtt.MQTT_ERR_SUCCESS:
                logging.warning('Could not queue legacy panel cleanup.')

    for topic in (canonical, legacy):
        client.message_callback_add(topic, inspect_record)
    rc, _ = client.subscribe([(canonical, 1), (legacy, 1)])
    if rc != mqtt.MQTT_ERR_SUCCESS:
        stop()
        logging.warning('Could not check retained panel discovery.')


def _same_panel(payload, expected):
    """Accept only the previous bridge's identity and exact MQTT endpoints."""
    if not payload or len(payload) > 16384:
        return False
    try:
        old = json.loads(payload)
        new = json.loads(expected)
    except (ValueError, RecursionError):
        return False
    return (isinstance(old, dict) and isinstance(old.get('device'), dict)
            and old['device'].get('identifiers') == new['device']['identifiers']
            and all(old.get(key) == new[key] for key in
                    ('unique_id', 'state_topic', 'command_topic', 'availability_topic')))


def mqtt_publish_discovery() -> None:
  if _mqtt_client:
    device_info = {
        'identifiers': [f'pima_alarm'],
        'manufacturer': f'PIMA',
        'model': f'Hunter Pro 8{_settings.zones}',
        'name': 'PIMA Alarm',
        'sw_version': VERSION,
    }
    _mqtt_client.publish(
        _mqtt_topics['discovery'].format('sensor/pima_alarm_last_success'),
        payload=to_json({
            'name': 'Última lectura correcta',
            'unique_id': 'pima_alarm_last_success',
            'device': device_info,
            'device_class': 'timestamp',
            'entity_category': 'diagnostic',
            'state_topic': _mqtt_topics['last_success'],
        }), retain=True)
    alarm_config = {
        'name':
            None,
        'unique_id':
            'pima_alarm',
        'device':
            device_info,
        'state_topic':
            _mqtt_topics['pub'],
        'command_topic':
            _mqtt_topics['sub'],
        'availability_topic':
            _mqtt_topics['lwt'],
        'code_arm_required':
            bool(_settings.command_code),
        'code_disarm_required':
            bool(_settings.command_code),
        'supported_features': [
            mode for mode, visible in (
                ('arm_home', _settings.show_arm_home),
                ('arm_night', _settings.show_arm_night),
                ('arm_away', _settings.show_arm_away),
            ) if visible
        ],
        'value_template': panel_template(_settings),
        'payload_disarm':
            '{"command": "arm", "mode": "disarm"}',
        'payload_arm_home':
            '{"command": "arm", "mode": "home1"}',
        'payload_arm_night':
            '{"command": "arm", "mode": "home2"}',
        'payload_arm_away':
            '{"command": "arm", "mode": "full_arm"}'
    }
    # HA also offers actions without a corresponding PIMA Arm value.
    # Reserve distinct non-arm payloads. Nothing here changes panel state.
    for feature, visible in (
        ('arm_vacation', _settings.show_arm_vacation),
        ('arm_custom_bypass', _settings.show_arm_custom_bypass),
        ('trigger', _settings.show_trigger),
    ):
      if visible:
        alarm_config['supported_features'].append(feature)
        alarm_config['payload_' + feature] = json.dumps(
            {'command': 'panel_request', 'action': feature})
    if _settings.show_trigger:
      alarm_config['code_trigger_required'] = bool(_settings.command_code)
    if _settings.command_code:
      # REMOTE_CODE asks HA to forward the code; the secret is never published.
      alarm_config['code'] = 'REMOTE_CODE'
      alarm_config['payload_disarm'] = 'disarm'
      alarm_config['payload_arm_home'] = 'home1'
      alarm_config['payload_arm_night'] = 'home2'
      alarm_config['payload_arm_away'] = 'full_arm'
      alarm_config['command_template'] = (
          '{% if action in ["home1", "home2", "full_arm", "disarm"] %}'
          '{{ {"command": "arm", "mode": action, "code": code} | tojson }}'
          '{% else %}{{ action }}{% endif %}')
    alarm_config['retain'] = False
    alarm_config['qos'] = 0
    canonical = _mqtt_topics['discovery'].format('alarm_control_panel')
    panel_payload = to_json(alarm_config)
    publication = _mqtt_client.publish(canonical, payload=panel_payload, retain=True)
    if _settings.cleanup_legacy_panel and publication.rc == mqtt.MQTT_ERR_SUCCESS:
      legacy = _mqtt_topics['discovery'].format('alarm_control_panel/pima_alarm')
      _check_old_panel(_mqtt_client, canonical, legacy, panel_payload)
    for i in range(1, min(_settings.mqtt_discovery_max_zone, _settings.zones) + 1):
      old_open_topic = os.path.join(_settings.mqtt_discovery_prefix,
                                    'binary_sensor', f'open_zone_{i}', 'pima_alarm', 'config')
      old_alarmed_topic = os.path.join(_settings.mqtt_discovery_prefix,
                                       'binary_sensor', f'alarmed_zone_{i}', 'pima_alarm',
                                       'config')
      _mqtt_client.publish(old_open_topic, payload='', retain=True)
      _mqtt_client.publish(old_alarmed_topic, payload='', retain=True)     
      open_zones_config = {
          'name':
              f'Alarm Zone {i} Open',
          'unique_id':
              f'pima_alarm_zone_{i}_open',
          'device':
            device_info,
          'state_topic':
              _mqtt_topics['zones'],
          'availability_topic':
              _mqtt_topics['lwt'],
          'payload_on':
              'on',
          'payload_off':
              'off',
          'value_template':
              f"{{% if {i} in value_json['open zones'] %}}on{{% else %}}off{{% endif %}}",
          'device_class': 'motion'
      }
      alarmed_zones_config = {
          'name':
              f'Alarm Zone {i} Alarming',
          'unique_id':
              f'pima_alarm_zone_{i}_alarming',
          'device':
            device_info,
          'state_topic':
              _mqtt_topics['zones'],
          'availability_topic':
              _mqtt_topics['lwt'],
          'payload_on':
              'on',
          'payload_off':
              'off',
          'value_template':
              f"{{% if {i} in value_json['alarmed zones'] %}}on{{% else %}}off{{% endif %}}"
      }
                           
      _mqtt_client.publish(
          _mqtt_topics['discovery'].format(f'binary_sensor/pima_alarm_zone_{i}_open'),
          payload=to_json(open_zones_config),
          retain=True)
      _mqtt_client.publish(
          _mqtt_topics['discovery'].format(f'binary_sensor/pima_alarm_zone_{i}_alarming'),
          payload=to_json(alarmed_zones_config),
          retain=True)




def create_mqtt_client(settings):
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=settings.mqtt_client_id or '', clean_session=True)
    client.username_pw_set(settings.mqtt_user, settings.mqtt_pass)
    if settings.mqtt_tls:
        context = ssl.create_default_context(cafile=settings.mqtt_ca or None)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        if settings.mqtt_cert:
            context.load_cert_chain(settings.mqtt_cert, settings.mqtt_key)
        client.tls_set_context(context)
    client.on_connect = mqtt_on_connect
    client.on_message = mqtt_on_message
    client.on_disconnect = mqtt_on_disconnect
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    client.max_queued_messages_set(32)
    client.will_set(_mqtt_topics['lwt'], payload='offline', retain=True)
    return client


def resolve_serial(settings):
    if settings.pima_host or settings.serialport:
        return
    from pathlib import Path
    ports = sorted(Path('/dev/serial/by-path').glob('*'))
    if len(ports) != 1:
        raise ValueError('Set serialport explicitly when no unique serial device is found.')
    settings.serialport = str(ports[0])


def drop_privileges(serialport):
    """Read config/TLS keys as root, then keep only the chosen serial-device group."""
    if os.name != 'posix' or os.geteuid() != 0:
        return
    import pwd
    user = pwd.getpwnam('pima')
    groups = [os.stat(serialport).st_gid] if serialport else []
    os.setgroups(groups)
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)


def main(argv=None):
    global _settings, _pima_server, _mqtt_client, _mqtt_topics
    parser = argparse.ArgumentParser(description='PIMA alarm bridge', allow_abbrev=False)
    parser.add_argument('--options-file', default=os.environ.get('OPTIONS_FILE', '/data/options.json'))
    args = parser.parse_args(argv)
    httpd = None
    http_thread = None
    worker = None
    try:
        _settings = load_settings(args.options_file)
        logging.basicConfig(level=_settings.log_level, format='%(levelname)s %(message)s')
        resolve_serial(_settings)
        if _settings.mqtt_host:
            _mqtt_topics = {
                'pub': _settings.mqtt_topic + '/status',
                'zones': _settings.mqtt_topic + '/zones',
                'last_success': _settings.mqtt_topic + '/last_success',
                'sub': _settings.mqtt_topic + '/command',
                'lwt': _settings.mqtt_topic + '/LWT',
                'discovery': _settings.mqtt_discovery_prefix + '/{}/pima_alarm/config',
            }
            _mqtt_client = create_mqtt_client(_settings)
        tls_context = None
        if _settings.http_enabled and _settings.ssl_cert:
            tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls_context.minimum_version = ssl.TLSVersion.TLSv1_2
            tls_context.load_cert_chain(_settings.ssl_cert, _settings.ssl_key or None)
        # No network or serial operations have happened before dropping root.
        drop_privileges(_settings.serialport)
        if _settings.http_enabled:
            httpd = BoundedHTTPServer((_settings.http_host, _settings.port),
                                      HTTPRequestHandler, tls_context)
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: _stop.set())
        _pima_server = AlarmServer()
        _pima_server.start()
        worker = threading.Thread(target=command_worker, name='PIMA commands', daemon=True)
        worker.start()
        if _mqtt_client is not None:
            _mqtt_client.connect_async(_settings.mqtt_host, _settings.mqtt_port, keepalive=30)
            _mqtt_client.loop_start()
        if httpd is not None:
            http_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            http_thread.start()
        while not _stop.wait(1):
            _pima_server.check_availability()
            if not _pima_server.is_alive():
                logging.error('Alarm poller stopped unexpectedly.')
                return 1
    except (ValueError, OSError, KeyError):
        # No exception repr: configuration and OS errors may contain secrets/paths.
        logging.error('Startup failed. Check configuration, credentials, TLS and device permissions.')
        return 1
    finally:
        _stop.set()
        if httpd is not None:
            if http_thread is not None:
                httpd.shutdown()
            httpd.server_close()
        if _pima_server is not None:
            _pima_server.stop()
            _pima_server.join(timeout=10)
        if worker is not None:
            worker.join(timeout=2)
        if _mqtt_client is not None:
            result = _mqtt_client.publish(_mqtt_topics['lwt'], payload='offline', qos=1, retain=True)
            try:
                result.wait_for_publish(timeout=2)
            except RuntimeError:
                pass
            _mqtt_client.disconnect()
            _mqtt_client.loop_stop()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
