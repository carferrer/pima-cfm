"""Offline regression tests. All alarm operations use fakes; no physical I/O."""
import io
import json
import logging
import queue
import threading
from unittest.mock import Mock

import jinja2
import pytest
import paho.mqtt.client as mqtt

import pima
import pima_server as server
from pima_config import Settings


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    settings = Settings(login='1234', mqtt_user='test-user', mqtt_pass='test-only-password')
    monkeypatch.setattr(server, '_settings', settings)
    monkeypatch.setattr(server, '_mqtt_client', None)
    monkeypatch.setattr(server, '_pima_server', Mock())
    monkeypatch.setattr(server, '_mqtt_topics', {
        'sub': 'test/command', 'pub': 'test/status', 'lwt': 'test/LWT',
        'zones': 'test/zones', 'last_success': 'test/last_success',
        'discovery': 'homeassistant/{}/pima_alarm/config'})
    monkeypatch.setattr(server, '_commands', queue.Queue(maxsize=8))
    monkeypatch.setattr(server, '_stop', threading.Event())
    monkeypatch.setattr(server, '_command_limit', server.RateLimit(30, 60))
    monkeypatch.setattr(server, '_code_limit', server.RateLimit(5, 60))
    # Fail immediately if a unit test accidentally tries external I/O.
    monkeypatch.setattr(pima.socket, 'create_connection', Mock(side_effect=AssertionError('No network')))
    monkeypatch.setattr(pima.serial, 'Serial', Mock(side_effect=AssertionError('No serial I/O')))
    yield


def message(payload, **kwargs):
    msg = mqtt.MQTTMessage()
    msg.topic = b'test/command'
    msg.payload = payload
    for key, value in kwargs.items():
        setattr(msg, key, value)
    return msg


@pytest.mark.parametrize('flag', ['retain', 'dup'])
@pytest.mark.parametrize('code', ['', '654321'])
def test_replayed_disarm_is_ignored(flag, code):
    server._settings.allow_remote_disarm = True
    server._settings.command_code = code
    command = {'command': 'arm', 'mode': 'disarm'}
    if code:
        command['code'] = code
    msg = message(json.dumps(command).encode(), **{flag: True})
    server.mqtt_on_message(None, None, msg)
    assert server._commands.empty()
    server._pima_server.arm.assert_not_called()


def test_default_denies_disarm():
    with pytest.raises(server.CommandError, match='disabled'):
        server.RunJsonCommand({'command': 'arm', 'mode': 'disarm'})
    server._pima_server.arm.assert_not_called()


@pytest.mark.parametrize('code', [None, '', '000000', ['654321'], 654321, '\u2603'])
def test_remote_disarm_requires_server_side_code(code):
    server._settings.allow_remote_disarm = True
    server._settings.command_code = '654321'
    with pytest.raises(server.CommandError):
        server.RunJsonCommand({'command': 'arm', 'mode': 'disarm', 'code': code})
    server._pima_server.arm.assert_not_called()


def test_valid_disarm_and_partitions():
    server._settings.allow_remote_disarm = True
    server._settings.command_code = '654321'
    server.RunJsonCommand({'command': 'arm', 'mode': 'disarm', 'code': '654321', 'partitions': [1, 16]})
    server._pima_server.arm.assert_called_once_with(pima.Arm.DISARM, {1, 16})


def test_code_attempts_rate_limited():
    server._settings.command_code = '654321'
    for _ in range(5):
        with pytest.raises(server.CommandError):
            server.validate_command({'command': 'arm', 'mode': 'home1', 'code': '000000'})
    with pytest.raises(server.CommandError) as error:
        server.validate_command({'command': 'arm', 'mode': 'home1', 'code': '654321'})
    assert error.value.status == 429


@pytest.mark.parametrize('parts', [[], [0], [17], [True], ['1'], [1, 1], None, {}, '1', [1.0]])
def test_invalid_partitions_do_not_reach_alarm(parts):
    with pytest.raises(server.CommandError):
        server.RunJsonCommand({'command': 'arm', 'mode': 'home1', 'partitions': parts})
    server._pima_server.arm.assert_not_called()


