"""What the Bluetooth setup does with the values it receives (docs/ble_setup.md).

This module decides; it does not touch Bluetooth, the network or any file.
Those are done by the `system` object it is given (pi_setup_system.py on a
device, a fake in test_ble_setup_session.py), so all of it can be tested on any
computer with the standard library: python3 -m unittest test_ble_setup_session
"""

import re
import threading

IDLE = 'IDLE'
CONNECTING = 'CONNECTING'
CONNECTED = 'CONNECTED'
NO_INTERNET = 'NO_INTERNET'
WIFI_NOT_FOUND = 'WIFI_NOT_FOUND'
WIFI_FAILED = 'WIFI_FAILED'
LOCKED = 'LOCKED'
INVALID = 'INVALID'
FAILED = 'FAILED'

# The values an attempt is made of, by characteristic.
SSID = 'ssid'
PASSWORD = 'password'
TOKEN = 'token'
DEVICE_ID = 'device_id'
SERVER = 'server'
VALUE_NAMES = (SSID, PASSWORD, TOKEN, DEVICE_ID, SERVER)

# Values written this long after the attempt became complete are still taken,
# as on ESP32 devices.
GRACE_SECONDS = 0.75

# A sealed message (ble_seal.py) begins with its version and its length, so the
# device knows when all of a long one has arrived.
SEALED_HEADER_BYTES = 3
MAX_SEALED_BYTES = 512

MAX_VALUE_BYTES = 512
CONTROL_CHARACTERS_RE = re.compile(r'[\x00-\x1f\x7f]')
SERVER_RE = re.compile(r'https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?')


class Busy(Exception):
  """A value arrived while an attempt is under way."""


class Current:
  """What the device reports as now."""

  def __init__(self, device_id='', token='', server=''):
    self.device_id = device_id or ''
    self.token = token or ''
    self.server = server or ''

  @property
  def provisioned(self):
    return bool(self.device_id and self.token)


def problems(values):
  """Why the values of an attempt cannot be used, or an empty list."""
  found = []
  for name in VALUE_NAMES:
    value = values.get(name)
    if value is not None and CONTROL_CHARACTERS_RE.search(value):
      found.append('{} contains a line break or another control character'.format(name))

  ssid = values.get(SSID) or ''
  if not 1 <= len(ssid.encode('utf-8')) <= 32:
    found.append('the network name must be 1 to 32 bytes')

  password = values.get(PASSWORD) or ''
  if password and not (8 <= len(password) <= 63 or re.fullmatch(r'[0-9A-Fa-f]{64}', password)):
    found.append('a wifi password must be 8 to 63 characters (or 64 hexadecimal digits), or empty for an open network')

  if not values.get(TOKEN):
    found.append('there is no token')

  server = values.get(SERVER)
  if server and not SERVER_RE.fullmatch(server):
    found.append('the server must be an http or https address')

  return found


def authorized(current, device_id, token, check_with_simpleaq):
  """Whether settings sent with `token` (and `device_id`, possibly empty) may
  replace what the device reports as now, as ESP32 devices decide it
  (pairingIsAuthorized in SimpleAQ-Device-ESP).

  `check_with_simpleaq(device_id, token)` uploads an empty file as the device
  and returns the HTTP status, -1 when there was no answer, or 404 only when
  SimpleAQ said the device does not exist.
  """
  if not current.provisioned:
    return True

  same_device = not device_id or device_id == current.device_id
  if same_device and token == current.token:
    return True

  code = -1
  for _ in range(2):
    code = check_with_simpleaq(current.device_id, token)
    if code > 0:
      break
  if code == 200 and same_device:
    return True    # a newer token for the same device
  if code == 404:
    return True    # the old device was deleted, which frees this one
  return False


def attempt(values, system):
  """Makes one attempt with these values and returns its final status."""
  if problems(values):
    return INVALID

  current = system.current()
  device_id = values.get(DEVICE_ID) or ''
  token = values[TOKEN]
  owner = not current.provisioned or ((not device_id or device_id == current.device_id) and token == current.token)

  # A device that is online asks the server it reports to before it leaves the
  # network that works, so that a stranger nearby cannot take it offline by
  # sending it networks to try.  "Online" means that server can be reached, not
  # www.simpleaq.org: a device may report to a SimpleAQ server of its owner's.
  if not owner and system.internet(current.server):
    if not authorized(current, device_id, token, system.check_with_simpleaq):
      return LOCKED
    owner = True

  if not system.try_wifi(values[SSID], values.get(PASSWORD) or ''):
    # The device only uses 2.4 GHz.  A network it didn't see there is out of
    # range, on 5 GHz only, or not the name typed; one it did see was refused
    # for some other reason, most often the password.
    return WIFI_FAILED if system.sees_wifi(values[SSID]) else WIFI_NOT_FOUND

  if not owner and not authorized(current, device_id, token, system.check_with_simpleaq):
    system.forget_tried_wifi()
    return LOCKED

  server = values.get(SERVER) or current.server
  internet = system.internet(server)
  system.save(
      ssid=values[SSID],
      password=values.get(PASSWORD) or '',
      device_id=values.get(DEVICE_ID) or current.device_id,
      token=values[TOKEN],
      server=server)
  return CONNECTED if internet else NO_INTERNET


