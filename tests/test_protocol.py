import logging
from unittest.mock import Mock

import crcmod
import pytest
import pima


@pytest.fixture
def alarm(monkeypatch):
    obj = pima.Alarm.__new__(pima.Alarm)
    obj._channel = Mock()
    obj._socket = None
    obj._io_timeout = 2
    obj._serial_frame_at = None
    obj._module_id = b'\x0d'
    obj._zones = 32
    obj._crc = crcmod.mkCrcFun(0x18005, rev=True, initCrc=0, xorOut=0)
    monkeypatch.setattr(pima.time, 'sleep', lambda delay: None)
    yield obj
    obj._close()


def frame(obj, body):
    data = bytes([len(body)]) + body
    return data + obj._crc(data).to_bytes(2, 'big')


def test_empty_reads_exhaust_retries(alarm):
    alarm._channel.read.return_value = b''
    with pytest.raises(pima.Error):
        alarm._read_message(max_retries=3)
    assert alarm._channel.read.call_count == 3


def test_serial_session_wait_does_not_extend_tcp_timeout(alarm):
    alarm._socket = Mock()
    alarm._channel.read.return_value = b''
    with pytest.raises(pima.Error, match='timed out'):
        alarm._read_message(session=True, max_retries=1)
    assert alarm._channel.read.call_count == 1


def test_serial_session_retry_reads_new_length_after_corruption(alarm):
    invalid = bytearray(frame(alarm, b'\x0d\x05\x00\x00'))
    invalid[-1] ^= 1
    valid = frame(alarm, b'\x0d\x05\x00\x02\x00\x00\x00\x00')
    alarm._channel.read.side_effect = [invalid[:1], invalid[1:], valid[:1], valid[1:]]
    assert alarm._read_message(session=True) == valid[:-2]


def test_silent_port_never_authorizes_login(alarm):
    alarm._channel.read.return_value = b''
    with pytest.raises(pima.Error, match='timed out'):
        alarm.login('0123')
    assert alarm._channel.read.call_count == 7
    alarm._channel.write.assert_not_called()


def test_fragmented_tcp_frame_is_assembled(alarm):
    raw = frame(alarm, b'\x0d\x05\x00\x00')
    alarm._channel.read.side_effect = [bytes([byte]) for byte in raw]
    assert alarm._read_message() == raw[:-2]


def test_frame_has_absolute_deadline(alarm, monkeypatch):
    monkeypatch.setattr(pima.time, 'monotonic', Mock(side_effect=[0, 0, 3]))
    alarm._channel.read.return_value = b'\x05'
    with pytest.raises(pima.Error, match='deadline'):
        alarm._read_message(max_retries=1)


def test_login_never_logs_digits(alarm, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(alarm, '_read_message', lambda **kwargs: b'')
    monkeypatch.setattr(alarm, 'get_status', lambda **kwargs: {'logged in': True})
    alarm._channel.write.side_effect = lambda value: len(value)
    alarm.login('1234')
    assert '1234' not in caplog.text
    assert '01 02 03 04' not in caplog.text
    assert 'Sending frame' in caplog.text


def test_crc_error_does_not_dump_received_data(alarm, caplog):
    caplog.set_level(logging.DEBUG)
    alarm._channel.read.side_effect = [b'\x04', b'\x01\x02\x03\x04\x00\x00']
    with pytest.raises(pima.Error) as exc:
        alarm._read_message(max_retries=1)
    assert '01 02 03 04' not in str(exc.value) + caplog.text


def test_short_status_is_protocol_error(alarm, monkeypatch):
    monkeypatch.setattr(alarm, '_read_message', lambda **kwargs: b'\x06\x0d\x05\x01\x02\x00\x00')
    monkeypatch.setattr(alarm, '_send_message', Mock())
    with pytest.raises(pima.Error, match='Truncated'):
        alarm.get_status(max_retries=1)


@pytest.mark.parametrize('zones', [32, 96, 144])
def test_complete_status_frame_all_models(alarm, monkeypatch, zones):
    alarm._zones = zones
    stride = alarm._ZONES_TO_ZONE_BYTES[zones]
    data = bytearray(b'\x00\x0d\x05\x01\x02\x00\x00' + bytes(4 * stride + 16 + 6 + 17 + 4 + 1))
    data[7] = 1
    data[-1] = 3
    monkeypatch.setattr(alarm, '_read_message', lambda **kwargs: bytes(data))
    monkeypatch.setattr(alarm, '_send_message', Mock())
    status = alarm.get_status(max_retries=1)
    assert status['logged in'] and status['command ack']
    assert status['open zones'] == {1}
    assert status['partitions'] == dict.fromkeys(range(1, 17), 'disarm')


def test_invalid_arm_rejected_before_io(alarm):
    with pytest.raises(pima.Error):
        alarm.arm(pima.Arm.HOME1, {17})
    alarm._channel.read.assert_not_called()


@pytest.mark.parametrize('method', ['get_outputs', 'get_zones'])
def test_missing_outputs_or_zones_is_not_false_safe_state(alarm, monkeypatch, method):
    monkeypatch.setattr(alarm, '_read_message', lambda: b'')
    monkeypatch.setattr(alarm, '_send_message', Mock())
    with pytest.raises(pima.Error):
        getattr(alarm, method)()


def test_wrong_output_message_type_is_rejected(alarm, monkeypatch):
    monkeypatch.setattr(alarm, '_read_message', lambda: b'\x07\x0d\x0e\x03\x02\x00\x00\x01')
    monkeypatch.setattr(alarm, '_send_message', Mock())
    with pytest.raises(pima.Error):
        alarm.get_outputs()


def test_short_write_is_error(alarm):
    alarm._channel.write.return_value = 1
    with pytest.raises(pima.Error):
        alarm._send_message(alarm._Message.STATUS, alarm._Channel.IDLE)


def test_socket_sendall_used(alarm):
    alarm._socket = Mock()
    alarm._send_message(alarm._Message.STATUS, alarm._Channel.IDLE)
    alarm._socket.sendall.assert_called_once()
    alarm._channel.write.assert_not_called()