@pytest.mark.parametrize('payload', [b'{', b'null', b'[]', b'\xff', b'{"command":[]}',
    b'{"command":"arm","mode":null}', b'{"command":"arm","mode":{}}',
    b'[' * 1100, b'x' * 4097, b'{"command":"status","extra":1}'])
def test_malformed_mqtt_does_not_escape_or_overwrite_status(payload, caplog):
    server._mqtt_client = Mock()
    server.mqtt_on_message(None, None, message(payload))
    server._mqtt_client.publish.assert_not_called()
    assert server._commands.empty()


@pytest.mark.parametrize('code', ['', '654321'])
@pytest.mark.parametrize('action', ['arm_vacation', 'arm_custom_bypass', 'trigger'])
def test_preview_is_not_a_physical_command_or_status_change(action, code, caplog):
    server._settings.command_code = code
    server._settings.allow_remote_disarm = True
    server._settings.mqtt_discovery_max_zone = 0
    server._settings.poll_outputs = False
    server._settings.trigger_from_outputs = False
    setattr(server._settings, 'show_' + action, True)
    client = server._mqtt_client = Mock()
    server.mqtt_publish_discovery()
    panel = json.loads(client.publish.call_args.kwargs['payload'])
    assert panel['supported_features'] == ['arm_home', 'arm_night', 'arm_away', action]
    assert panel['retain'] is False
    if action == 'trigger':
        assert panel['code_trigger_required'] is bool(code)
    payload = panel['payload_' + action]
    if code:
        payload = jinja2.Template(panel['command_template']).render(action=payload, code=code)
        assert code not in payload
    request = json.loads(payload)
    assert request == {'command': 'panel_request', 'action': action}
    client.reset_mock()
    server.mqtt_on_message(None, None, message(payload.encode()))
    assert 'No action taken' in caplog.text
    if code:
        assert code not in caplog.text
    with pytest.raises(server.CommandError):
        server.RunJsonCommand(request)
    with pytest.raises(server.CommandError):
        server.validate_command({'command': 'arm', 'mode': action, 'code': code}, from_mqtt=True)
    assert server._commands.empty()
    server._pima_server.arm.assert_not_called()
    client.publish.assert_not_called()
    state = jinja2.Template(panel['value_template']).render(value='triggered')
    assert state == 'triggered'


def test_default_panel_features_preserve_existing_installations():
    server._settings.mqtt_discovery_max_zone = 0
    server._mqtt_client = Mock()
    server.mqtt_publish_discovery()
    panel = json.loads(server._mqtt_client.publish.call_args.kwargs['payload'])
    assert panel['supported_features'] == ['arm_home', 'arm_night', 'arm_away']
    for name in ('payload_arm_vacation', 'payload_arm_custom_bypass', 'payload_trigger'):
        assert name not in panel


def test_valid_command_is_queued_without_blocking_mqtt():
    server.mqtt_on_message(None, None, message(b'{"command":"arm","mode":"full_arm"}'))
    _, mode, parts = server._commands.get_nowait()
    assert (mode, parts) == (pima.Arm.FULL_ARM, {1})
    server._pima_server.arm.assert_not_called()