class SetupSession:
  """The values written over Bluetooth, and the attempt they make.

  `call_later(seconds, function)` runs `function` later on the caller's
  thread (GLib.timeout_add on a device); `run_in_background(function)` runs it
  on another thread, since an attempt takes up to a minute.  `on_status(status)`
  is called whenever the status changes, on whichever thread changed it.
  """

  def __init__(self, system, call_later, run_in_background, log=None, on_status=None, opener=None):
    """`opener(message)` returns the values in a sealed message as a dict of
    strings, or raises ValueError (ble_seal.KeyPair.open on a device)."""
    self.system = system
    self.opener = opener
    self.call_later = call_later
    self.run_in_background = run_in_background
    self.log = log or (lambda message: None)
    self.on_status = on_status or (lambda status: None)
    self.status = IDLE
    self.busy = False
    self.lock = threading.Lock()
    self._clear()

  def _clear(self):
    self.values = {}
    self.pending = False
    self.sealed = b''

  def write(self, name, data, offset=0):
    """A value written over Bluetooth, as bytes.  A long value can arrive in
    parts, each with its offset."""
    if name not in VALUE_NAMES:
      raise KeyError(name)
    if offset + len(data) > MAX_VALUE_BYTES:
      raise ValueError('{} is too long'.format(name))
    with self.lock:
      if self.busy:
        raise Busy()
      held = self.values.get(name, b'')
      self.values[name] = (held[:offset] if offset else b'') + bytes(data)
      if not self.pending and self.values.get(SSID) and self.values.get(TOKEN):
        self.pending = True
        self.call_later(GRACE_SECONDS, self._start)

  def write_sealed(self, data, offset=0):
    """Part or all of a sealed message.  Once all of it has arrived it is
    opened and, if it holds a wifi network and a token, starts an attempt."""
    if self.opener is None:
      raise KeyError('sealed')
    if offset + len(data) > MAX_SEALED_BYTES:
      raise ValueError('the sealed message is too long')
    with self.lock:
      if self.busy:
        raise Busy()
      if offset > len(self.sealed):
        self.sealed = b''      # its start was lost (a disconnection): drop the rest
        return
      self.sealed = (self.sealed[:offset] if offset else b'') + bytes(data)
      if len(self.sealed) < SEALED_HEADER_BYTES:
        return
      length = int.from_bytes(self.sealed[1:SEALED_HEADER_BYTES], 'big')
      if len(self.sealed) < length:
        return
      message = self.sealed
      self._clear()
      self.busy = True
      self.status = CONNECTING
    try:
      opened = self.opener(message)
    except ValueError as error:
      self._end(INVALID, 'Refused: the sealed settings could not be opened ({})'.format(error))
      return
    received = {name: value.encode('utf-8') for name, value in opened.items() if name in VALUE_NAMES}
    if not received.get(SSID) or not received.get(TOKEN):
      self._end(INVALID, 'Refused: the sealed settings have no wifi network or no token')
      return
    self.on_status(CONNECTING)
    self.run_in_background(lambda: self._attempt(received))

  def _end(self, status, message):
    with self.lock:
      self.status = status
      self.busy = False
    self.log(message)
    self.on_status(status)

  def _start(self):
    with self.lock:
      if not self.pending:
        return False
      received = self.values
      self._clear()
      self.busy = True
      self.status = CONNECTING
    self.on_status(CONNECTING)
    self.run_in_background(lambda: self._attempt(received))
    return False   # for GLib: do not call again

  def _attempt(self, received):
    status = FAILED
    try:
      try:
        values = {name: value.decode('utf-8') for name, value in received.items()}
      except UnicodeDecodeError:
        status = INVALID
      else:
        status = attempt(values, self.system)
        if status == INVALID:
          self.log('Refused: ' + '; '.join(problems(values)))
    except Exception as error:    # anything unexpected must still end the attempt
      self.log('The attempt failed: {!r}'.format(error))
      status = FAILED
    finally:
      with self.lock:
        self.status = status
        self.busy = False
      self.log('Bluetooth setup attempt ended: ' + status)
      self.on_status(status)

  def disconnected(self):
    """The phone or computer went away: forget what it wrote, unless an
    attempt has started."""
    with self.lock:
      if not self.busy and not self.pending:
        self._clear()

  def read_status(self):
    with self.lock:
      return self.status
