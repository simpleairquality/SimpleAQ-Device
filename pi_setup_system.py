"""What the Bluetooth setup does to a Raspberry Pi device.

ble_setup_session.py decides; this module acts, through NetworkManager
(nmcli), /etc/environment and SimpleAQ's upload address.  Every command is run
without a shell.

The new wifi network is tried on a separate, temporary NetworkManager profile,
so a wrong name or password never replaces settings that work: the "Wifi"
profile is only changed once the network has been joined and the sender has
shown they own the device.
"""

import configparser
import json
import logging
import os
import socket
import subprocess
import urllib.parse

import dotenv
import requests
from requests_toolbelt import MultipartEncoder

import ble_setup_session as session
import wifi_settings

log = logging.getLogger(__name__)

TEST_CONNECTION = 'SimpleAQ-Setup-Test'
WIFI_CONNECTION = 'Wifi'
WIFI_INTERFACE = 'wlan0'
DEFAULT_SERVER = 'https://www.simpleaq.org/api/dataupload'
WIFI_WAIT_SECONDS = 30
MACHINE_ID_FILE = '/etc/machine-id'
# The home wifi the image ships with (files/wifi.nmconnection), until one is set.
PLACEHOLDER_SSID = 'your_wifi_name'
MODEL_FILE = '/proc/device-tree/model'


def _run(args, timeout=60):
  result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
  if result.returncode != 0:
    log.info('%s answered %d: %s', ' '.join(args[:4]), result.returncode, result.stderr.strip()[:200])
  return result


def _real(value):
  """A setting from /etc/environment, or '' for an unset or example value."""
  value = (value or '').strip()
  return '' if value.startswith('YOUR_') else value



def server_address(server):
  """The host and port of `server`, an http or https address such as
  https://www.simpleaq.org/api/dataupload, or None when it isn't one."""
  try:
    parts = urllib.parse.urlsplit(server or '')
    port = parts.port or {'https': 443, 'http': 80}.get(parts.scheme)
  except ValueError:
    return None
  if not parts.hostname or not port:
    return None
  return parts.hostname, port

