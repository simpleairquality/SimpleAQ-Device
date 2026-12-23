"""Finds the speed a serial GPS talks at, and gives gpsd its port at that speed.

gpsd opens the port at whatever speed it is set to (9600 baud after the Pi
starts).  If the GPS talks at another speed, gpsd tries the next speed only
after a long run of bytes it can't read: minutes for each speed.  A GPS that
talks at 38400 baud went unseen for a quarter of an hour or more after
power-on.  gpsd won't change speed on request for a device it hasn't
recognised ("Type of ... is unknown"), so this takes the port from gpsd,
listens at each common speed for NMEA, leaves the port at the speed that has
it, and gives the port back.  gpsd starts at the port's speed.
"""
import json
import os
import re
import select
import socket
import termios
import time

# The common speeds, the most common first.
SPEEDS = (9600, 38400, 115200, 4800, 19200, 57600, 230400)
# A GPS sends its sentences in a burst every second.
LISTEN_SEC = 1.5
# gpsd's control socket, through which devices are added and removed.
CONTROL_SOCKETS = ('/run/gpsd.sock', '/var/run/gpsd.sock')
GPSD_ADDRESS = ('127.0.0.1', 2947)
TIMEOUT_SEC = 10

_SENTENCE = re.compile(rb'\$([A-Z]{5},[^$*\r\n]*)\*([0-9A-F]{2})')


def is_nmea(data):
  """True if `data` holds an NMEA sentence with a good checksum."""
  for match in _SENTENCE.finditer(data):
    check = 0
    for byte in match.group(1):
      check ^= byte
    if check == int(match.group(2), 16):
      return True
  return False


def _set_speed(fd, speed):
  """Sets the port raw, 8N1, at `speed`."""
  attrs = termios.tcgetattr(fd)
  attrs[0] = 0
  attrs[1] = 0
  attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
  attrs[3] = 0
  attrs[4] = attrs[5] = getattr(termios, 'B{}'.format(speed))
  termios.tcsetattr(fd, termios.TCSANOW, attrs)
  termios.tcflush(fd, termios.TCIFLUSH)


def _hears_nmea(fd, listen_sec):
  data = b''
  end = time.monotonic() + listen_sec
  while len(data) < 8192:
    left = end - time.monotonic()
    if left <= 0:
      break
    ready, _, _ = select.select([fd], [], [], left)
    if ready:
      data += os.read(fd, 1024)
      if is_nmea(data):
        return True
  return False


def find_speed(port, speeds=SPEEDS, listen_sec=LISTEN_SEC):
  """The speed at which `port` carries NMEA, or None.

  Leaves the port at that speed, or as it was if none has NMEA.
  """
  fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
  try:
    original = termios.tcgetattr(fd)
    for speed in speeds:
      _set_speed(fd, speed)
      if _hears_nmea(fd, listen_sec):
        return speed
    termios.tcsetattr(fd, termios.TCSANOW, original)
    return None
  finally:
    os.close(fd)


def _control_socket():
  if os.environ.get('GPSD_SOCKET'):
    return os.environ['GPSD_SOCKET']
  for path in CONTROL_SOCKETS:
    if os.path.exists(path):
      return path
  return CONTROL_SOCKETS[0]


def gpsd_control(command):
  """Sends gpsd a control command: '+port' adds a device, '-port' removes one."""
  with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control:
    control.settimeout(TIMEOUT_SEC)
    control.connect(_control_socket())
    control.sendall((command + '\n').encode())
    reply = control.recv(64).decode(errors='replace').strip()
  if reply != 'OK':
    raise OSError('gpsd answered {!r} to {!r}'.format(reply, command))


def unrecognised_ports():
  """The ports (device files, not network sources) gpsd has open but hasn't
  recognised a GPS on."""
  with socket.create_connection(GPSD_ADDRESS, timeout=TIMEOUT_SEC) as client:
    stream = client.makefile('rw')
    stream.readline()
    stream.write('?DEVICES;\n')
    stream.flush()
    devices = json.loads(stream.readline()).get('devices', [])
  return [device['path'] for device in devices
          if device.get('path', '').startswith('/') and not device.get('driver')]


def give_gpsd_port_at_gps_speed(port):
  """Takes `port` from gpsd, finds the GPS's speed, and gives the port back.

  Returns the speed, or None if no common speed carries NMEA.
  """
  gpsd_control('-' + port)
  try:
    return find_speed(port)
  finally:
    gpsd_control('+' + port)