@pytest.mark.parametrize('code', ['', '654321'])
@pytest.mark.parametrize('action,mode', [
    ('arm_home', pima.Arm.HOME1), ('arm_night', pima.Arm.HOME2),
    ('arm_away', pima.Arm.FULL_ARM), ('disarm', pima.Arm.DISARM),
])
@pytest.mark.parametrize('extra_buttons', [False, True])
def test_mqtt_discovery_commands_round_trip(action, mode, code, extra_buttons):
    options = dict(login='1234', mqtt_user='test', mqtt_pass='fake', mqtt_port=1883,
                   mqtt_tls=False, allow_insecure_mqtt=True, allow_remote_disarm=True,
                   mqtt_discovery_max_zone=0, show_arm_vacation=extra_buttons,
                   show_arm_custom_bypass=extra_buttons, show_trigger=extra_buttons)
    if code:
        options['command_code'] = code
    server._settings = Settings.from_dict(options)
    server._mqtt_client = Mock()
    server.mqtt_publish_discovery()
    panel = json.loads(server._mqtt_client.publish.call_args.kwargs['payload'])
    assert panel['code_arm_required'] is bool(code)
    assert panel['code_disarm_required'] is bool(code)
    payload = panel['payload_' + action]
    if code:
        assert panel['code'] == 'REMOTE_CODE'
        payload = jinja2.Template(panel['command_template']).render(action=payload, code=code)
    else:
        assert 'code' not in panel and 'command_template' not in panel
        assert 'code' not in json.loads(payload)
    server.mqtt_on_message(None, None, message(payload.encode()))
    assert server._commands.get_nowait()[1:] == (mode, {1})
    assert server._commands.empty()


@pytest.mark.parametrize('mode', ['full_arm', 'home1', 'home2', 'disarm'])
@pytest.mark.parametrize('fields', [{}, {'code': '000000'}])
def test_mqtt_configured_code_is_mandatory(mode, fields):
    server._settings.allow_remote_disarm = True
    server._settings.command_code = '654321'
    body = json.dumps({'command': 'arm', 'mode': mode, **fields}).encode()
    server.mqtt_on_message(None, None, message(body))
    assert server._commands.empty()


def test_mqtt_disarm_disabled_by_default():
    server.mqtt_on_message(None, None, message(b'{"command":"arm","mode":"disarm"}'))
    assert server._commands.empty()


def test_full_queue_is_rejected():
    for _ in range(8):
        server.enqueue_command({'command': 'arm', 'mode': 'home1'})
    with pytest.raises(server.CommandError) as error:
        server.enqueue_command({'command': 'arm', 'mode': 'home1'})
    assert error.value.status == 429


def test_expired_command_not_executed(monkeypatch):
    server._commands.put((0, pima.Arm.DISARM, {1}))
    monkeypatch.setattr(server.time, 'monotonic', lambda: 10)
    monkeypatch.setattr(server._commands, 'task_done', lambda: server._stop.set())
    server.command_worker()
    server._pima_server.arm.assert_not_called()


def test_failed_physical_command_not_retried(monkeypatch):
    server._commands.put((server.time.monotonic(), pima.Arm.HOME1, {1}))
    server._pima_server.arm.side_effect = pima.Error('simulated failure')
    monkeypatch.setattr(server._commands, 'task_done', lambda: server._stop.set())
    server.command_worker()
    server._pima_server.arm.assert_called_once()


def http_request(method, path, body=b'', auth=True, headers=None):
    server._settings.key = 'synthetic-http-test-key-0000000000'
    fields = {'Content-Length': str(len(body)), 'Content-Type': 'application/json'}
    if auth:
        fields['Authorization'] = 'Bearer ' + server._settings.key
    fields.update(headers or {})
    raw = (f'{method} {path} HTTP/1.1\r\nHost: localhost\r\n' +
           ''.join(f'{key}: {value}\r\n' for key, value in fields.items()) + '\r\n').encode() + body
    class FakeSocket:
        output = io.BytesIO()
        def makefile(self, mode, buffering=None):
            return io.BytesIO(raw)
        def sendall(self, value):
            self.output.write(value)
    connection = FakeSocket()
    server.HTTPRequestHandler(connection, ('127.0.0.1', 12345), Mock())
    return connection.output.getvalue()


