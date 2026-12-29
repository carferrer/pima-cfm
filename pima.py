#!/usr/bin/env python3
"""
This module implements an interface for negotiation with PIMA Hunter Pro alarms.
It was built based on PIMA's General Specification for Home Automation &
Building Management protocol Ver. 1.15.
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

__author__ = 'droreiger@gmail.com (Dror Eiger)'

import crcmod
import enum
import logging
import re
import serial
import socket
import time
import typing


class Error(Exception):
  """Error class for PIMA alarm handling."""
  pass


def _serial_errno(exc: OSError) -> typing.Optional[int]:
  """Only numeric OS error codes are safe to log across serial drivers."""
  return exc.errno if type(exc.errno) is int else None


class PollSilence(Error):
  """An established serial poll received no bytes before its deadline."""


class CommandCancelled(Error):
  """A pending command was cancelled before transmission."""


class GarbageInputError(Error):
  """Error class when PIMA alarm reports garbage."""
  pass


class Arm(enum.Enum):
  """Arming mode for the PIMA alarm."""
  FULL_ARM = b'\x01'
  HOME1 = b'\x02'
  HOME2 = b'\x03'
  DISARM = b'\x00'


Status = typing.NewType('Status', typing.Dict[str, typing.Any])
Partitions = typing.NewType('Partitions', typing.Set[int])
Zones = typing.NewType('Partitions', typing.Set[int])
Outputs = typing.NewType('Outputs', typing.Set[int])


class Alarm(object):
  """Class wrapping the protocol for PIMA alarm."""
  _ZONES_TO_MODULE_ID = {32: b'\x0d', 96: b'\x0d', 144: b'\x13'}
  _ZONES_TO_ZONE_BYTES = {32: 12, 96: 12, 144: 18}
  _SESSION_WAIT_SECONDS = 7

  class _Message(enum.Enum):
    WRITE = b'\x0f'
    READ = b'\x0e'
    OPEN = b'\x01'
    CLOSE = b'\x19'
    STATUS = b'\x05'

  class _Channel(enum.Enum):
    IDLE = b'\x00'
    SYSTEM = b'\x01'
    ZONES = b'\x02'
    OUTPUTS = b'\x03'
    LOGIN = b'\x04'
    PARAMETER = b'\x05'

  _DISCRETE_FAILURES = {
      1: 'System Low Power',
      2: 'Unknown (2)',
      3: 'System Error',
      4: 'Zone Failure',
      5: 'Unknown (5)',
      6: 'Auxiliary Voltage Failure (Fuse short)',
      7: 'W/L Zone Low Battery',
      8: 'Wireless Receiver Failure',
      9: 'Low Battery',
      10: 'Telephone Line Failure',
      11: 'MAINS Failure (220V)',
      12: 'Tamper 1 Open',
      13: 'Tamper 2 Open',
      14: 'Clock Not Set',
      15: 'RAM Error',
      16: 'Station Commuincation Failure',
      17: 'Siren 1 Failure',
      18: 'Siren 2 Failure',
      19: 'SMS Communication',
      20: 'SMS Card',
      21: 'GSM200 Error',
      22: 'Network Comm. Fault',
      23: 'Radio Fault',
      24: 'Keyfob Rec. Fault',
      25: 'Wireless Receiver Tamper Open',
      26: 'Wireless Jamming',
      27: 'GSM-200 Failure',
      28: 'GSM Communication Failure',
      29: 'GSM-SIM Failure',
      30: 'GSM Link Failure',
      31: 'GSM Comm. Fault 2nd station',
      32: 'W/L Zone Supervision',
      33: 'Unknown (33)',
      34: 'Network fault Station 2',
      35: 'Net4Pro Fault',
      36: 'VVR 1 Fault',
      37: 'VVR 2 Fault',
      38: 'VVR 3 Fault',
      39: 'VVR 4 Fault',
      40: 'VVR 1 Power Fault',
      41: 'VVR 2 Power Fault',
      42: 'VVR 3 Power Fault',
      43: 'VVR 4 Power Fault',
      44: 'Unknown (44)',
      45: 'Unknown (45)',
      46: 'Unknown (46)',
      47: 'Unknown (47)',
      48: 'Unknown (48)',
  }

  def __init__(self,
               zones: int,
               serialport: str = None,
               ipaddr: str = None,
               ipport: int = None) -> None:
    self._channel = None
    self._socket = None
    self._io_timeout = 2.0
    self.last_login_at = None
    self._serial_frame_at = None
    self._last_system_at = None
    self._renewed_at = None
    if zones not in self._ZONES_TO_MODULE_ID:
      raise Error('Unsupported zone count.')
    if serialport is not None:
      try:
        self._channel = serial.Serial(port=serialport,
                                      baudrate=2400,
                                      bytesize=serial.EIGHTBITS,
                                      parity=serial.PARITY_NONE,
                                      timeout=1, write_timeout=self._io_timeout)
      except (OSError, serial.SerialException) as e:
        self._channel = None
        logging.warning('Serial open failed (errno=%s).', _serial_errno(e))
        raise Error('Failed to connect to serial port.') from None
    else:
      try:
        sock = socket.create_connection((ipaddr, ipport), timeout=self._io_timeout)
        self._socket = sock
        self._channel = socket.SocketIO(sock, 'rwb')
      except (socket.error, socket.gaierror) as e:
        self._channel = None
        raise Error('Error creating socket.') from e
    self._crc = crcmod.mkCrcFun(0x18005, rev=True, initCrc=0x0000, xorOut=0x0000)
    self._zones = zones  # type: int
    self._module_id = self._ZONES_TO_MODULE_ID[self._zones]  # type: bytes

  def __del__(self) -> None:
    self._close()

  def __enter__(self):
    return self

  def __exit__(self, unused_type, unused_value, unused_traceback) -> None:
    self._close()

  @property
  def serial_renewal_interval_ms(self) -> typing.Optional[int]:
    """Time between the SYSTEM confirming renewal and the latest valid SYSTEM."""
    if self._renewed_at is None or self._last_system_at is None:
      return None
    return round((self._last_system_at - self._renewed_at) * 1000)

  def login(self, code: str, *, idle_received=False, defer_ack=False) -> Status:
    """Only a pending serial command may take the authenticated SYSTEM reply slot."""
    if not isinstance(code, str) or not re.fullmatch(r'[0-9]{4,6}', code):
      raise Error('Invalid installer code format.')
    self._renewed_at = None
    data = bytes([int(digit) for digit in code]).ljust(6, b'\xff')
    if not idle_received:
      self._read_message(session=True)
    started = time.monotonic()
    self._send_message(self._Message.WRITE, self._Channel.LOGIN, data=data)
    renewing = idle_received and self._socket is None
    status = self._renewal_reply(data, defer_ack=defer_ack) if renewing else self.get_status(after_login=True)
    if status.get('logged in'):
      self.last_login_at = time.monotonic()
      if renewing:
        self._renewed_at = self._last_system_at
        logging.debug('Serial renewal completed in %.3f s.', self.last_login_at - started)
    return status

  def _renewal_reply(self, data: bytes, *, defer_ack=False) -> Status:
    """Wait for SYSTEM after an active serial LOGIN, never resend on timeout."""
    for slot in range(4):
      response = self._read_serial_status()
      if not self._is_idle(response):
        status = self._decode_system(response)
        if not defer_ack or not status['logged in']:
          self._send_message(self._Message.STATUS, self._Channel.IDLE)
        if not status['logged in']:
          raise Error('Serial renewal was not authenticated.')
        return status
      if slot == 0:
        # A fresh CRC-checked IDLE offers a new reply slot. LOGIN replaces
        # the ACK. Subsequent IDLEs get only ACKs, never a third LOGIN.
        logging.debug('Serial renewal: new IDLE, retrying LOGIN once.')
        self._send_message(self._Message.WRITE, self._Channel.LOGIN, data=data)
      else:
        self._send_message(self._Message.STATUS, self._Channel.IDLE)
    raise Error('Serial renewal still idle after retry.')

  def _is_idle(self, response: bytes) -> bool:
    return (len(response) == 9
            and response[2:3] == self._Message.STATUS.value
            and response[3:4] == self._Channel.IDLE.value)

  def _read_serial_status(self, *, probe=False, active_poll=False) -> bytes:
    """Find a complete frame without losing the next header after a bad length."""
    start = time.monotonic()
    deadline = start + self._SESSION_WAIT_SECONDS
    # A damaged frame can arrive near the end of the normal wait. Allow one
    # more panel interval, bounded independently of the 15 s freshness check.
    limit = start + (self._io_timeout if probe else 12)
    deadline = min(deadline, limit)
    window = bytearray()
    stamps = []
    received = bad_crc = 0
    system_length = 4 * self._ZONES_TO_ZONE_BYTES[self._zones] + 50
    header = bytes([system_length]) + self._module_id + b'\x05\x01\x02\x00\x00'
    for _ in range(1024):
      if time.monotonic() >= deadline:
        break
      try:
        chunk = self._channel.read(1)
      except (OSError, serial.SerialException) as exc:
        logging.warning('Serial read failed (errno=%s, bytes=%d).', _serial_errno(exc), received)
        raise Error('Channel read failed.') from None
      now = time.monotonic()
      received += len(chunk)
      if now > deadline:
        break
      if not chunk:
        if probe:
          break
        continue
      window.extend(chunk)
      stamps.append(now)
      deadline = min(limit, now + self._SESSION_WAIT_SECONDS)
      # A length byte describes at most 255 body bytes plus length and CRC.
      # Keep overlapping candidates so a bogus length cannot eat a good frame.
      while len(window) > 258 or now - stamps[0] > self._io_timeout:
        del window[0]
        del stamps[0]
      # A valid SYSTEM payload can itself contain a short CRC-valid IDLE
      # sequence. Give the panel's full-size SYSTEM header priority.
      candidate = window.find(header)
      if candidate >= 0 and len(window) - candidate < system_length + 3:
        continue
      for offset in range(len(window) - 6, -1, -1):
        if window[offset] != len(window) - offset - 3 or window[offset + 1] != self._module_id[0]:
          continue
        data = bytes(window[offset:-2])
        if self._crc(data) != int.from_bytes(window[-2:], 'big'):
          bad_crc += 1
          continue
        discarded = received - len(data) - 2
        if discarded:
          logging.debug('Serial stream resynchronized after %d bytes (CRC candidates failed=%d).',
                        discarded, bad_crc)
        # Preserve the last byte's arrival time across decoding and the ACK.
        self._serial_frame_at = now
        logging.debug('Received frame (%d bytes).', len(data) + 2)
        return data
    reason = 'silence' if not received else ('bad CRC candidate' if bad_crc else 'incomplete or invalid frame')
    logging.debug('Serial %s: %s (bytes=%d, CRC candidates failed=%d, elapsed=%.3f s).',
                  'probe' if probe else 'status', reason, received, bad_crc, time.monotonic() - start)
    if probe:
      return b''
    if active_poll and not received:
      raise PollSilence('Serial status wait timed out without data.')
    raise Error('Serial status wait timed out or exceeded byte limit.')

  def get_status(self, max_retries=3, *, after_login=False, poll_login=None,
                 claim_probe: typing.Optional[typing.Callable[[], bool]] = None,
                 before_renewal: typing.Optional[typing.Callable[[], None]] = None) -> Status:
    """Returns the current alarm status.

    Args:
        max_retries: Maximum number of retry attempts for the entire status retrieval
        after_login: Allow the serial panel time to answer the login request.
        poll_login: Serial poll only. Renew an established session on a valid
            IDLE. An empty string keeps the original startup handshake.
        claim_probe: For a valid, authenticated serial SYSTEM only. If claimed,
            READ replaces IDLE and the poller must collect the reply separately.
        before_renewal: Optional timing hook for the first LOGIN on a valid
            serial poll IDLE. Retries keep their original response slot.

    Returns:
        Status dictionary containing the alarm state
    """
    serial_poll = self._socket is None and (poll_login is not None or after_login)
    if poll_login == '':
      # Recovery after serial silence can reuse the same open port.
      self._renewed_at = None
    for attempt in range(max_retries):
      if serial_poll:
        response = self._read_serial_status(active_poll=bool(poll_login) and attempt == 0)
        if poll_login and self._is_idle(response):
          if before_renewal is not None:
            before_renewal()
          return self.login(poll_login, idle_received=True)
        if (poll_login and claim_probe is not None
            and response[2:4] == self._Message.STATUS.value + self._Channel.SYSTEM.value):
          try:
            sample = self._decode_system(response)
          except Error:
            # Retain the normal ACK and error handling for malformed SYSTEM.
            pass
          else:
            if sample['logged in'] and claim_probe():
              # One response per frame. Keep the write outside the retry loop's
              # exception handler so a failed write cannot replay the request.
              logging.debug('Serial session probe: requesting OUTPUTS once instead of IDLE.')
              self._send_message(self._Message.READ, self._Channel.OUTPUTS,
                                 address=b'\x00\x00', wait=False)
            else:
              self._send_message(self._Message.STATUS, self._Channel.IDLE)
            return sample
      try:
        if not serial_poll:
          response = self._read_message(session=after_login)
        self._send_message(self._Message.STATUS, self._Channel.IDLE)
        data = Status({'logged in': False})

        if response and response[3:4] != self._Channel.SYSTEM.value:
          response = (self._read_serial_status() if serial_poll else
                      self._read_message(session=response[3:4] == self._Channel.IDLE.value))
          self._send_message(self._Message.STATUS, self._Channel.IDLE)

        if not response:
          return data

        if response[2:3] != self._Message.STATUS.value:
          if attempt < max_retries - 1:
            logging.debug('Invalid message type, retrying...')
            time.sleep(1)
            continue
          raise Error('Invalid message type.')

        if response[3:4] == self._Channel.IDLE.value:
          return data

        if response[3:4] != self._Channel.SYSTEM.value:
          if attempt < max_retries - 1:
            logging.debug('Invalid status channel, retrying...')
            time.sleep(1)
            continue
          raise Error('Invalid status channel.')

        return self._decode_system(response)

      except (GarbageInputError, Error) as e:
        if attempt < max_retries - 1:
          logging.debug('Status retrieval attempt %d failed: %s. Retrying...', attempt + 1, str(e))
          time.sleep(1)
          continue
        raise

    raise Error('Failed to get status after {} attempts'.format(max_retries))

  def _decode_system(self, response: bytes) -> Status:
    """Decode a CRC-checked SYSTEM frame, including one interleaved with OUTPUTS."""
    if response[2:4] != self._Message.STATUS.value + self._Channel.SYSTEM.value:
      raise Error('Invalid system status.')
    data = Status({})
    if response[4:7] != b'\x02\x00\x00':
      raise Error('Invalid status address.')

    # Four zone blocks, 16 partitions, 6 discrete faults, 17 grouped
    # fault bytes, 4 account bytes and one flags byte.
    stride = self._ZONES_TO_ZONE_BYTES[self._zones]
    if len(response) < 7 + 4 * stride + 16 + 6 + 17 + 4 + 1:
      raise Error('Truncated status frame.')
    zone_bytes = range(7, 7 + 5 * stride, stride)
    zone_data = [response[i:i + self._zones // 8] for i in zone_bytes[:-1]]
    data['open zones'] = self._parse_bytes(zone_data[0])
    data['alarmed zones'] = self._parse_bytes(zone_data[1])
    data['bypassed zones'] = self._parse_bytes(zone_data[2])
    data['failed zones'] = self._parse_bytes(zone_data[3])

    index = zone_bytes[-1]
    data['partitions'] = {}
    for partition, value in enumerate(response[index:index + 16], 1):
      try:
        data['partitions'][partition] = Arm(bytes([value])).name.lower()
      except ValueError:
        raise Error('Invalid partition state.') from None

    index += 16
    failures = self._parse_bytes(response[index:index + 6])
    failures = {self._DISCRETE_FAILURES[failure] for failure in failures}

    index += 6
    for fail_type, count in (('Keypad %d Failure', 1), ('Keypad %d Tamper', 1),
                             ('Zone Expander %d Failure', 2), ('Zone Expander %d Tamper', 2),
                             ('Zone Expander %d Low Voltage',
                              2), ('Zone Expander %d AC Failure',
                                   2), ('Zone Expander %d Low Battery',
                                        2), ('Out Expander %d Failure', 1),
                             ('Out Expander %d Tamper', 1), ('Out Expander %d Low Voltage', 1),
                             ('Out Expander %d AC Failure', 1), ('Out Expander %d Low Battery',
                                                                 1)):
      clustered_failures = self._parse_bytes(response[index:index + count])
      for failure in clustered_failures:
        failures.add(fail_type % failure)
      index += count

    if failures:
      data['failures'] = failures

    # Skip ID Account
    index += 4
    flags = response[index]
    data['logged in'] = bool(flags & 1 << 0)
    data['command ack'] = bool(flags & 1 << 1)
    if self._socket is None:
      self._last_system_at = self._serial_frame_at if data['logged in'] else None
    return data

  def arm(self, mode: Arm, partitions: Partitions, *,
          can_send: typing.Optional[typing.Callable[[], bool]] = None,
          serial_login: str = '') -> Status:
    """Arms (or disarms) the provided alarm partitions."""
    if not isinstance(mode, Arm) or not partitions or any(
        type(p) is not int or not 1 <= p <= 16 for p in partitions):
      raise Error('Invalid mode or partitions.')

    def check_dispatch():
      if can_send is not None and not can_send():
        self._send_message(self._Message.STATUS, self._Channel.IDLE)
        raise CommandCancelled('Command cancelled before transmission.')

    response = self._read_message()
    if self._socket is None:
      if self._is_idle(response):
        check_dispatch()
        logging.info('Serial command: IDLE before dispatch, renewing session.')
        # Use the confirming SYSTEM for the command or its cancellation ACK.
        # Waiting for another frame could consume the remaining deadline.
        self.login(serial_login, idle_received=True, defer_ack=True)
      elif not self._decode_system(response)['logged in']:
        self._send_message(self._Message.STATUS, self._Channel.IDLE)
        raise Error('Unauthenticated status before command.')
    # Neither a blocking read nor a successful LOGIN extends the deadline.
    check_dispatch()
    address = sum(1 << (p - 1) for p in partitions).to_bytes(2, byteorder='little')
    self._send_message(self._Message.OPEN if mode == Arm.DISARM else self._Message.CLOSE,
                       self._Channel.SYSTEM,
                       address=address,
                       data=mode.value)
    if self._socket is None and serial_login:
      return self._serial_command_reply(serial_login)
    return self.get_status()

  def _serial_command_reply(self, login: str) -> Status:
    """Read back the actual state. Never repeat an OPEN/CLOSE already sent."""
    # As in get_status, allow one intermediate reply before SYSTEM. Handle
    # IDLE in either slot, outside any retry loop for the physical command.
    for _ in range(2):
      response = self._read_serial_status()
      if self._is_idle(response):
        logging.info('Serial command: IDLE after dispatch, renewing session without replay.')
        return self.login(login, idle_received=True)
      self._send_message(self._Message.STATUS, self._Channel.IDLE)
      if response[3:4] == self._Channel.SYSTEM.value:
        return self._decode_system(response)
    raise Error('Missing serial command status.')

  def get_zones(self) -> Zones:
    """Gets the current status of the zones."""
    self._send_message(self._Message.READ, self._Channel.ZONES, address=b'\xff\xff', data=b'\x04')
    response = self._read_message()
    if response and response[3:4] == self._Channel.SYSTEM.value:
      self._send_message(self._Message.READ, self._Channel.ZONES, address=b'\xff\xff', data=b'\x04')
      response = self._read_message()
      self._send_message(self._Message.STATUS, self._Channel.IDLE)
    if not response:
      raise Error('Missing zone response.')
    if len(response) < 8 or response[3:4] != self._Channel.ZONES.value:
      raise Error('Invalid zone response.')
    if response[4:7] != b'\x02\xff\xff':
      raise Error('Invalid zone address.')
    return Zones(self._parse_bytes(response[7:]))

  def get_outputs(self, on_status: typing.Optional[typing.Callable[[Status], None]] = None) -> Outputs:
    """Read sirens with one bounded retry, forwarding any newer system sample."""
    for attempt in range(2):
      self._send_message(self._Message.READ, self._Channel.OUTPUTS, address=b'\x00\x00')
      response = self._read_message()
      if attempt:
        self._send_message(self._Message.STATUS, self._Channel.IDLE)
      if not response:
        raise Error('Missing output response.')
      if response[3:4] != self._Channel.SYSTEM.value:
        break
      status = self._decode_system(response)
      if not status['logged in']:
        raise Error('Session expired during output read.')
      if on_status is not None:
        on_status(status)
    else:
      raise Error('Missing output response.')

    return self._decode_outputs(response)

  def _decode_outputs(self, response: bytes) -> Outputs:
    # Hunter-Pro also replies to READ with WRITE (0x0f) on the output channel.
    if (len(response) < 8 or response[3:4] != self._Channel.OUTPUTS.value
        or response[2:3] not in (self._Message.STATUS.value, self._Message.WRITE.value)):
      raise Error('Invalid output response.')
    if response[4:7] != b'\x02\x00\x00':
      raise Error('Invalid output address.')
    return Outputs(self._parse_bytes(response[7:], one_based=False))

  def read_probe_reply(self, login: str) -> typing.Optional[Status]:
    """Finish the probe after publishing the original SYSTEM at its real time."""
    time.sleep(1)
    # Keep the serial resynchronizer. A bad length must not consume the next
    # SYSTEM. A missing reply is optional, a disconnected adapter is not.
    response = self._read_serial_status(probe=True)
    if not response:
      logging.warning('Serial session probe: no valid reply. Resuming normal polling.')
      return None
    if self._is_idle(response):
      logging.debug('Serial session probe: IDLE, renewing session.')
      return self.login(login, idle_received=True)
    if response[3:4] == self._Channel.SYSTEM.value:
      self._send_message(self._Message.STATUS, self._Channel.IDLE)
      logging.debug('Serial session probe: interleaved SYSTEM, no repeat.')
      return self._decode_system(response)
    try:
      self._decode_outputs(response)
    except Error:
      logging.warning('Serial session probe: unexpected reply.')
    else:
      self._send_message(self._Message.STATUS, self._Channel.IDLE)
      logging.debug('Serial session probe: OUTPUTS received, values discarded.')
    return None

  def get_parameters(self) -> Status:
    raise NotImplementedError("No support yet for parameters.")

  def _read_exact(self, size: int, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < size:
      if time.monotonic() >= deadline:
        raise Error('Frame read deadline exceeded.')
      chunk = self._channel.read(size - len(data))
      if not chunk:
        raise Error('Channel closed or read timed out.')
      data.extend(chunk)
    return bytes(data)

  def _read_message(self, max_retries=3, retry_delay=0.5, *, session=False) -> bytes:
    """Read a message from the channel with retries.

    Args:
        max_retries: Maximum number of retry attempts
        retry_delay: Delay in seconds between retries
        session: Allow a longer gap before a serial handshake frame starts.

    Returns:
        The read message as bytes

    Raises:
        Error: If reading fails after all retries
        GarbageInputError: If only garbage data is received
    """
    # Idle frames can be over five seconds apart. Wait in one-second serial
    # reads only for the first byte. Keep the existing frame and TCP deadlines.
    first = b''
    if session and self._socket is None:
      try:
        for _ in range(self._SESSION_WAIT_SECONDS):
          first = self._channel.read(1)
          if first:
            break
        else:
          raise Error('Serial session wait timed out.')
      except (OSError, serial.SerialException):
        raise Error('Channel read failed.') from None

    last_error = None
    for attempt in range(max_retries):
      try:
        deadline = time.monotonic() + self._io_timeout
        length = (first or self._read_exact(1, deadline))[0]
        first = b''
        if length < 4:
          raise Error('Invalid frame length.')
        data = bytes([length]) + self._read_exact(length + 2, deadline)

        # Check for garbage data
        if data == bytes([length]) * len(data):
          if attempt < max_retries - 1:
            time.sleep(retry_delay)
            continue
          raise GarbageInputError('Garbage ({})!'.format(length))

        # Check data length
        if len(data) != length + 3:
          if attempt < max_retries - 1:
            time.sleep(retry_delay)
            continue
          raise Error('Incomplete frame.')

        if self._socket is None:
          # A SYSTEM can also arrive during an output read or command.
          self._serial_frame_at = time.monotonic()
        logging.debug('Received frame (%d bytes).', len(data))
        data, crc = data[:-2], int.from_bytes(data[-2:], byteorder='big')

        # Validate CRC
        if (crc != self._crc(data)):
          if attempt < max_retries - 1:
            time.sleep(retry_delay)
            continue
          raise Error('Invalid frame checksum.')

        # Validate module ID
        if self._module_id != data[1:2]:
          if attempt < max_retries - 1:
            time.sleep(retry_delay)
            continue
          raise Error('Invalid module ID.')

        return data

      except (Error, OSError, serial.SerialException) as e:
        # Do not expose received bytes or transport exception details in logs.
        if not isinstance(e, Error):
          e = Error('Channel read failed.')
        last_error = e
        if attempt < max_retries - 1:
          logging.debug('Attempt %d failed: %s. Retrying...', attempt + 1, str(e))
          time.sleep(retry_delay)
          continue

    # If we get here, all retries failed
    raise last_error or Error('Failed to read message after {} attempts'.format(max_retries))

  def _send_message(self,
                    message: _Message,
                    channel: _Channel,
                    address: bytes = b'',
                    data: bytes = b'', *, wait: bool = True) -> None:
    output = b''.join(
        (self._module_id, message.value, channel.value, bytes([len(address)]), address, data))
    output = bytes([len(output)]) + output
    output += self._crc(output).to_bytes(2, byteorder='big')
    logging.debug('Sending frame (%d bytes).', len(output))
    try:
      if self._socket is not None:
        self._socket.sendall(output)
      elif self._channel.write(output) != len(output):
        logging.warning('Incomplete serial write.')
        raise Error('Incomplete channel write.')
    except (OSError, serial.SerialException) as exc:
      if self._socket is None:
        logging.warning('Serial write failed (errno=%s).', _serial_errno(exc))
      raise Error('Channel write failed.') from None
    if wait and message != self._Message.STATUS:
      time.sleep(1)

  @staticmethod
  def _parse_bytes(data: bytes, one_based: bool = True) -> typing.Set[int]:
    bits = int.from_bytes(data, byteorder='little')
    base = 1 if one_based else 0
    return {i + base for i in range(bits.bit_length()) if bits & 1 << i}

  @staticmethod
  def _make_hex(data: bytes) -> str:
    return ' '.join('%02x' % d for d in data)

  def _close(self) -> None:
    if getattr(self, '_channel', None):
      self._channel.close()
      self._channel = None
    if getattr(self, '_socket', None):
      self._socket.close()
      self._socket = None
