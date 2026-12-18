"""Exercise actual framing, polling and MQTT discovery with synthetic data only."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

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

    def system(opened=0, alarming=0, authenticated=True, mode=1):
        stride = alarm._ZONES_TO_ZONE_BYTES[count]
        data = bytearray(4 * stride + 44)
        data[0], data[stride], data[4 * stride], data[-1] = opened, alarming, mode, int(authenticated)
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
    command.assert_called_once_with(pima.Arm.HOME1, {1})
    assert result['partitions'][1] == 'home1'
    assert result['open zones'] == {1}
    assert result['outputs'] == {0}


def test_plain_mqtt_client_with_explicit_local_exception(rig):
    client = server.create_mqtt_client(server._settings)
    assert not client.is_connected()
    assert client._ssl_context is None