def test_only_mqtt_can_disarm_without_configured_code():
    server._settings = Settings.from_dict(dict(
        login='1234', mqtt_user='test', mqtt_pass='fake', allow_remote_disarm=True,
        http_enabled=True, key='x' * 32))
    body = b'{"command":"arm","mode":"disarm"}'
    server.mqtt_on_message(None, None, message(body))
    assert server._commands.get_nowait()[1:] == (pima.Arm.DISARM, {1})
    assert b'403' in http_request('POST', '/pima', body).splitlines()[0]
    with pytest.raises(server.CommandError) as error:
        server.RunJsonCommand(json.loads(body))
    assert error.value.status == 403
    server._pima_server.arm.assert_not_called()
    assert server._commands.empty()


@pytest.mark.parametrize('configured,fields,auth,enabled,status', [
    ('', {'code': ''}, True, True, 403),
    ('', {'code': '654321'}, True, True, 403),
    ('', {'from_mqtt': True}, True, True, 400),
    ('654321', {}, True, True, 403),
    ('654321', {'code': '000000'}, True, True, 403),
    ('654321', {'code': '654321'}, False, True, 401),
    ('654321', {'code': '654321'}, True, False, 403),
    ('654321', {'code': '654321'}, True, True, 202),
])
def test_http_disarm_requires_token_permission_and_code(configured, fields, auth, enabled, status):
    server._settings.allow_remote_disarm = enabled
    server._settings.command_code = configured
    body = json.dumps({'command': 'arm', 'mode': 'disarm', **fields}).encode()
    response = http_request('POST', '/pima', body, auth=auth)
    assert str(status).encode() in response.splitlines()[0]
    if status == 202:
        assert server._commands.get_nowait()[1:] == (pima.Arm.DISARM, {1})
    assert server._commands.empty()
    server._pima_server.arm.assert_not_called()


def test_legacy_get_neither_mutates_nor_logs_secret(caplog):
    caplog.set_level(logging.DEBUG)
    response = http_request('GET', '/pima?key=synthetic-secret&command=arm&mode=disarm')
    assert b'404' in response.splitlines()[0]
    assert 'synthetic-secret' not in caplog.text
    server._pima_server.arm.assert_not_called()


def test_http_requires_header_authentication():
    assert b'401' in http_request('GET', '/pima/status', auth=False).splitlines()[0]


def test_http_get_is_read_only():
    assert b'405' in http_request('GET', '/pima').splitlines()[0]
    assert server._commands.empty()


def test_http_post_accepted_not_claimed_executed():
    response = http_request('POST', '/pima', b'{"command":"arm","mode":"home1"}')
    assert b'202' in response.splitlines()[0]
    assert b'no-store' in response
    assert not server._commands.empty()
    server._pima_server.arm.assert_not_called()


@pytest.mark.parametrize('headers,status', [({'Content-Length': '4097'}, 413),
    ({'Content-Length': '-1'}, 400), ({'Content-Length': 'bad'}, 400),
    ({'Transfer-Encoding': 'chunked'}, 411), ({'Content-Type': 'text/plain'}, 415)])
def test_http_invalid_framing(headers, status):
    assert str(status).encode() in http_request('POST', '/pima', b'{}', headers=headers).splitlines()[0]
    assert server._commands.empty()


def test_status_failure_does_not_exit_process():
    server._pima_server.get_status.side_effect = pima.Error('fake disconnect')
    assert b'503' in http_request('GET', '/pima/status').splitlines()[0]


def test_discovery_does_not_disclose_pin_and_encodes_it_safely():
    server._mqtt_client = Mock()
    server._settings.command_code = '654321'
    server._settings.mqtt_discovery_max_zone = 0
    server.mqtt_publish_discovery()
    content = server._mqtt_client.publish.call_args.kwargs['payload']
    assert b'654321' not in content
    config = json.loads(content)
    assert config['code'] == 'REMOTE_CODE'
    assert 'trigger' not in config['supported_features']
    value = jinja2.Template(config['command_template']).render(action='disarm', code='a"b')
    assert json.loads(value)['code'] == 'a"b'