class PiSystem:

  def __init__(self, env_file):
    self.env_file = env_file

  def _env(self):
    return dotenv.dotenv_values(self.env_file)

  # What the device is now ------------------------------------------------

  def current(self):
    env = self._env()
    server = _real(env.get('influx_server'))
    if env.get('endpoint_type') != 'SIMPLEAQ':
      # Set up for a private InfluxDB, or not at all: nothing SimpleAQ owns.
      return session.Current(server=DEFAULT_SERVER)
    return session.Current(
        device_id=_real(env.get('influx_bucket')),
        token=_real(env.get('influx_token')),
        server=server if session.SERVER_RE.fullmatch(server or '') else DEFAULT_SERVER)

  def setup_wifi_name(self):
    """The name of the device's setup wifi, worked out as rc.local does."""
    name = _real(self._env().get('simpleaq_hostapd_name')) or 'SimpleAQ'
    if name != 'SimpleAQ':
      return name
    try:
      with open(MACHINE_ID_FILE) as f:
        return 'SimpleAQ-' + f.read().strip()[:4]
    except OSError:
      return name

  def info(self):
    try:
      with open(MODEL_FILE) as f:
        model = f.read().strip('\x00\n ')
    except OSError:
      model = ''
    env = self._env()
    return {
        'kind': 'raspberry-pi',
        'model': model,
        'firmware': env.get('image_name') or '',
        'setupWifi': self.setup_wifi_name(),
    }

  # An attempt ------------------------------------------------------------

  def try_wifi(self, ssid, password):
    """Joins the network on the temporary profile.  True once it is up."""
    self._delete_test_connection()
    # Kept in memory only (save no), so it never outlives this attempt.
    add = ['nmcli', 'connection', 'add', 'save', 'no', 'type', 'wifi', 'ifname', WIFI_INTERFACE,
           'con-name', TEST_CONNECTION, 'ssid', ssid,
           'connection.autoconnect', 'no',
           '802-11-wireless.band', 'bg',
           'ipv4.dns-priority', '-100',
           'ipv4.route-metric', '100']
    if password:
      add += ['802-11-wireless-security.key-mgmt', 'wpa-psk', '802-11-wireless-security.psk', password]
    if _run(add).returncode != 0:
      return False
    up = _run(['nmcli', '--wait', str(WIFI_WAIT_SECONDS), 'connection', 'up', TEST_CONNECTION],
              timeout=WIFI_WAIT_SECONDS + 15)
    if up.returncode != 0:
      self.forget_tried_wifi()
      return False
    return True

  def forget_tried_wifi(self):
    """Drops the temporary profile and goes back to the network the device had."""
    self._delete_test_connection()
    self._bring_up_wifi()

  def check_with_simpleaq(self, device_id, token):
    """Uploads an empty file as `device_id` with `token`, as ESP32 devices do,
    and returns the HTTP status; -1 when there was no answer, and 404 only
    when SimpleAQ said the device does not exist."""
    encoder = MultipartEncoder({'id': device_id, 'token': token, 'file': ('file', '\n', 'application/ndjson')})
    try:
      response = requests.post(self.current().server, data=encoder,
                               headers={'Content-Type': encoder.content_type}, timeout=10)
    except requests.exceptions.SSLError:
      # A Raspberry Pi has no clock of its own: one that was off for months
      # can be too far behind to accept the server's certificate.  Let chrony
      # set the clock over the network just joined; the caller tries again.
      log.info('Ownership check: certificate refused; waiting for the clock')
      _run(['chronyc', 'waitsync', '3', '0', '0', '5'], timeout=30)
      return -1
    except requests.RequestException as error:
      log.info('Ownership check got no answer: %s', type(error).__name__)
      return -1
    if response.status_code == 404 and 'Device not found' not in response.text:
      return -1
    return response.status_code

  def internet(self, server=None):
    """Whether `server`, the address the device uploads to (SimpleAQ's when
    none), can be reached over the network just joined: a connection to its
    host and port, so a SimpleAQ server of the owner's own counts as well."""
    try:
      socket.create_connection(server_address(server) or server_address(DEFAULT_SERVER), timeout=10).close()
      return True
    except OSError:
      return False

  def save(self, ssid, password, device_id, token, server):
    """Keeps the settings: the home wifi in the "Wifi" profile, the SimpleAQ
    device in /etc/environment, then lets the recorder restart with them."""
    wifi_settings.set_wifi_credentials(ssid, wifi_settings.psk_for(ssid, password), connection_name=WIFI_CONNECTION)
    # As the settings page writes them.  python-dotenv replaces the file with
    # a new one readable only by its owner, so its permissions are put back.
    mode = os.stat(self.env_file).st_mode & 0o7777
    for key, value in (('endpoint_type', 'SIMPLEAQ'), ('influx_bucket', device_id),
                       ('influx_token', token), ('influx_server', server)):
      dotenv.set_key(self.env_file, key, value, quote_mode='always')
    os.chmod(self.env_file, mode)
    self._delete_test_connection()
    self._bring_up_wifi()
    # simpleaq.py restarts itself and the settings page when it sees this file.
    reboot_status_file = self._env().get('reboot_status_file')
    if reboot_status_file:
      with open(reboot_status_file, 'a'):
        pass

  # Helpers ---------------------------------------------------------------

  def _delete_test_connection(self):
    existing = _run(['nmcli', '-g', 'NAME', 'connection', 'show'])
    if TEST_CONNECTION in existing.stdout.splitlines():
      _run(['nmcli', 'connection', 'delete', TEST_CONNECTION])

  def _bring_up_wifi(self):
    # A device never given a home wifi has only the placeholder network;
    # asking NetworkManager for it would just set it searching (the wifi
    # watchdog leaves it alone for the same reason).
    ssid = _run(['nmcli', '-g', '802-11-wireless.ssid', 'connection', 'show', WIFI_CONNECTION]).stdout.strip()
    if ssid in ('', PLACEHOLDER_SSID):
      return
    # Not waited for: the wifi watchdog and autoconnect also see to it.
    subprocess.Popen(['nmcli', '--wait', '0', 'connection', 'up', WIFI_CONNECTION],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def env_file():
  return os.environ.get('env_file') or '/etc/environment'


def info_json(system):
  return json.dumps(system.info(), separators=(',', ':'))


# BlueZ's key types for a Bluetooth Low Energy long-term key (the
# "Authenticated" value stored with it).
_LTK_KINDS = {
    '0': 'legacy pairing (a listener present while pairing could recover the key)',
    '1': 'legacy pairing, authenticated',
    '2': 'LE Secure Connections',
    '3': 'LE Secure Connections, authenticated',
}


def bluetooth_pairing_kind(adapter_address, device_address, root='/var/lib/bluetooth'):
  """How a phone or computer paired with this Pi, from the key bluetoothd stored.

  LE Secure Connections keeps the link private from a listener even with
  "just works" pairing; legacy pairing does not.  A device that paired without
  bonding leaves no key, and then nothing can be said."""
  path = os.path.join(root, adapter_address.upper(), device_address.upper(), 'info')
  info = configparser.ConfigParser(interpolation=None, strict=False)
  try:
    with open(path) as f:
      info.read_file(f)
  except (OSError, configparser.Error):
    return 'not recorded (no stored key)'
  # Secure Connections leaves one key; legacy pairing also stores the Pi's own
  # key, under a name that changed in BlueZ 5.62.
  for section in ('LongTermKey', 'PeripheralLongTermKey', 'SlaveLongTermKey'):
    if info.has_option(section, 'Authenticated'):
      value = info.get(section, 'Authenticated').strip()
      return _LTK_KINDS.get(value, 'unknown key type ' + value)
  return 'not recorded (no long-term key)'
