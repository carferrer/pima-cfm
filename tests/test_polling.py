"""Exercise actual framing, polling and MQTT discovery with synthetic data only."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import queue
import threading
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import jinja2
import pytest

import pima
import pima_server as server
from pima_config import Settings


@pytest.fixture
def rig(monkeypatch, request):
    count = getattr(request, 'param', 32)
    port = Mock()
    monkeypatch.setattr(pima.serial, 'Serial', Mock(return_value=port))
    monkeypatch.setattr(pima.socket, 'create_connection', Mock(side_effect=AssertionError('offline')))
    alarm = pima.Alarm(count, serialport='simulated')
    bridge = server.AlarmServer()
    bridge._alarm = alarm
    settings = Settings(zones=count, mqtt_topic='lab', mqtt_discovery_max_zone=1,
                        mqtt_tls=False, allow_insecure_mqtt=True, mqtt_port=1883)
    client = Mock()
    monkeypatch.setattr(server, '_settings', settings)
    monkeypatch.setattr(server, '_mqtt_client', client)
    monkeypatch.setattr(server, '_pima_server', bridge)
    monkeypatch.setattr(server, '_mqtt_topics', {
        'pub': 'lab/status', 'sub': 'lab/command', 'lwt': 'lab/LWT', 'zones': 'lab/zones',
        'last_success': 'lab/last_success', 'discovery': 'ha/{}/pima_alarm/config',
    })
    events = []
    clock = SimpleNamespace(seconds=0)

    def advance(delay):
        clock.seconds += delay

    fake_time = SimpleNamespace(monotonic=lambda: clock.seconds, sleep=advance)
    monkeypatch.setattr(pima, 'time', fake_time)
    monkeypatch.setattr(server, 'time', fake_time)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(server, 'datetime', SimpleNamespace(
        now=lambda tz: start + timedelta(seconds=clock.seconds)))

    def publish(topic, payload, retain):
        assert retain
        if payload:
            events.append((topic, json.loads(payload) if isinstance(payload, bytes) else payload,
                           clock.seconds))

    def write(packet):
        events.append(('send', packet[2:4], clock.seconds))
        return len(packet)

    def frame(kind, channel, data, address=0):
        body = alarm._module_id + bytes([kind, channel, 2, 0, address]) + data
        msg = bytes([len(body)]) + body
        return msg + alarm._crc(msg).to_bytes(2, 'big')

    def system(opened=0, alarming=0, authenticated=True, mode=1, ack=False):
        stride = alarm._ZONES_TO_ZONE_BYTES[count]
        data = bytearray(4 * stride + 44)
        data[0], data[stride], data[4 * stride], data[-1] = opened, alarming, mode, int(authenticated)
        if ack:
            data[-1] |= 2
        return frame(5, 1, data)

    def outputs(bits=0, kind=15):
        return frame(kind, 3, bytes([bits]) + bytes(7))

    def feed(*packets):
        port.read.side_effect = BytesIO(b''.join(packets)).read

    def values(topic):
        return [v for t, v, _ in events if t == topic]

    def reconnect():
        server.mqtt_on_connect(client, None, None, SimpleNamespace(is_failure=False), None)

    client.publish.side_effect = publish
    port.write.side_effect = write
    return SimpleNamespace(bridge=bridge, events=events, feed=feed, values=values, system=system,
                           outputs=outputs, frame=frame, advance=advance, reconnect=reconnect)


def feed_periodic_serial(rig, packets, interval):
    """Simulate a serial port with a one-second read timeout and a virtual clock."""
    pending = iter(packets)
    buffer = BytesIO()
    due = 0.0

    def read(size):
        nonlocal buffer, due
        data = buffer.read(size)
        if data:
            return data
        wait = max(0, due - pima.time.monotonic())
        if wait > 1:
            rig.advance(1)
            return b''
        packet = next(pending, None)
        if packet is None:
            rig.advance(1)
            return b''
        rig.advance(wait)
        due += interval
        buffer = BytesIO(packet)
        return buffer.read(size)

    rig.bridge._alarm._channel.read.side_effect = read


@pytest.mark.parametrize('rig', [96], indirect=True)
@pytest.mark.parametrize('interval', [5.005, 5.379, 5.765, 6.8])
def test_serial_login_across_slow_idle_frames(rig, interval):
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    idle = rig.frame(5, 0, bytes(2))
    assert len(idle) == 11
    feed_periodic_serial(rig, [idle, idle, idle, rig.system()], interval)
    rig.bridge._poll()
    assert rig.values('send') == [b'\x05\x00', b'\x05\x00', b'\x0f\x04', b'\x05\x00']
    assert rig.values('lab/LWT') == ['online']
    assert len(rig.values('lab/last_success')) == 1
    assert rig.bridge.is_available()


@pytest.mark.parametrize('count', [1, 2])
def test_missing_serial_handshake_stays_offline(rig, count):
    server._settings.login = '0123'
    feed_periodic_serial(rig, [rig.frame(5, 0, bytes(2))] * count, 5.3)
    alarm = rig.bridge._alarm
    with pytest.raises(pima.Error, match='timed out'):
        if count == 1:
            alarm.get_status(max_retries=1)
        else:
            assert not alarm.get_status()['logged in']
            alarm.login(server._settings.login)
    assert pima.time.monotonic() == pytest.approx((count - 1) * 5.3 + 7)
    assert rig.values('send') == [b'\x05\x00'] * count
    assert not rig.values('lab/last_success')
    assert not rig.bridge.is_available()


@pytest.mark.parametrize('rig', [32, 96, 144], indirect=True)
@pytest.mark.parametrize('kind', [5, 15])
def test_interleaved_open_and_close_before_outputs(rig, kind):
    r = rig
    r.feed(r.system(), r.outputs(), r.system(opened=1), r.system(), r.outputs(1, kind))
    r.bridge._poll()
    r.events.clear()
    r.bridge._poll()
    assert [z['open zones'] for z in r.values('lab/zones')] == [[1], []]
    assert [t for topic, _, t in r.events if topic == 'lab/zones'] == [1, 2]
    assert [t for topic, _, t in r.events if topic == 'lab/status'] == [3]
    assert r.values('send') == [b'\x05\x00', b'\x0e\x03', b'\x0e\x03', b'\x05\x00']
    assert len(r.values('lab/last_success')) == 2
    assert r.values('lab/status')[-1]['open zones'] == []
    assert r.values('lab/status')[-1]['outputs'] == [0]
    assert r.bridge.get_status()['open zones'] == set()


@pytest.mark.parametrize('rig', [32, 96, 144], indirect=True)
@pytest.mark.parametrize('interval', [5.4, 6.8])
def test_renew_active_serial_session_on_first_idle(rig, interval):
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    idle = rig.frame(5, 0, bytes(2))
    feed_periodic_serial(rig, [rig.system(), idle, rig.system(opened=1)], interval)
    rig.bridge._poll()
    rig.advance(1)
    rig.bridge._poll()
    assert rig.values('send') == [b'\x05\x00', b'\x0f\x04', b'\x05\x00']
    assert rig.values('lab/LWT') == ['online']
    assert len(rig.values('lab/last_success')) == 2
    assert rig.bridge.get_status()['open zones'] == {1}
    assert pima.time.monotonic() == pytest.approx(interval * 2)
    assert pima.time.monotonic() < server.STATUS_TTL


@pytest.mark.parametrize('rig', [32, 96, 144], indirect=True)
@pytest.mark.parametrize('extra_idle', [0, 2])
def test_renewal_retry_uses_next_idle_only(rig, extra_idle, caplog):
    server._settings.poll_outputs = False
    server._settings.login = '678912'
    caplog.set_level('DEBUG')
    idle = rig.frame(5, 0, bytes(2))
    # A panel can confirm immediately or keep sending IDLE before SYSTEM.
    packets = [rig.system(), idle, idle] + [idle] * extra_idle + [rig.system(opened=1)]
    feed_periodic_serial(rig, packets, 2.1)
    rig.bridge._poll()
    rig.bridge._poll()
    ack, login = b'\x05\x00', b'\x0f\x04'
    assert rig.values('send') == [ack, login, login] + [ack] * (extra_idle + 1)
    assert pima.time.monotonic() == pytest.approx((3 + extra_idle) * 2.1)
    assert rig.bridge._alarm.last_login_at == pima.time.monotonic()
    assert rig.bridge.get_status()['open zones'] == {1}
    assert len(rig.values('lab/last_success')) == 2
    assert rig.values('lab/LWT') == ['online']
    assert 'retrying LOGIN once' in caplog.text
    assert server._settings.login not in caplog.text


@pytest.mark.parametrize('rig', [32, 96, 144], indirect=True)
@pytest.mark.parametrize('enabled,age,expected', [
    (False, 1.4, 0), (True, 0.1, 0.2), (True, 1.4, 0.2), (True, 1.5, 0.1),
    (True, 1.6, 0), (True, 1.7, 0), (True, 5.3, 0),
])
def test_adaptive_wait_only_on_first_serial_login(rig, enabled, age, expected, caplog):
    server._settings.poll_outputs = False
    server._settings.adaptive_serial_renewal = enabled
    server._settings.login = '678912'
    caplog.set_level('DEBUG')
    idle = rig.frame(5, 0, bytes(2))
    rig.advance(100)
    rig.feed(rig.system(), idle, idle, rig.system(opened=1))
    rig.bridge._poll()
    rig.advance(age)
    rig.bridge._poll()
    sent = [(data, t) for topic, data, t in rig.events if topic == 'send']
    assert [data for data, _ in sent] == [b'\x05\x00', b'\x0f\x04', b'\x0f\x04', b'\x05\x00']
    first = 100 + age + expected
    # The existing one-second read guard follows each LOGIN.
    assert [t for _, t in sent] == pytest.approx([100, first, first + 1, first + 2])
    assert [t for topic, _, t in rig.events if topic == 'lab/last_success'] == pytest.approx([100, first + 2])
    assert rig.values('lab/LWT') == ['online']
    assert rig.bridge.get_status()['open zones'] == {1}
    assert caplog.text.count('Serial renewal timing') == int(enabled)
    assert server._settings.login not in caplog.text


def prepare_renewal_pattern(rig, interval_ms=595740, *, retry=False):
    """Keep the session fresh between two endpoints measured on the wire."""
    server._settings.poll_outputs = False
    server._settings.adaptive_serial_renewal = True
    server._settings.renewal_pattern_extra_ms = 100
    server._settings.login = '0123'
    idle = rig.frame(5, 0, bytes(2))
    rig.feed(rig.system(), idle, *([idle] if retry else []), rig.system())
    rig.bridge._poll()
    assert rig.bridge._alarm.serial_renewal_interval_ms is None
    rig.advance(2)
    rig.bridge._poll()
    assert rig.bridge._alarm.serial_renewal_interval_ms == 0
    # Sample sparsely on the virtual clock, always inside the 15 s freshness limit.
    rig.feed(rig.system() * 50)
    for _ in range(50):
        rig.advance(interval_ms / 50000)
        rig.bridge._poll()
    assert rig.bridge._alarm.serial_renewal_interval_ms == interval_ms
    rig.events.clear()


@pytest.mark.parametrize('rig', [96], indirect=True)
@pytest.mark.parametrize('interval,age,extra,adaptive,expected', [
    (595719, 1.7, 100, True, 0), (595720, 1.7, 100, True, 0.1),
    (595740, 1.7, 100, True, 0.1), (595760, 1.7, 100, True, 0.1),
    (595761, 1.7, 100, True, 0), (595761, 1.47, 100, True, 0.13),
    (595740, 1.47, 100, True, 0.2), (595740, 1.47, 25, True, 0.155),
    (595740, 1.47, 0, True, 0.13), (595740, 1.47, 100, False, 0),
    (595740, 1.2, 200, True, 0.2), (595740, 14.9, 200, True, 0),
])
def test_pattern_wait_only_on_first_login(rig, interval, age, extra, adaptive, expected, caplog):
    prepare_renewal_pattern(rig, interval, retry=True)
    server._settings.renewal_pattern_extra_ms = extra
    server._settings.adaptive_serial_renewal = adaptive
    idle = rig.frame(5, 0, bytes(2))
    rig.feed(idle, idle, rig.system(opened=1))
    rig.advance(age)
    start = pima.time.monotonic()
    caplog.set_level('DEBUG')
    rig.bridge._poll()
    assert rig.values('send') == [b'\x0f\x04', b'\x0f\x04', b'\x05\x00']
    assert [t - start for topic, _, t in rig.events if topic == 'send'] == pytest.approx(
        [expected, expected + 1, expected + 2], abs=1e-6)
    assert rig.bridge._alarm.serial_renewal_interval_ms == 0
    assert rig.bridge.get_status()['open zones'] == {1}
    assert len(rig.values('lab/last_success')) == 1
    assert not rig.values('lab/LWT')
    match = adaptive and extra > 0 and age < 14.8 and 595720 <= interval <= 595760
    assert caplog.text.count('Serial renewal pattern') == int(match)
    assert server._settings.login not in caplog.text


def test_pattern_uses_system_arrival_before_ack_and_interleaved_probe(rig):
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    alarm = rig.bridge._alarm
    rig.feed(rig.system(), rig.frame(5, 0, bytes(2)), rig.system())
    rig.bridge._poll()
    write = alarm._channel.write.side_effect

    def delayed_ack(packet):
        if packet[2:4] == b'\x05\x00':
            rig.advance(0.08)
        return write(packet)

    alarm._channel.write.side_effect = delayed_ack
    rig.bridge._poll()
    rig.advance(0.92)
    rig.feed(rig.system(), rig.system())
    rig.bridge._poll()
    assert alarm.serial_renewal_interval_ms == 1000
    assert alarm.read_probe_reply(server._settings.login)['logged in']
    assert alarm.serial_renewal_interval_ms == 2080


@pytest.mark.parametrize('case', ['recovery', 'login', 'failed_renewal'])
def test_pattern_forgets_previous_session(rig, case):
    prepare_renewal_pattern(rig)
    alarm = rig.bridge._alarm
    idle = rig.frame(5, 0, bytes(2))
    if case == 'recovery':
        rig.bridge._invalidate()
        rig.feed(rig.system())
        rig.bridge._poll()
    elif case == 'login':
        rig.feed(idle, rig.system())
        alarm.login(server._settings.login)
    else:
        rig.feed(idle, rig.system(authenticated=False))
        with pytest.raises(pima.Error, match='not authenticated'):
            rig.bridge._poll()
    assert alarm.serial_renewal_interval_ms is None


@pytest.mark.parametrize('pattern', [False, True])
@pytest.mark.parametrize('source', ['queued', 'dequeued', 'direct', 'arriving', 'stop'])
def test_adaptive_wait_yields_to_commands_and_shutdown(rig, source, pattern, monkeypatch):
    commands = queue.Queue()
    monkeypatch.setattr(server, '_commands', commands)
    if pattern:
        prepare_renewal_pattern(rig)
    else:
        server._settings.poll_outputs = False
        server._settings.adaptive_serial_renewal = True
        server._settings.login = '0123'
    rig.feed(rig.system(), rig.frame(5, 0, bytes(2)), rig.system())
    rig.bridge._poll()
    rig.advance(1.7 if pattern else 1.4)
    start = pima.time.monotonic()

    def interrupt(delay):
        rig.advance(delay)
        if delay < 1:
            assert rig.bridge.is_available()
            if source == 'stop':
                rig.bridge.stop()
            else:
                commands.put_nowait(object())

    if source in ('queued', 'dequeued'):
        commands.put_nowait(object())
        if source == 'dequeued':
            commands.get_nowait()
    elif source == 'direct':
        rig.bridge._waiting_commands = 1
    else:
        monkeypatch.setattr(pima.time, 'sleep', interrupt)
    if source == 'stop':
        with pytest.raises(pima.Error, match='Stopping'):
            rig.bridge._poll()
        assert rig.values('send') == [b'\x05\x00']
        assert len(rig.values('lab/last_success')) == 1
        return
    rig.bridge._poll()
    assert rig.values('send') == [b'\x05\x00', b'\x0f\x04', b'\x05\x00']
    times = [t for topic, data, t in rig.events if topic == 'send' and data == b'\x0f\x04']
    assert times == pytest.approx([start + (0.02 if source == 'arriving' else 0)], abs=1e-6)


@pytest.mark.parametrize('case', ['startup', 'tcp', 'invalid', 'silence'])
def test_adaptive_wait_not_used_outside_established_serial_idle(rig, case, monkeypatch):
    server._settings.poll_outputs = False
    server._settings.adaptive_serial_renewal = True
    server._settings.renewal_pattern_extra_ms = 100
    server._settings.login = '0123'
    hook = Mock(side_effect=AssertionError('unexpected renewal delay'))
    monkeypatch.setattr(rig.bridge, '_wait_for_renewal', hook)
    idle = rig.frame(5, 0, bytes(2))
    if case == 'startup':
        rig.feed(idle, idle, idle, rig.system())
        rig.bridge._poll()
        assert rig.bridge.is_available()
    else:
        rig.feed(rig.system())
        rig.bridge._poll()
        if case == 'tcp':
            server._settings.pima_host = 'example.invalid'
            get = Mock(return_value=rig.bridge.get_status())
            monkeypatch.setattr(rig.bridge._alarm, 'get_status', get)
            rig.bridge._poll()
            get.assert_called_once_with(poll_login=server._settings.login)
        else:
            packets = [] if case == 'silence' else [idle[:-1] + bytes([idle[-1] ^ 1])]
            feed_periodic_serial(rig, packets, 2)
            with pytest.raises(pima.Error):
                rig.bridge._poll()
            assert rig.values('send') == [b'\x05\x00']
    hook.assert_not_called()


@pytest.mark.parametrize('outputs', [False, True])
def test_adaptive_first_attempt_with_outputs_or_keepalive(rig, outputs):
    server._settings.adaptive_serial_renewal = True
    server._settings.session_keepalive_interval = 480
    server._settings.poll_outputs = outputs
    server._settings.login = '0123'
    extra = [rig.outputs(1)] if outputs else []
    rig.feed(rig.system(), *extra, rig.frame(5, 0, bytes(2)), rig.system(opened=1), *extra)
    rig.bridge._poll()
    rig.advance(1.5 - pima.time.monotonic())
    rig.bridge._poll()
    times = [t for topic, data, t in rig.events if topic == 'send' and data == b'\x0f\x04']
    assert times == pytest.approx([1.6])
    assert rig.values('send').count(b'\x0e\x03') == (2 if outputs else 0)
    assert rig.bridge.get_status()['outputs'] == ({0} if outputs else None)
    assert rig.bridge.get_status()['open zones'] == {1}
    assert len(rig.values('lab/last_success')) == 2


@pytest.mark.parametrize('failure', ['idles', 'crc', 'partial', 'write', 'unauthenticated'])
def test_renewal_retry_requires_valid_reply_and_never_loops(rig, failure):
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    idle = rig.frame(5, 0, bytes(2))
    packets = {'idles': [idle] * 8, 'crc': [idle[:-1] + bytes([idle[-1] ^ 1])],
               'partial': [idle[:5]], 'write': [idle], 'unauthenticated': [rig.system(authenticated=False)]}
    feed_periodic_serial(rig, [rig.system(), idle] + packets[failure], 2.1)
    rig.bridge._poll()
    if failure == 'write':
        port = rig.bridge._alarm._channel
        port.write.side_effect = [13, OSError('private transport detail')]
    with pytest.raises(pima.Error):
        rig.bridge._poll()
    if failure == 'write':
        assert port.write.call_count == 3  # initial ACK and two LOGIN attempts
    else:
        assert rig.values('send').count(b'\x0f\x04') == (2 if failure == 'idles' else 1)
    assert rig.bridge._alarm.last_login_at is None
    assert len(rig.values('lab/last_success')) == 1


def test_lost_renewal_never_replays_login_or_refreshes_timestamp(rig):
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    feed_periodic_serial(rig, [rig.system(), rig.frame(5, 0, bytes(2))], 5.3)
    rig.bridge._poll()
    with pytest.raises(pima.Error, match='timed out'):
        rig.bridge._poll()
    assert rig.values('send') == [b'\x05\x00', b'\x0f\x04']
    assert len(rig.values('lab/last_success')) == 1
    rig.advance(server.STATUS_TTL)
    rig.bridge.check_availability()
    assert rig.values('lab/LWT')[-1] == 'offline'


@pytest.mark.parametrize('rig', [32, 96, 144], indirect=True)
@pytest.mark.parametrize('damage', ['prefix', 'crc', 'cut', 'length', 'idle_crc', 'module'])
def test_resynchronize_without_publishing_damaged_sample(rig, damage):
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    bad = bytearray(rig.system(opened=1))
    if damage == 'prefix':
        bad = b'\x00\x01\x02\x03\xff\x0d'
    elif damage == 'crc':
        bad[-1] ^= 1
    elif damage == 'cut':
        bad = bad[:19]
    elif damage == 'length':
        bad[0] = 250
    elif damage == 'idle_crc':
        bad = bytearray(rig.frame(5, 0, bytes(2)))
        bad[-1] ^= 1
    else:
        bad[1] ^= 1
        bad[-2:] = rig.bridge._alarm._crc(bytes(bad[:-2])).to_bytes(2, 'big')
    feed_periodic_serial(rig, [rig.system(), bad, rig.system(opened=2)], 5.3)
    rig.bridge._poll()
    rig.advance(1)
    rig.bridge._poll()
    assert rig.values('send') == [b'\x05\x00'] * 2
    assert [z['open zones'] for z in rig.values('lab/zones')] == [[], [2]]
    assert rig.values('lab/LWT') == ['online']
    assert len(rig.values('lab/last_success')) == 2
    assert pima.time.monotonic() == pytest.approx(10.6)


def test_overlapping_length_cannot_consume_next_header(rig):
    server._settings.poll_outputs = False
    rig.feed(b'\x00\xfc\x0d\x05\x01', rig.system(opened=4), rig.system(opened=8))
    rig.bridge._poll()
    rig.bridge._poll()
    assert [z['open zones'] for z in rig.values('lab/zones')] == [[3], [4]]


def test_idle_bytes_inside_valid_system_do_not_trigger_login(rig):
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    status = bytearray(rig.system())
    status[7:18] = rig.frame(5, 0, bytes(2))
    status[-2:] = rig.bridge._alarm._crc(bytes(status[:-2])).to_bytes(2, 'big')
    rig.feed(rig.system(), status)
    rig.bridge._poll()
    rig.bridge._poll()
    assert rig.values('send') == [b'\x05\x00'] * 2
    assert len(rig.values('lab/last_success')) == 2


@pytest.mark.parametrize('rig', [96], indirect=True)
def test_first_silence_listens_offline_without_reopening_or_allowing_commands(rig, monkeypatch):
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    alarm = rig.bridge._alarm
    port = alarm._channel
    feed_periodic_serial(rig, [rig.system(), rig.system(opened=1)], 9)
    rig.bridge._poll()
    rig.advance(1)
    waits = []

    def wait(delay):
        waits.append(delay)
        assert rig.bridge._alarm is alarm
        port.close.assert_not_called()
        if len(waits) == 1:
            assert pima.time.monotonic() == 8
            assert rig.values('lab/LWT') == ['online', 'offline']
            assert len(rig.values('lab/last_success')) == 1
            assert not rig.bridge.is_available()
            with pytest.raises(pima.CommandCancelled):
                rig.bridge.arm(pima.Arm.HOME1, {1})
        else:
            assert rig.bridge.get_status()['open zones'] == {1}
            assert pima.time.monotonic() == 9
            assert rig.values('lab/LWT') == ['online', 'offline', 'online']
            rig.bridge.stop()

    monkeypatch.setattr(rig.bridge._halt, 'wait', wait)
    rig.bridge.run()
    assert waits == [0, 1]
    assert rig.values('send') == [b'\x05\x00'] * 2
    assert len(rig.values('lab/last_success')) == 2


@pytest.mark.parametrize('rig', [96], indirect=True)
def test_long_silence_restores_only_live_sample(rig, monkeypatch):
    server._settings.poll_outputs = False
    server._settings.serialport = 'simulated'
    server._settings.login = '0123'
    port = rig.bridge._alarm._channel
    # Model slow close on a USB adapter and a new SYSTEM after a 44 s gap.
    port.close.side_effect = lambda: rig.advance(1.1)
    feed_periodic_serial(rig, [rig.system(), rig.system(opened=2)], 44)
    rig.bridge._poll()
    rig.advance(1)
    waits = []

    def wait(delay):
        waits.append(delay)
        assert len(waits) <= 5
        if rig.bridge.is_available():
            assert rig.bridge.get_status()['open zones'] == {2}
            assert pima.time.monotonic() == pytest.approx(44)
            assert port.close.call_count == 3
            assert rig.values('lab/LWT') == ['online', 'offline', 'online']
            rig.bridge.stop()
        else:
            assert len(rig.values('lab/last_success')) == 1
            rig.advance(delay)

    monkeypatch.setattr(rig.bridge._halt, 'wait', wait)
    rig.bridge.run()
    assert waits == [0, 1, 2, 4, 1]
    assert len(rig.values('lab/last_success')) == 2
    assert rig.values('send') == [b'\x05\x00'] * 2


@pytest.mark.parametrize('reply', [False, True])
def test_recovery_still_requires_configured_outputs(rig, monkeypatch, reply):
    server._settings.poll_outputs = True
    server._settings.login = '0123'
    rig.feed(rig.system(), rig.outputs())
    rig.bridge._poll()
    feed_periodic_serial(rig, [], 2)
    waits = []

    def wait(delay):
        waits.append(delay)
        if len(waits) == 1:
            assert not rig.bridge.is_available()
            rig.feed(rig.system(opened=1), rig.outputs(1) if reply else b'')
            return
        assert rig.bridge.is_available() is reply
        if reply:
            assert rig.bridge.get_status()['outputs'] == {0}
        else:
            assert rig.values('lab/LWT') == ['online', 'offline']
        rig.bridge.stop()

    monkeypatch.setattr(rig.bridge._halt, 'wait', wait)
    rig.bridge.run()
    assert waits == [0, 1]
    assert len(rig.values('lab/last_success')) == 2  # both SYSTEMs were genuine


def test_failed_serial_open_does_not_log_driver_text(monkeypatch, caplog):
    failure = OSError('private driver code', 'private device path')
    monkeypatch.setattr(pima.serial, 'Serial', Mock(side_effect=failure))
    with pytest.raises(pima.Error) as exc:
        pima.Alarm(96, serialport='simulated')
    assert 'Serial open failed' in caplog.text
    assert 'private' not in caplog.text + str(exc.value)


def test_persistent_silence_reopens_with_bounded_backoff(rig, monkeypatch):
    server._settings.poll_outputs = False
    server._settings.serialport = 'simulated'
    server._settings.login = '0123'
    port = rig.bridge._alarm._channel
    feed_periodic_serial(rig, [rig.system()], 2)
    rig.bridge._poll()
    waits = []

    def wait(delay):
        waits.append(delay)
        assert not rig.bridge.is_available()
        assert port.close.call_count == len(waits) - 1
        rig.advance(delay)
        if len(waits) == 9:
            rig.bridge.stop()

    monkeypatch.setattr(rig.bridge._halt, 'wait', wait)
    rig.bridge.run()
    assert waits == [0, 1, 2, 4, 8, 16, 32, 60, 60]
    assert rig.values('lab/LWT') == ['online', 'offline']
    assert len(rig.values('lab/last_success')) == 1
    assert rig.values('send') == [b'\x05\x00']


@pytest.mark.parametrize('fault,diagnostic', [
    ('crc', 'bad CRC candidate'), ('cut', 'incomplete or invalid frame'),
    ('unplug', 'Serial read failed'), ('write', 'Serial write failed')])
def test_damaged_or_failed_io_closes_immediately_without_leaks(rig, monkeypatch, caplog, fault, diagnostic):
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    caplog.set_level('DEBUG')
    port = rig.bridge._alarm._channel
    rig.feed(rig.system())
    rig.bridge._poll()
    packet = rig.system(opened=1)
    if fault == 'unplug':
        port.read.side_effect = OSError(5, 'private transport detail')
    elif fault == 'write':
        rig.feed(packet)
        port.write.side_effect = OSError(5, 'private transport detail')
    else:
        bad = packet[:-1] + bytes([packet[-1] ^ 1]) if fault == 'crc' else packet[:12]
        feed_periodic_serial(rig, [bad], 2)

    def wait(delay):
        assert delay == 2
        port.close.assert_called_once()
        assert not rig.bridge.is_available()
        rig.bridge.stop()

    monkeypatch.setattr(rig.bridge._halt, 'wait', wait)
    rig.bridge.run()
    assert diagnostic in caplog.text
    assert 'private transport detail' not in caplog.text
    assert rig.values('lab/LWT') == ['online', 'offline']
    assert len(rig.values('lab/last_success')) == 1


def test_serial_noise_has_bounded_cost_and_never_authenticates(rig):
    rig.feed(b'\x00' * 1100, rig.system())
    with pytest.raises(pima.Error):
        rig.bridge._poll()
    assert rig.bridge._alarm._channel.read.call_count <= 1024
    assert not rig.values('send')
    assert not rig.bridge.is_available()


def test_brief_open_only_in_intermediate_frame(rig):
    r = rig
    r.feed(r.system(), r.system(opened=1), r.outputs(), r.system(), r.outputs())
    r.bridge._poll()
    r.bridge._poll()
    assert [z['open zones'] for z in r.values('lab/zones')] == [[], [1], []]
    assert [s['open zones'] for s in r.values('lab/status')] == [[1], []]


def test_discovery_and_sirens_remain_independent_of_zones(rig):
    r = rig
    server.mqtt_publish_discovery()
    configs = {v['unique_id']: v for t, v, _ in r.events if t.startswith('ha/')}
    panel = configs['pima_alarm']
    sensor = configs['pima_alarm_last_success']
    assert sensor['device'] == panel['device']
    assert sensor['device_class'] == 'timestamp'
    assert sensor['state_topic'] == 'lab/last_success'
    assert 'availability_topic' not in sensor
    assert panel['state_topic'] == 'lab/status'
    for suffix in ('open', 'alarming'):
        cfg = configs['pima_alarm_zone_1_' + suffix]
        assert cfg['state_topic'] == 'lab/zones'
        assert cfg['availability_topic'] == panel['availability_topic'] == 'lab/LWT'
        assert jinja2.Template(cfg['value_template']).render(
            value_json={'open zones': [1], 'alarmed zones': [1]}) == 'on'
    template = jinja2.Template(panel['value_template'])
    r.feed(r.system(), r.outputs(1), r.system(opened=1), r.system(alarming=1), r.outputs(2),
           r.system(alarming=1), r.outputs(4))
    for _ in range(3):
        r.bridge._poll()
    assert [template.render(value_json=v) for v in r.values('lab/status')] == [
        'triggered', 'triggered', 'armed_away']
    assert r.values('lab/zones')[-1]['alarmed zones'] == [1]


CANONICAL = 'ha/alarm_control_panel/pima_alarm/config'
DUPLICATE = 'ha/alarm_control_panel/pima_alarm/pima_alarm/config'


@pytest.fixture
def discovery_broker(rig):
    """Simulate retained MQTT storage and replay without running HA or a broker."""
    client = server._mqtt_client
    callbacks = {}
    retained = {}
    publications = []
    client.message_callback_add.side_effect = callbacks.__setitem__
    client.message_callback_remove.side_effect = callbacks.pop
    client.subscribe.return_value = (server.mqtt.MQTT_ERR_SUCCESS, 1)

    def publish(topic, payload, retain, qos=0):
        assert retain
        publications.append((topic, payload))
        if payload:
            retained[topic] = payload
        else:
            retained.pop(topic, None)
        return SimpleNamespace(rc=server.mqtt.MQTT_ERR_SUCCESS)

    def replay(topic, *, retain=True, dup=False):
        if topic in retained and topic in callbacks:
            msg = SimpleNamespace(topic=topic, payload=retained[topic], retain=retain, dup=dup)
            callbacks[topic](client, None, msg)

    client.publish.side_effect = publish
    server.mqtt_publish_discovery()
    old = json.loads(retained[CANONICAL])
    old['supported_features'].append('trigger')
    old['value_template'] = 'previous template'
    retained[DUPLICATE] = server.to_json(old)
    publications.clear()
    return SimpleNamespace(retained=retained, publications=publications, replay=replay,
                           callbacks=callbacks, client=client)


def test_normal_reconnect_only_refreshes_original_panel_topic(rig, discovery_broker):
    b = discovery_broker
    before = b.retained[DUPLICATE]
    rig.reconnect()
    assert b.retained[DUPLICATE] == before
    assert [t for t, _ in b.publications if '/alarm_control_panel/' in t] == [CANONICAL]
    assert not b.callbacks
    b.client.subscribe.assert_called_once_with('lab/command', qos=0)


@pytest.mark.parametrize('first,second', [(CANONICAL, DUPLICATE), (DUPLICATE, CANONICAL)])
def test_verified_cleanup_preserves_identity_and_existing_topics(rig, discovery_broker, first, second):
    b = discovery_broker
    old = json.loads(b.retained[DUPLICATE])
    other = 'ha/alarm_control_panel/other/config'
    b.retained[other] = b'unrelated'
    server._settings.cleanup_legacy_panel = True
    server._settings.trigger_from_outputs = False
    rig.reconnect()
    b.client.subscribe.assert_any_call([(CANONICAL, 1), (DUPLICATE, 1)])
    b.client.subscribe.assert_any_call('lab/command', qos=0)
    before = b.retained.copy()
    b.replay(first)
    assert b.retained == before
    b.replay(second)
    del before[DUPLICATE]
    assert b.retained == before
    assert not b.callbacks
    b.client.publish.assert_any_call(DUPLICATE, payload=b'', qos=0, retain=True)
    panel = json.loads(b.retained[CANONICAL])
    for key in ('unique_id', 'device', 'state_topic', 'command_topic', 'availability_topic'):
        assert panel[key] == old[key]
    assert panel['unique_id'] == 'pima_alarm'
    assert render_panel(panel, 'triggered') == 'triggered'
    assert render_panel(panel, {'partitions': {'1': 'home1'}, 'outputs': [0]}) == 'armed_home'
    for sensor in ('pima_alarm_zone_1_open', 'pima_alarm_zone_1_alarming'):
        cfg = json.loads(b.retained[f'ha/binary_sensor/{sensor}/pima_alarm/config'])
        assert cfg['unique_id'] == sensor and cfg['state_topic'] == 'lab/zones'
    diag = json.loads(b.retained['ha/sensor/pima_alarm_last_success/pima_alarm/config'])
    assert diag['unique_id'] == 'pima_alarm_last_success'
    rig.reconnect()
    b.replay(CANONICAL)
    b.replay(DUPLICATE)
    assert [v for topic, v in b.publications if topic == DUPLICATE] == [b'']
    assert all(v for topic, v in b.publications if topic == CANONICAL)


@pytest.mark.parametrize('problem', [
    'not_retained', 'dup', 'changed', 'invalid', 'expired', 'reconnect',
    'unique_id', 'state_topic', 'command_topic', 'availability_topic', 'device',
    'no_read_access', 'publish_failed', 'absent',
])
def test_unverified_discovery_never_clears_duplicate(rig, discovery_broker, problem):
    b = discovery_broker
    server._settings.cleanup_legacy_panel = True
    if problem == 'no_read_access':
        b.client.subscribe.return_value = (server.mqtt.MQTT_ERR_NO_CONN, None)
    if problem == 'publish_failed':
        b.client.publish.side_effect = lambda *a, **k: SimpleNamespace(rc=server.mqtt.MQTT_ERR_NO_CONN)
    rig.reconnect()
    if problem in ('no_read_access', 'publish_failed'):
        assert not b.callbacks
    if problem == 'changed':
        b.retained[CANONICAL] = b'{}'
    if problem == 'absent':
        del b.retained[CANONICAL]
    b.replay(CANONICAL)
    if problem == 'reconnect':
        rig.reconnect()
    if problem == 'expired':
        rig.advance(16)
    if problem == 'invalid':
        b.retained[DUPLICATE] = b'{bad json'
    if problem in ('unique_id', 'state_topic', 'command_topic', 'availability_topic', 'device'):
        old = json.loads(b.retained[DUPLICATE])
        old[problem] = 'unrelated'
        b.retained[DUPLICATE] = server.to_json(old)
    b.replay(DUPLICATE, retain=problem != 'not_retained', dup=problem == 'dup')
    assert DUPLICATE in b.retained
    assert all(topic != DUPLICATE for topic, _ in b.publications)
    assert not rig.values('send')


def panel_config(r):
    server.mqtt_publish_discovery()
    return r.values(CANONICAL)[-1]


@pytest.mark.parametrize('mask', range(64))
def test_visible_modes_do_not_change_permissions_or_panel_identity(rig, mask):
    features = ['arm_home', 'arm_night', 'arm_away', 'arm_vacation', 'arm_custom_bypass', 'trigger']
    for i, feature in enumerate(features):
        setattr(server._settings, 'show_' + feature, bool(mask & (1 << i)))
    panel = panel_config(rig)
    assert panel['supported_features'] == [f for i, f in enumerate(features) if mask & (1 << i)]
    assert panel['unique_id'] == 'pima_alarm'
    assert panel['device']['sw_version'] == server.VERSION
    assert json.loads(panel['payload_disarm'])['mode'] == 'disarm'
    for action in features[3:]:
        assert ('payload_' + action in panel) == (action in panel['supported_features'])
    assert not server._settings.allow_remote_disarm
    assert render_panel(panel, {'partitions': {'1': 'home2'}, 'outputs': []}) == 'armed_night'


def render_panel(config, payload):
    template = jinja2.Template(config['value_template'], undefined=jinja2.StrictUndefined)
    if isinstance(payload, str):
        return template.render(value=payload)
    return template.render(value=json.dumps(payload), value_json=payload)


@pytest.mark.parametrize('rig', [32, 96, 144], indirect=True)
def test_system_only_poll_and_recovery(rig):
    r = rig
    server._settings.poll_outputs = False
    panel = panel_config(r)
    r.feed(r.system(opened=1, alarming=1), r.system(opened=1, alarming=1))
    r.bridge._poll()
    r.advance(1)
    r.bridge._poll()
    assert r.values('send') == [b'\x05\x00'] * 2
    assert r.values('lab/zones') == [{'open zones': [1], 'alarmed zones': [1]}]
    assert len(r.values('lab/last_success')) == 2
    status, = r.values('lab/status')
    assert status['outputs'] is None
    assert r.bridge.get_status()['outputs'] is None
    assert render_panel(panel, status) == 'armed_away'
    assert render_panel(panel, 'triggered') == 'triggered'
    assert r.bridge.is_available()
    r.advance(server.STATUS_TTL)
    r.bridge.check_availability()
    assert r.values('lab/LWT') == ['online', 'offline']
    r.reconnect()
    assert r.values('lab/status') == [status]
    r.feed(r.system(mode=0))
    r.bridge._poll()
    assert r.values('lab/LWT')[-1] == 'online'
    assert render_panel(panel, r.values('lab/status')[-1]) == 'disarmed'


@pytest.mark.parametrize('mode,expected', [(pima.Arm.HOME1, 'home1'), (pima.Arm.DISARM, 'disarm')])
def test_system_only_uses_real_arm_reply_without_output_request(rig, mode, expected):
    r = rig
    server._settings.poll_outputs = False
    r.feed(r.system(), r.system(), r.system(mode=mode.value[0]))
    r.bridge._poll()
    status = r.bridge.arm(mode, {1})
    assert b'\x0e\x03' not in r.values('send')
    assert status['outputs'] is None
    assert status['partitions'][1] == expected
    assert len(r.values('lab/last_success')) == 2


def start_probe(r):
    server._settings.poll_outputs = False
    server._settings.trigger_from_outputs = False
    server._settings.session_keepalive_interval = 480
    server._settings.login = '0123'
    r.feed(r.system())
    r.bridge._poll()
    r.advance(479)
    r.feed(r.system())
    r.bridge._poll()
    assert r.values('send') == [b'\x05\x00'] * 2
    r.advance(1)


@pytest.mark.parametrize('rig', [96], indirect=True)
@pytest.mark.parametrize('trigger', [False, True])
def test_serial_probe_does_not_invent_status_or_trigger(rig, trigger):
    r = rig
    start_probe(r)
    server._settings.trigger_from_outputs = trigger
    panel = panel_config(r)
    r.events.clear()
    r.feed(r.system(opened=1), r.outputs(3))
    r.bridge._poll()
    assert r.values('send') == [b'\x0e\x03', b'\x05\x00']
    writes = r.bridge._alarm._channel.write.call_args_list[-2:]
    assert [len(call.args[0]) for call in writes] == [9, 7]
    assert writes[0].args[0][2:7] == b'\x0e\x03\x02\x00\x00'
    assert [t for topic, _, t in r.events if topic == 'lab/last_success'] == [480]
    assert len(r.values('lab/last_success')) == 1
    status, = r.values('lab/status')
    assert status['outputs'] is None and r.bridge.get_status()['outputs'] is None
    assert render_panel(panel, status) == 'armed_away'
    assert render_panel(panel, 'triggered') == 'triggered'
    r.advance(server.STATUS_TTL - 1)  # One second already elapsed in send.
    r.bridge.check_availability()
    assert not r.bridge.is_available()
    assert r.values('lab/LWT') == ['offline']


@pytest.mark.parametrize('rig', [96], indirect=True)
def test_two_second_stream_with_two_probes(rig):
    r = rig
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    server._settings.session_keepalive_interval = 480
    for second in range(0, 964, 2):
        assert pima.time.monotonic() <= second
        r.advance(second - pima.time.monotonic())
        r.feed(r.system(), *([r.outputs(3)] if second in (480, 960) else []))
        r.bridge._poll()
    assert [t for topic, value, t in r.events if topic == 'send' and value == b'\x0e\x03'] == [480, 960]
    assert len(r.values('lab/last_success')) == 482
    assert r.values('lab/LWT') == ['online']
    assert len(r.values('lab/status')) == 1


@pytest.mark.parametrize('case', ['default', 'tcp', 'regular'])
def test_no_extra_probe_on_other_paths(rig, case):
    r = rig
    server._settings.login = '0123'
    server._settings.poll_outputs = case == 'regular'
    if case != 'default':
        server._settings.session_keepalive_interval = 480
    if case == 'tcp':
        server._settings.pima_host = 'simulated.invalid'
    for when in (0, 479, 482):
        r.advance(when - pima.time.monotonic())
        r.feed(r.system(), r.outputs())
        r.bridge._poll()
    assert r.values('send').count(b'\x0e\x03') == (3 if case == 'regular' else 0)


@pytest.mark.parametrize('rig', [32, 96, 144], indirect=True)
@pytest.mark.parametrize('kind', [5, 15])
def test_single_response_per_frame_when_probe_due(rig, kind):
    """Reject a second write before the next simulated panel frame."""
    start_probe(rig)
    rig.events.clear()
    port = rig.bridge._alarm._channel
    expected = iter([b'\x0e\x03', b'\x05\x00', b'\x05\x00'])
    data = BytesIO(rig.system(opened=1))
    replies = iter([rig.outputs(3, kind), rig.system(), b''])
    write = port.write.side_effect

    def respond(packet):
        nonlocal data
        assert data.read() == b''
        assert packet[2:4] == next(expected)
        assert int.from_bytes(packet[-2:], 'big') == rig.bridge._alarm._crc(packet[:-2])
        data = BytesIO(next(replies))
        return write(packet)

    port.read.side_effect = lambda size: data.read(size)
    port.write.side_effect = respond
    rig.bridge._poll()
    assert rig.bridge.get_status()['open zones'] == {1}
    rig.bridge._poll()
    assert rig.bridge.get_status()['open zones'] == set()
    assert rig.values('send') == [b'\x0e\x03', b'\x05\x00', b'\x05\x00']
    assert len(rig.values('lab/last_success')) == 2


def test_probe_write_failure_never_replays_or_publishes_success(rig):
    start_probe(rig)
    rig.events.clear()
    port = rig.bridge._alarm._channel
    port.write.reset_mock()
    port.write.side_effect = OSError('simulated adapter failure')
    rig.feed(rig.system(), rig.system())
    with pytest.raises(pima.Error, match='Channel write failed'):
        rig.bridge._poll()
    assert port.write.call_count == 1
    assert port.write.call_args.args[0][2:4] == b'\x0e\x03'
    assert not rig.values('lab/last_success')


def test_command_arriving_during_serial_read_keeps_reply_slot(rig, monkeypatch):
    start_probe(rig)
    rig.events.clear()
    commands = queue.Queue()
    monkeypatch.setattr(server, '_commands', commands)
    rig.feed(rig.system())
    alarm = rig.bridge._alarm
    read = alarm._read_serial_status

    def read_with_command(**kwargs):
        frame = read(**kwargs)
        commands.put_nowait((480, pima.Arm.HOME1, {1}))
        return frame

    monkeypatch.setattr(alarm, '_read_serial_status', read_with_command)
    rig.bridge._poll()
    assert rig.values('send') == [b'\x05\x00']
    assert commands.qsize() == 1


@pytest.mark.parametrize('invalid', ['expired', 'truncated', 'wrong_address'])
def test_probe_requires_authenticated_complete_serial_system(rig, invalid):
    start_probe(rig)
    rig.events.clear()
    if invalid == 'expired':
        packet = rig.system(authenticated=False)
    elif invalid == 'wrong_address':
        packet = rig.frame(5, 1, rig.system()[7:-2], address=1)
    else:
        packet = rig.frame(5, 1, b'\x01')
    claim = Mock(return_value=True)
    rig.feed(packet)
    try:
        result = rig.bridge._alarm.get_status(max_retries=1, poll_login='0123', claim_probe=claim)
    except pima.Error:
        assert invalid != 'expired'
    else:
        assert not result['logged in'] and invalid == 'expired'
    claim.assert_not_called()
    assert rig.values('send') == [b'\x05\x00']


def test_probe_interleaved_system_is_observed_without_retry(rig):
    r = rig
    start_probe(r)
    r.events.clear()
    r.feed(r.system(opened=1), r.system(alarming=1), r.outputs(3), r.system())
    r.bridge._poll()
    assert r.values('send') == [b'\x0e\x03', b'\x05\x00']
    assert r.bridge.get_status()['alarmed zones'] == {1}
    r.bridge._poll()
    assert r.values('send').count(b'\x0e\x03') == 1
    assert len(r.values('lab/last_success')) == 3
    assert [z['open zones'] for z in r.values('lab/zones')] == [[1], [], []]
    assert r.bridge.get_status()['outputs'] is None


@pytest.mark.parametrize('failure', ['missing', 'crc', 'unexpected'])
def test_probe_failure_does_not_retry_or_extend_freshness(rig, failure):
    r = rig
    start_probe(r)
    r.events.clear()
    bad = r.outputs()[:-1] + bytes([r.outputs()[-1] ^ 1])
    reply = {'missing': b'', 'crc': bad, 'unexpected': r.frame(5, 2, bytes(4))}[failure]
    r.feed(r.system(), reply)
    r.bridge._poll()
    assert r.bridge.is_available() and r.bridge._last_success == 480
    r.feed(r.system(opened=1))
    r.bridge._poll()
    assert r.values('send') == [b'\x0e\x03', b'\x05\x00']
    assert r.bridge.get_status()['open zones'] == {1}
    assert len(r.values('lab/last_success')) == 2


@pytest.mark.parametrize('adaptive', [False, True])
@pytest.mark.parametrize('during_probe', [False, True])
def test_idle_renews_and_restarts_probe_timer(rig, during_probe, adaptive):
    r = rig
    start_probe(r)
    server._settings.adaptive_serial_renewal = adaptive
    r.events.clear()
    idle = r.frame(5, 0, bytes(2))
    r.feed(*([r.system()] if during_probe else []), idle, r.system(opened=1))
    r.bridge._poll()
    assert r.values('send') == ([b'\x0e\x03'] if during_probe else []) + [b'\x0f\x04', b'\x05\x00']
    times = [t for topic, data, t in r.events if topic == 'send' and data == b'\x0f\x04']
    assert times == pytest.approx([481 if during_probe else 480 + (0.2 if adaptive else 0)])
    assert r.bridge.get_status()['open zones'] == {1}
    r.advance(478)
    r.feed(r.system())
    r.bridge._poll()
    r.advance(1)
    r.feed(r.system())
    r.bridge._poll()
    assert r.values('send').count(b'\x0f\x04') == 1
    assert r.values('send').count(b'\x0e\x03') == int(during_probe)
    r.advance(1)
    r.feed(r.system(), r.outputs())
    r.bridge._poll()
    assert r.values('send').count(b'\x0e\x03') == int(during_probe) + 1


def test_probe_cannot_accept_expired_session(rig):
    start_probe(rig)
    rig.feed(rig.system(), rig.system(authenticated=False))
    with pytest.raises(pima.Error, match='Unauthenticated'):
        rig.bridge._poll()


@pytest.mark.parametrize('dequeued', [False, True])
def test_pending_command_preempts_due_probe(rig, monkeypatch, dequeued):
    start_probe(rig)
    commands = queue.Queue()
    monkeypatch.setattr(server, '_commands', commands)
    commands.put((480, pima.Arm.HOME1, {1}))
    pending = commands.get_nowait() if dequeued else None
    rig.feed(rig.system(), rig.system(), rig.system(mode=2))
    rig.bridge._poll()
    _, mode, parts = pending or commands.get_nowait()
    rig.bridge.arm(mode, parts)
    commands.task_done()
    rig.feed(rig.system(mode=2))
    rig.bridge._poll()
    assert b'\x0e\x03' not in rig.values('send')
    assert rig.values('send').count(b'\x19\x01') == 1


@pytest.mark.parametrize('delay', [1.85, 2.25, 2.7])
def test_delayed_system_after_probe_preserves_next_read(rig, delay):
    start_probe(rig)
    rig.events.clear()
    stream = BytesIO(rig.system())
    delayed = BytesIO(rig.system(opened=1))
    due = pima.time.monotonic() + delay

    def read(size):
        chunk = stream.read(size)
        if chunk:
            return chunk
        wait = max(0, due - pima.time.monotonic())
        rig.advance(min(wait, 1))
        return b'' if wait > 1 else delayed.read(size)

    rig.bridge._alarm._channel.read.side_effect = read
    rig.bridge._poll()
    if delay > 2:
        assert pima.time.monotonic() == 482
        rig.advance(1)
        rig.bridge._poll()
    assert rig.bridge.get_status()['open zones'] == {1}
    assert len(rig.values('lab/last_success')) == 2
    assert rig.values('send').count(b'\x0e\x03') == 1


def test_probe_resynchronizes_after_corrupt_length(rig):
    start_probe(rig)
    rig.feed(rig.system(), b'\xff\x01\x02', rig.system(opened=1))
    rig.bridge._poll()
    assert rig.bridge.get_status()['open zones'] == {1}
    assert rig.values('send').count(b'\x0e\x03') == 1


def test_probe_does_not_hide_unplugged_adapter(rig, monkeypatch):
    start_probe(rig)
    wire = BytesIO(rig.system())

    def read(size):
        data = wire.read(size)
        if not data:
            raise OSError('simulated unplug')
        return data

    rig.bridge._alarm._channel.read.side_effect = read
    def backoff(delay):
        assert delay == 2 and rig.bridge._alarm is None
        assert rig.values('lab/LWT')[-1] == 'offline'
        rig.bridge.stop()

    monkeypatch.setattr(rig.bridge._halt, 'wait', backoff)
    rig.bridge.run()
    assert rig.values('lab/LWT')[-1] == 'offline'
    assert not rig.bridge.is_available()


def test_direct_command_waiting_for_port_skips_probe(rig, monkeypatch):
    start_probe(rig)
    rig.feed(rig.system(), rig.system(), rig.system(mode=2))
    lock = Mock()

    def acquire(timeout):
        rig.bridge._poll()
        return True

    lock.acquire.side_effect = acquire
    monkeypatch.setattr(rig.bridge, '_alarm_lock', lock)
    rig.bridge.arm(pima.Arm.HOME1, {1})
    assert b'\x0e\x03' not in rig.values('send')
    assert rig.values('send').count(b'\x19\x01') == 1


def test_system_only_rejects_untrusted_panel(rig, monkeypatch):
    r = rig
    server._settings.poll_outputs = False
    monkeypatch.setattr(r.bridge._alarm, 'login', Mock(return_value={'logged in': False}))
    r.feed(r.system(authenticated=False))
    with pytest.raises(pima.Error):
        r.bridge._poll()
    assert not r.bridge.is_available()
    for topic in ('lab/status', 'lab/zones', 'lab/last_success'):
        assert not r.values(topic)


@pytest.mark.parametrize('muted', [False, True])
def test_external_trigger_keeps_siren_and_zone_telemetry_independent(rig, muted):
    r = rig
    server._settings.trigger_from_outputs = False
    config = panel_config(r)
    assert config['unique_id'] == 'pima_alarm'
    assert config['state_topic'] == 'lab/status'
    assert config['availability_topic'] == 'lab/LWT'
    assert 'trigger' not in config['supported_features']
    r.feed(r.system(), r.system(alarming=1), r.outputs(3))
    r.bridge._poll()
    assert b'\x0e\x03' in r.values('send')
    sample = r.values('lab/status')[-1]
    assert sample['outputs'] == [0, 1]
    assert r.values('lab/zones')[-1]['alarmed zones'] == [1]
    # The existing automation sends one non-retained event only when unmuted.
    payloads = [sample] if muted else [sample, 'triggered']
    assert [render_panel(config, v) for v in payloads] == (
        ['armed_away'] if muted else ['armed_away', 'triggered'])
    r.reconnect()
    assert render_panel(panel_config(r), r.values('lab/status')[-1]) == 'armed_away'
    assert r.values('lab/status')[-1]['outputs'] == [0, 1]
    assert r.values('lab/LWT')[-1] == 'online'
    r.feed(r.system(mode=0), r.outputs())
    r.bridge._poll()
    assert render_panel(config, r.values('lab/status')[-1]) == 'disarmed'


def test_missing_required_output_sample_cannot_authorize_commands(rig, monkeypatch):
    server._settings.trigger_from_outputs = False
    monkeypatch.setattr(rig.bridge._alarm, 'get_outputs', Mock(return_value=None))
    rig.feed(rig.system())
    with pytest.raises(pima.Error):
        rig.bridge._poll()
    assert not rig.bridge.is_available()
    assert not rig.values('lab/status')


def test_external_trigger_still_requires_verified_outputs_when_polled(rig):
    r = rig
    server._settings.trigger_from_outputs = False
    r.feed(r.system(), r.outputs(1))
    r.bridge._poll()
    r.feed(r.system(opened=1), r.outputs(0, 14))
    with pytest.raises(pima.Error):
        r.bridge._poll()
    assert [v['outputs'] for v in r.values('lab/status')] == [[0]]
    assert r.values('lab/zones')[-1]['open zones'] == [1]


@pytest.mark.parametrize('poll,physical', [(True, True), (True, False), (False, True), (False, False)])
def test_discovery_only_allows_explicit_external_states(rig, poll, physical):
    server._settings.poll_outputs = poll
    server._settings.trigger_from_outputs = physical
    config = panel_config(rig)
    for text in ('triggered', 'arming', 'disarming'):
        assert render_panel(config, text) == ('unknown' if poll and physical else text)
    for invalid in ('disarmed', 'armed_away', 'disarm', 'unexpected', '', 'TRIGGERED', {}, None):
        assert render_panel(config, invalid) == 'unknown'
    for mode, expected in [('home1', 'armed_home'), ('home2', 'armed_night'),
                           ('full_arm', 'armed_away'), ('disarm', 'disarmed')]:
        data = {'partitions': {'1': mode}, 'outputs': [0], 'alarmed zones': [1]}
        assert render_panel(config, data) == ('triggered' if poll and physical else expected)
        data['outputs'] = []
        assert render_panel(config, data) == expected
        data.pop('outputs')
        assert render_panel(config, data) == ('unknown' if poll and physical else expected)


def test_unchanged_status_updates_only_timestamp_and_reconnect_preserves_it(rig):
    r = rig
    for _ in range(2):
        r.feed(r.system(), r.outputs())
        r.bridge._poll()
    stamps = [datetime.fromisoformat(s) for s in r.values('lab/last_success')]
    assert len(stamps) == 2 and stamps[1] - stamps[0] == timedelta(seconds=1)
    assert stamps[1].tzinfo == timezone.utc
    assert len(r.values('lab/status')) == len(r.values('lab/zones')) == 1
    r.advance(2)
    r.reconnect()
    assert r.values('lab/last_success')[-1] == r.values('lab/last_success')[-2]
    assert r.values('lab/LWT') == ['online', 'offline', 'online']
    assert len(r.values('lab/status')) == len(r.values('lab/zones')) == 2


def test_recovery_between_watchdog_ticks(rig):
    r = rig
    r.feed(r.system(), r.outputs(1))
    r.bridge._poll()
    r.advance(server.STATUS_TTL - 1)  # age is measured at SYSTEM reception
    r.reconnect()
    assert not r.bridge.is_available()
    assert r.values('lab/LWT')[-1] == 'offline'
    assert len(r.values('lab/status')) == 1
    r.feed(r.system(), r.outputs(1))
    r.bridge._poll()
    r.bridge.check_availability()
    assert r.values('lab/LWT')[-1] == 'online'
    assert len(r.values('lab/zones')) == 2
    assert [topic for topic, _, _ in r.events][-3:] == ['lab/zones', 'lab/status', 'lab/LWT']
    r.advance(server.STATUS_TTL)
    r.bridge.check_availability()
    assert r.values('lab/LWT')[-1] == 'offline'


@pytest.mark.parametrize('fault', ['bad_crc', 'short', 'logout', 'type', 'address', 'partition'])
def test_untrusted_intermediate_never_refreshes_reading(rig, fault):
    r = rig
    bad = {
        'bad_crc': r.system(opened=1)[:-2] + b'\x00\x00',
        'short': r.frame(5, 1, b'\x01'),
        'logout': r.system(opened=1, authenticated=False),
        'type': r.frame(15, 1, bytes(92)),
        'address': r.frame(5, 1, bytes(92), address=1),
        'partition': r.system(opened=1, mode=99),
    }[fault]
    r.feed(r.system(), bad)
    with pytest.raises(pima.Error):
        r.bridge._poll()
    assert len(r.values('lab/last_success')) == 1
    assert r.values('lab/zones') == [{'open zones': [], 'alarmed zones': []}]
    assert not r.values('lab/status')
    assert not r.bridge.is_available()


@pytest.mark.parametrize('fault', ['wrong_type', 'address', 'channel', 'empty', 'timeout', 'extra_status'])
def test_broken_outputs_cannot_clear_triggered_or_keep_panel_online(rig, monkeypatch, fault):
    r = rig
    r.feed(r.system(), r.outputs(1))
    r.bridge._poll()
    bad = {
        'wrong_type': r.outputs(0, 14),
        'address': r.frame(15, 3, b'\x00', address=1),
        'channel': r.frame(15, 2, b'\x00'),
        'empty': r.frame(15, 3, b''),
        'timeout': b'',
        'extra_status': r.system() + r.system(opened=1),
    }[fault]
    r.feed(r.system(opened=1), bad)
    monkeypatch.setattr(r.bridge._halt, 'wait', lambda delay: r.bridge.stop())
    r.bridge.run()
    assert r.values('lab/LWT') == ['online', 'offline']
    assert [s['outputs'] for s in r.values('lab/status')] == [[0]]
    assert not r.bridge.is_available()
    assert len(r.values('send')) <= 6


def test_late_outputs_cannot_make_an_old_system_read_fresh(rig, monkeypatch):
    r = rig
    r.feed(r.system())
    def delayed_outputs(on_status):
        r.advance(server.STATUS_TTL)
        return set()
    monkeypatch.setattr(r.bridge._alarm, 'get_outputs', delayed_outputs)
    r.bridge._poll()
    assert len(r.values('lab/last_success')) == 1
    assert not r.values('lab/status')
    assert r.values('lab/LWT') == ['offline']
    assert not r.bridge.is_available()


def test_arm_result_does_not_overwrite_newer_intermediate_status(rig, monkeypatch):
    r = rig
    r.feed(r.system(), r.outputs(1))
    r.bridge._poll()
    command = Mock(return_value=r.bridge.get_status())
    monkeypatch.setattr(r.bridge._alarm, 'arm', command)
    r.feed(r.system(opened=1, mode=2), r.outputs(1))
    result = r.bridge.arm(pima.Arm.HOME1, {1})
    command.assert_called_once_with(pima.Arm.HOME1, {1}, can_send=ANY, serial_login=server._settings.login)
    assert result['partitions'][1] == 'home1'
    assert result['open zones'] == {1}
    assert result['outputs'] == {0}


@pytest.fixture
def queued(rig, monkeypatch):
    """Start with a healthy session and a single pending command."""
    r = rig
    r.feed(r.system(mode=0), r.outputs())
    r.bridge._poll()
    r.events.clear()
    commands = queue.Queue(maxsize=8)
    stop = threading.Event()
    monkeypatch.setattr(server, '_commands', commands)
    monkeypatch.setattr(server, '_stop', stop)
    monkeypatch.setattr(server, '_command_limit', server.RateLimit(30, 60))
    done = commands.task_done

    def finish():
        done()
        stop.set()

    monkeypatch.setattr(commands, 'task_done', finish)
    server.enqueue_command({'command': 'arm', 'mode': 'full_arm'})
    return r


@pytest.mark.parametrize('wait,expected', [(1.25, True), (2.99, True), (3, False), (4, False)])
def test_queue_and_poll_share_dispatch_deadline(queued, monkeypatch, wait, expected):
    r = queued
    r.advance(2)  # Already spent part of the five seconds in the queue.
    lock = Mock()

    def acquire(timeout):
        r.advance(min(wait, timeout))
        return wait <= timeout

    lock.acquire.side_effect = acquire
    monkeypatch.setattr(r.bridge, '_alarm_lock', lock)
    r.feed(r.system(mode=0), r.system(mode=1), r.outputs())
    server.command_worker()
    lock.acquire.assert_called_once_with(timeout=3)
    assert lock.release.call_count == int(wait <= 3)
    assert r.values('send').count(b'\x19\x01') == int(expected)
    assert r.bridge.is_available()
    if expected:
        # The response may finish after the deadline. Never send the command again.
        assert r.bridge.get_status()['partitions'][1] == 'full_arm'
    else:
        assert not r.values('send')


@pytest.mark.parametrize('cancel', ['expire', 'stop', 'offline'])
def test_cancel_during_initial_read_never_sends_physical_command(queued, monkeypatch, cancel):
    r = queued
    alarm = r.bridge._alarm
    r.feed(r.system(mode=0))
    read = alarm._read_message

    def slow_read():
        msg = read()
        if cancel == 'expire':
            r.advance(server.COMMAND_TTL)
        elif cancel == 'stop':
            server._stop.set()
        else:
            r.bridge._invalidate()
        return msg

    monkeypatch.setattr(alarm, '_read_message', slow_read)
    server.command_worker()
    assert r.values('send') == [b'\x05\x00']  # Idle acknowledgement only
    assert not r.bridge._alarm_lock.locked()
    assert r.bridge.is_available() == (cancel != 'offline')


def test_missing_reply_after_dispatch_is_never_retried(queued):
    r = queued
    r.feed(r.system(mode=0))
    server.command_worker()
    assert r.values('send').count(b'\x19\x01') == 1
    assert not r.bridge.is_available()
    assert not r.bridge._alarm_lock.locked()


ACK, LOGIN, CLOSE, OPEN = b'\x05\x00', b'\x0f\x04', b'\x19\x01', b'\x01\x01'


@pytest.mark.parametrize('rig', [32, 96, 144], indirect=True)
@pytest.mark.parametrize('mode,physical', [(pima.Arm.HOME2, CLOSE), (pima.Arm.DISARM, OPEN)])
@pytest.mark.parametrize('retry', [False, True])
def test_serial_idle_before_command_uses_authenticated_reply_slot(rig, mode, physical, retry, caplog):
    r = rig
    server._settings.poll_outputs = False
    server._settings.login = '678912'
    server._settings.adaptive_serial_renewal = True
    caplog.set_level('DEBUG')
    idle = r.frame(5, 0, bytes(2))
    r.feed(r.system(mode=2), idle, *([idle] if retry else []), r.system(mode=2),
           r.system(mode=mode.value[0]))
    r.bridge._poll()
    r.advance(2.99)
    result = r.bridge.arm(mode, {1}, deadline=server.COMMAND_TTL)
    assert r.values('send') == [ACK, LOGIN] + [LOGIN] * retry + [physical, ACK]
    assert result['partitions'][1] == mode.name.lower()
    assert r.values('lab/LWT') == ['online']
    assert len(r.values('lab/last_success')) == 2
    assert 'IDLE before dispatch' in caplog.text
    assert 'target confirmed' in caplog.text
    assert 'Serial renewal timing' not in caplog.text
    assert server._settings.login not in caplog.text


@pytest.mark.parametrize('rig', [96], indirect=True)
@pytest.mark.parametrize('mode,physical', [(pima.Arm.HOME2, CLOSE), (pima.Arm.DISARM, OPEN)])
@pytest.mark.parametrize('confirmed', [False, True])
@pytest.mark.parametrize('intermediate', [False, True])
def test_serial_idle_after_command_checks_actual_state_without_replay(
        rig, mode, physical, confirmed, intermediate, caplog):
    r = rig
    server._settings.poll_outputs = False
    server._settings.login = '678912'
    caplog.set_level('DEBUG')
    idle = r.frame(5, 0, bytes(2))
    actual = mode if confirmed else pima.Arm.HOME1
    # A previous mode, a single physical dispatch, IDLE twice, then the
    # recovered state. Confirmation can arrive after the dispatch deadline.
    frames = [r.system(mode=2), r.system(mode=2)] + [r.outputs()] * intermediate
    frames += [idle, idle, r.system(mode=actual.value[0])]
    feed_periodic_serial(r, frames, 2.1)
    r.bridge._poll()
    result = r.bridge.arm(mode, {1})
    assert pima.time.monotonic() > server.COMMAND_TTL
    assert r.values('send') == [ACK, physical] + [ACK] * intermediate + [LOGIN, LOGIN, ACK]
    assert result['partitions'][1] == actual.name.lower()
    published = ['home1']
    if confirmed or mode == pima.Arm.DISARM:
        published.append(actual.name.lower())
    assert [s['partitions']['1'] for s in r.values('lab/status')] == published
    assert len(r.values('lab/last_success')) == 2
    assert r.values('lab/LWT') == ['online']
    assert 'IDLE after dispatch' in caplog.text
    assert 'not confirmed' not in caplog.text
    assert ('target confirmed' in caplog.text) == confirmed
    r.advance(server.CONFIRMATION_TIMEOUT)
    r.bridge.check_availability()
    assert ('not confirmed' in caplog.text) == (not confirmed)
    assert r.values('send').count(physical) == 1
    assert server._settings.login not in caplog.text


@pytest.mark.parametrize('cancel', ['expired', 'shutdown', 'offline'])
def test_pre_dispatch_renewal_rechecks_original_deadline_and_availability(queued, monkeypatch, cancel):
    r = queued
    server._settings.login = '0123'
    idle = r.frame(5, 0, bytes(2))
    r.feed(idle, r.system(mode=0))
    original = r.bridge._alarm._read_serial_status

    def finish_login():
        response = original()
        if cancel == 'expired':
            r.advance(4)  # The LOGIN has already used one second.
        elif cancel == 'shutdown':
            r.bridge.stop()
        else:
            r.bridge._invalidate()
        return response

    with monkeypatch.context() as during_login:
        during_login.setattr(r.bridge._alarm, '_read_serial_status', finish_login)
        server.command_worker()
    assert r.values('send') == [LOGIN, ACK]
    assert not r.values('lab/status')
    assert not r.bridge._alarm_lock.locked()
    assert r.bridge.is_available() == (cancel != 'offline')
    if cancel == 'expired':
        r.feed(r.system(mode=0), r.outputs(), r.system(mode=0), r.outputs())
        r.bridge._poll()
        r.bridge._poll()
        assert [s['partitions']['1'] for s in r.values('lab/status')] == ['disarm']


@pytest.mark.parametrize('when', ['before', 'after'])
@pytest.mark.parametrize('failure', ['silence', 'bad_crc', 'rejected', 'idle_loop'])
def test_failed_command_renewal_never_replays_or_publishes_unconfirmed_state(queued, when, failure):
    r = queued
    server._settings.login = '0123'
    idle = r.frame(5, 0, bytes(2))
    replies = {'silence': [], 'bad_crc': [idle[:-1] + bytes([idle[-1] ^ 1])],
               'rejected': [r.system(authenticated=False)], 'idle_loop': [idle] * 4}
    r.feed(*([r.system(mode=0)] if when == 'after' else []), idle, *replies[failure])
    server.command_worker()
    assert r.values('send').count(CLOSE) == int(when == 'after')
    assert r.values('send').count(LOGIN) == 1 + int(failure == 'idle_loop')
    assert not r.values('lab/status')
    assert not r.values('lab/last_success')
    assert r.values('lab/LWT') == ['offline']
    assert not r.bridge._alarm_lock.locked()


@pytest.mark.parametrize('invalid', ['unauthenticated', 'malformed', 'outputs', 'bad_crc'])
def test_serial_command_requires_valid_initial_frame(queued, invalid):
    r = queued
    server._settings.login = '0123'
    idle = r.frame(5, 0, bytes(2))
    packets = {'unauthenticated': r.system(authenticated=False), 'malformed': r.frame(5, 0, b''),
               'outputs': r.outputs(), 'bad_crc': idle[:-1] + bytes([idle[-1] ^ 1])}
    r.feed(packets[invalid])
    server.command_worker()
    assert set(r.values('send')) <= {ACK}
    assert not r.bridge.is_available()


def test_command_renewal_keeps_required_outputs_and_latest_partitions(queued, caplog):
    r = queued
    server._settings.login = '0123'
    r.feed(r.system(mode=0), r.frame(5, 0, bytes(2)), r.system(mode=0),
           r.system(mode=1), r.outputs(1))
    server.command_worker()
    assert r.values('send') == [CLOSE, LOGIN, ACK, b'\x0e\x03', b'\x0e\x03', ACK]
    assert r.values('lab/status')[-1]['outputs'] == [0]
    assert r.bridge.get_status()['partitions'][1] == 'full_arm'
    assert 'not confirmed' not in caplog.text


@pytest.mark.parametrize('failed_write', [LOGIN, OPEN])
def test_serial_short_write_never_repeats_disarm_or_login(rig, failed_write):
    r = rig
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    idle = r.frame(5, 0, bytes(2))
    r.feed(r.system(), idle, r.system(), idle, r.system())
    r.bridge._poll()
    port = r.bridge._alarm._channel
    write = port.write.side_effect

    def short_write(packet):
        length = write(packet)
        return length - 1 if packet[2:4] == failed_write else length

    port.write.side_effect = short_write
    with pytest.raises(pima.Error, match='Incomplete channel write'):
        r.bridge.arm(pima.Arm.DISARM, {1})
    assert r.values('send') == ([ACK, LOGIN] if failed_write == LOGIN else [ACK, LOGIN, OPEN])
    assert len(r.values('lab/last_success')) == 1
    assert r.values('lab/LWT') == ['online', 'offline']


def test_serial_command_confirmation_requires_all_requested_partitions(rig, caplog):
    r = rig
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    r.feed(r.system(), r.system(), r.frame(5, 0, bytes(2)), r.system(mode=3))
    r.bridge._poll()
    result = r.bridge.arm(pima.Arm.HOME2, {1, 16})
    assert result['partitions'][1] == 'home2'
    assert result['partitions'][16] == 'disarm'
    assert 'not confirmed' not in caplog.text
    assert r.values('lab/status')[-1]['partitions']['1'] == 'home2'
    r.advance(server.CONFIRMATION_TIMEOUT)
    r.bridge.check_availability()
    assert 'not confirmed' in caplog.text
    assert r.values('send') == [ACK, CLOSE, LOGIN, ACK]


def pending_arm(r, previous=0, target=pima.Arm.HOME1, *, ack=False):
    """Dispatch once and receive the old mode in a valid SYSTEM reply."""
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    r.feed(r.system(mode=previous), r.system(mode=previous), r.system(mode=previous, ack=ack))
    r.bridge._poll()
    before = r.bridge.get_status()
    r.events.clear()
    actual = r.bridge.arm(target, {1})
    assert actual['partitions'] == before['partitions']
    assert actual == r.bridge.get_status()
    assert r.values('send') == [CLOSE, ACK]
    assert not r.bridge._alarm_lock.locked()
    assert not r.values('lab/status')
    assert len(r.values('lab/last_success')) == 1
    assert r.bridge.is_available()


@pytest.mark.parametrize('previous,target,delay', [
    (2, pima.Arm.HOME2, 4.81), (0, pima.Arm.HOME1, 4.56),
    (0, pima.Arm.HOME1, 2.69), (0, pima.Arm.HOME1, 2.12),
])
def test_next_normal_read_confirms_arm_without_replay_or_mode_bounce(
        rig, caplog, previous, target, delay):
    caplog.set_level('DEBUG')
    pending_arm(rig, previous, target, ack=True)
    assert 'awaiting confirmation' in caplog.text
    assert 'target confirmed' not in caplog.text
    rig.advance(delay)
    rig.feed(rig.system(mode=target.value[0]))
    rig.bridge._poll()
    assert rig.values('send') == [CLOSE, ACK, ACK]
    assert [s['partitions']['1'] for s in rig.values('lab/status')] == [target.name.lower()]
    assert len(rig.values('lab/last_success')) == 2
    rig.advance(6)
    rig.bridge.check_availability()
    assert caplog.text.count('target confirmed') == 1
    assert 'not confirmed' not in caplog.text


@pytest.mark.parametrize('last_mode', [0, 2])
def test_late_poll_cannot_extend_or_reopen_confirmation(rig, caplog, last_mode):
    caplog.set_level('DEBUG')
    pending_arm(rig)
    rig.feed(rig.system(mode=0, ack=True), rig.system(mode=last_mode))
    rig.advance(5.9)
    rig.bridge._poll()
    assert not rig.values('lab/status')
    assert 'not confirmed' not in caplog.text
    rig.advance(0.2)
    rig.bridge._poll()
    rig.bridge.check_availability()
    assert caplog.text.count('not confirmed') == 1
    assert 'target confirmed' not in caplog.text
    assert rig.values('send') == [CLOSE, ACK, ACK, ACK]
    assert [s['partitions']['1'] for s in rig.values('lab/status')] == [
        'home1' if last_mode else 'disarm']


def test_confirmation_watchdog_expires_once_without_refreshing_reading(rig, caplog):
    pending_arm(rig)
    rig.advance(6)
    rig.bridge.check_availability()
    rig.bridge.check_availability()
    assert caplog.text.count('not confirmed') == 1
    assert len(rig.values('lab/last_success')) == 1
    assert not rig.values('lab/status')
    assert rig.values('send') == [CLOSE, ACK]
    rig.advance(server.STATUS_TTL - 6)
    rig.bridge.check_availability()
    assert rig.values('lab/LWT') == ['offline']
    assert caplog.text.count('not confirmed') == 1


def test_timeout_refreshes_unchanged_mode_on_next_real_sample_only(rig, caplog):
    pending_arm(rig)
    rig.advance(6)
    rig.bridge.check_availability()
    assert not rig.values('lab/status')
    rig.feed(rig.system(mode=0), rig.system(mode=0))
    rig.bridge._poll()
    rig.bridge._poll()
    assert [s['partitions']['1'] for s in rig.values('lab/status')] == ['disarm']
    assert caplog.text.count('not confirmed (timeout)') == 1
    assert rig.values('send') == [CLOSE, ACK, ACK, ACK]


def test_disarm_confirms_on_second_poll_without_resending(rig, caplog):
    caplog.set_level('DEBUG')
    server._settings.poll_outputs = False
    server._settings.login = '0123'
    rig.feed(rig.system(), rig.system(), rig.system(), rig.system(), rig.system(mode=0))
    rig.bridge._poll()
    rig.bridge.arm(pima.Arm.DISARM, {1})
    rig.advance(2)
    rig.bridge._poll()
    assert 'target confirmed' not in caplog.text
    rig.advance(2)
    rig.bridge._poll()
    assert caplog.text.count('target confirmed') == 1
    assert 'not confirmed' not in caplog.text
    assert rig.values('lab/status')[-1]['partitions']['1'] == 'disarm'
    assert rig.values('send') == [ACK, OPEN, ACK, ACK, ACK]


def test_pending_arm_reconnect_republishes_actual_mode_without_confirming(rig, caplog):
    caplog.set_level('DEBUG')
    pending_arm(rig)
    rig.reconnect()
    assert rig.values('lab/status')[-1]['partitions']['1'] == 'disarm'
    assert 'target confirmed' not in caplog.text
    rig.feed(rig.system(mode=2))
    rig.bridge._poll()
    assert caplog.text.count('target confirmed') == 1
    assert rig.values('lab/status')[-1]['partitions']['1'] == 'home1'
    assert rig.values('send') == [CLOSE, ACK, ACK]


def test_disarm_supersedes_pending_arm_even_if_already_disarmed(rig, caplog):
    caplog.set_level('DEBUG')
    pending_arm(rig)
    rig.feed(rig.system(mode=0), rig.system(mode=0))
    rig.bridge.arm(pima.Arm.DISARM, {1})
    rig.advance(6)
    rig.bridge.check_availability()
    assert rig.values('send') == [CLOSE, ACK, OPEN, ACK]
    assert [s['partitions']['1'] for s in rig.values('lab/status')] == ['disarm']
    assert caplog.text.count('target confirmed') == 1
    assert 'not confirmed' not in caplog.text


def test_pending_arm_never_hides_a_real_disarm_or_sensor_change(rig, caplog):
    pending_arm(rig, previous=2, target=pima.Arm.HOME2)
    rig.feed(rig.system(mode=2, opened=1, alarming=1), rig.system(mode=0))
    rig.bridge._poll()
    assert rig.values('lab/zones')[-1] == {'open zones': [1], 'alarmed zones': [1]}
    rig.bridge._poll()
    assert [s['partitions']['1'] for s in rig.values('lab/status')] == ['home1', 'disarm']
    assert len(rig.values('lab/last_success')) == 3
    assert rig.values('send') == [CLOSE, ACK, ACK, ACK]
    rig.advance(6)
    rig.bridge.check_availability()
    assert 'not confirmed' in caplog.text
    assert len(rig.values('lab/status')) == 2


def test_confirmation_requires_complete_status_and_forwards_sirens(rig, caplog):
    caplog.set_level('DEBUG')
    config = panel_config(rig)
    rig.feed(rig.system(mode=0), rig.outputs(), rig.system(mode=0), rig.system(mode=0),
             rig.outputs(1), rig.system(mode=2), rig.system(mode=0), rig.outputs(1))
    rig.bridge._poll()
    rig.bridge.arm(pima.Arm.HOME1, {1})
    assert render_panel(config, rig.values('lab/status')[-1]) == 'triggered'
    rig.bridge._poll()
    assert 'target confirmed' not in caplog.text
    rig.feed(rig.system(mode=2), rig.outputs())
    rig.bridge._poll()
    assert render_panel(config, rig.values('lab/status')[-1]) == 'armed_home'
    assert caplog.text.count('target confirmed') == 1
    assert rig.values('send').count(CLOSE) == 1


def test_pending_confirmation_does_not_survive_loss_of_session(rig, caplog):
    caplog.set_level('DEBUG')
    pending_arm(rig)
    rig.bridge._invalidate()
    assert rig.values('lab/LWT') == ['offline']
    assert not rig.values('lab/status')
    rig.feed(rig.system(mode=2))
    rig.bridge._poll()
    assert rig.values('lab/LWT') == ['offline', 'online']
    assert caplog.text.count('not confirmed') == 1
    assert 'target confirmed' not in caplog.text
    assert rig.values('send').count(CLOSE) == 1


def test_expired_queued_command_refreshes_only_on_next_complete_sample(queued):
    r = queued
    r.advance(server.COMMAND_TTL)
    server.command_worker()
    assert not r.events
    r.feed(r.system(mode=0), r.outputs(), r.system(mode=0), r.outputs())
    r.bridge._poll()
    r.bridge._poll()
    assert [s['partitions']['1'] for s in r.values('lab/status')] == ['disarm']
    assert CLOSE not in r.values('send')


def test_tcp_command_does_not_use_serial_renewal(queued):
    r = queued
    server._settings.login = '0123'
    r.bridge._alarm._socket = Mock()
    send = r.bridge._alarm._socket.sendall
    r.feed(r.system(mode=0), r.frame(5, 0, bytes(2)), r.system(mode=1), r.outputs())
    server.command_worker()
    assert [call.args[0][2:4] for call in send.call_args_list] == [CLOSE, ACK, ACK, b'\x0e\x03']
    assert r.bridge.get_status()['partitions'][1] == 'full_arm'


def test_plain_mqtt_client_with_explicit_local_exception(rig):
    client = server.create_mqtt_client(server._settings)
    assert not client.is_connected()
    assert client._ssl_context is None