def test_discovery_never_maps_unknown_state_to_disarmed():
    server._mqtt_client = Mock()
    server._settings.mqtt_discovery_max_zone = 0
    server.mqtt_publish_discovery()
    config = json.loads(server._mqtt_client.publish.call_args.kwargs['payload'])
    template = jinja2.Template(config['value_template'])
    assert template.render(value_json={'outputs': [], 'partitions': {'1': 'unexpected'}}) == 'unknown'


def test_stale_status_is_unavailable(monkeypatch):
    bridge = server.AlarmServer()
    bridge._set_status({'logged in': True, 'partitions': {1: 'disarm'}}, set())
    assert bridge.is_available()
    assert bridge.get_status()['outputs'] == set()
    monkeypatch.setattr(server.time, 'monotonic', lambda: bridge._last_success + 16)
    assert not bridge.is_available()
    with pytest.raises(pima.Error):
        bridge.get_status()


def test_lost_connection_invalidates_status():
    bridge = server.AlarmServer()
    bridge._set_status({'logged in': True, 'partitions': {1: 'disarm'}}, set())
    server._mqtt_client = Mock()
    bridge._invalidate()
    assert not bridge.is_available()
    assert server._mqtt_client.publish.call_args.kwargs['payload'] == 'offline'


def test_login_retries_are_bounded():
    bridge = server.AlarmServer()
    bridge._alarm = Mock()
    bridge._alarm.get_status.return_value = {'logged in': False}
    bridge._alarm.login.return_value = {'logged in': False}
    with pytest.raises(pima.Error, match='login failed'):
        bridge._poll()
    assert bridge._alarm.login.call_count == 3


def test_poll_failure_closes_channel_and_backoffs(monkeypatch):
    bridge = server.AlarmServer()
    alarm = Mock()
    alarm.get_status.side_effect = pima.Error('fake')
    bridge._alarm = alarm
    waits = []
    def wait(delay):
        waits.append(delay)
        bridge.stop()
    monkeypatch.setattr(bridge._halt, 'wait', wait)
    bridge.run()
    alarm._close.assert_called_once()
    assert waits == [2]
    assert not bridge.is_available()


def test_mqtt_v2_client_uses_tls_and_does_not_connect():
    client = server.create_mqtt_client(server._settings)
    assert client.callback_api_version is mqtt.CallbackAPIVersion.VERSION2
    assert client._ssl_context.check_hostname
    assert client._ssl_context.verify_mode == server.ssl.CERT_REQUIRED
    assert not client.is_connected()


def test_disconnect_callback_does_not_block_reconnecting():
    client = Mock()
    server.mqtt_on_disconnect(client, None, None, None, None)
    client.connect.assert_not_called()
    client.reconnect.assert_not_called()


@pytest.mark.parametrize('changes', [
    {'allow_remote_disarm': True, 'command_code': '1234'},
    {'login': '123456', 'command_code': '123456'}, {'mqtt_tls': False},
    {'mqtt_pass': ''}, {'mqtt_topic': '#'}, {'mqtt_discovery_prefix': 'homeassistant/+'},
    {'mqtt_tls': 'false'}, {'zones': True}, {'login': '\u0661\u0662\u0663\u0664'},
    {'http_enabled': True, 'key': 'short'},
    {'http_enabled': True, 'key': 'x' * 32, 'http_host': '0.0.0.0'},
])
def test_unsafe_configuration_rejected_without_values(changes):
    with pytest.raises(ValueError) as exc:
        Settings.from_dict({'login': '1234', 'mqtt_user': 'test', 'mqtt_pass': 'fake', **changes})
    assert '1234' not in str(exc.value)
    assert 'fake' not in str(exc.value)


def test_plain_mqtt_needs_explicit_exception():
    settings = Settings.from_dict({'login': '1234', 'mqtt_user': 'test', 'mqtt_pass': 'fake',
        'mqtt_tls': False, 'allow_insecure_mqtt': True, 'mqtt_port': 1883})
    assert not settings.mqtt_tls
