"""Checks and file edits for the values the settings page (/update/) receives.

Anyone who can join the device's setup wifi can send /update/ a request, and so
can any web page open in a browser on that wifi.  Anyone there can also read the
settings page and its logs, so the saved home wifi password and device token are
never shown on it (see SAVED) and request logs leave out query strings (see
QueryStringFilter).
The values end up in /etc/environment (read by systemd, python-dotenv and the
boot script rc.local), in the setup wifi's NetworkManager profile, and, through
rc.local, in a sed command run as root at every boot.  So a value must not be
able to change the meaning of any of those: no line breaks or other control
characters anywhere, and a strict set of characters for the setup wifi's name
and password, which were written into a shell command as they came.

Only the standard library is used here, so the checks can be tested on any
computer: python3 -m unittest test_settings_safety
"""

import logging
import os
import re
import tempfile

# The setup wifi's name, as phones list it: up to 32 characters, starting and
# ending with a letter or digit.
HOSTAPD_NAME_RE = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9 _.-]{0,30}[A-Za-z0-9_.-])?')

# Its password.  WPA2 takes 8 to 63 characters.  Quotes, backslashes, "$",
# "/", "&", ";" and spaces are left out: they mean something to the shell, to
# sed, to the environment file or to NetworkManager's profile.
HOSTAPD_PASSWORD_RE = re.compile(r'[A-Za-z0-9!#%+,.:=?@^_~*-]{8,63}')

# Values that are numbers on the device.
NUMBER_KEYS = ('simpleaq_interval', 'hostap_retry_interval_sec', 'max_backlog_writes')

# The sensors' I2C bus, as a device path.
I2C_BUS_RE = re.compile(r'/dev/i2c-[0-9]{1,3}')

CONTROL_CHARACTERS_RE = re.compile(r'[\x00-\x1f\x7f]')

# Home Assistant's MQTT broker (see home_assistant.py): a host name or an IPv4
# or IPv6 address, or nothing, which turns the reporting off.
MQTT_HOST_RE = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|(?=[0-9A-Fa-f:.]{2,45}$)[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*')

# Where Home Assistant listens for discovery: topic levels, no wildcards.
DISCOVERY_PREFIX_RE = re.compile(r'[A-Za-z0-9_-]{1,32}(?:/[A-Za-z0-9_-]{1,32}){0,3}')

# The broker's user name and password are written to /etc/environment quoted,
# and read back by python-dotenv and by systemd.  Those two disagree about a
# quote or backslash inside quotes, and python-dotenv expands "${...}".
MQTT_CREDENTIAL_KEYS = ('mqtt_username', 'mqtt_password')
MQTT_CREDENTIAL_BAD_RE = re.compile(r"['\\]|\$\{")

# What the settings page shows in place of a saved secret: the home wifi
# password and the device token.  When it comes back in a request, the saved
# value is kept.  "\u2022" can't be part of a WPA password (printable ASCII only)
# or of a device token, so it can't be mistaken for one.  The field isn't left
# empty instead: an empty wifi password means an open network, and the SimpleAQ
# app reads an empty token as "this device isn't set up yet".
SAVED = '\u2022' * 8

# Device tokens that are placeholders rather than secrets.  They are shown as
# they are, so the app can still tell that the device isn't set up.
TOKEN_PLACEHOLDERS = ('', 'none', 'your_token_here')


def shown(value, placeholders=('',)):
  """What the settings page shows for a saved secret: SAVED, or nothing (or a
  placeholder, if it is one) when there isn't one."""
  value = value or ''
  if value.strip().lower() in placeholders:
    return value
  return SAVED


def without_query(text):
  """`text` with every query string ("?..." up to a space or quote) cut out.
  Requests to /update/ by GET carry the wifi password and token in theirs."""
  return re.sub(r'\?[^\s"]*', '?(left out)', text)


class QueryStringFilter(logging.Filter):
  """Takes query strings out of the request lines the web server logs.  The
  settings page shows that log (/debug/hostap/) to anyone on the setup wifi."""

  def filter(self, record):
    message = record.getMessage()
    if '?' in message:
      record.msg = without_query(message)
      record.args = ()
    return True


def update_problems(args):
  """What is wrong with the arguments of an /update/ request, as a list of
  sentences for the person who sent it; empty when nothing is.

  `args` maps each argument's name to its value (a string), like Flask's
  request.args.
  """
  problems = []

  for key in args.keys():
    if CONTROL_CHARACTERS_RE.search(args.get(key) or ''):
      problems.append('"{}" contains a line break or another control character.'.format(key))

  name = args.get('simpleaq_hostapd_name')
  if name is not None and not HOSTAPD_NAME_RE.fullmatch(name):
    problems.append(
        'The setup network name must be 1 to 32 letters, digits, spaces, dots, dashes or underscores, '
        'starting with a letter or digit and not ending with a space.')

  password = args.get('simpleaq_hostapd_password')
  if password is not None and not HOSTAPD_PASSWORD_RE.fullmatch(password):
    problems.append(
        'The setup network password must be 8 to 63 characters: letters, digits and any of ! # % + , . : = ? @ ^ _ ~ * -')

  if (args.get('local_wifi_password') == SAVED and
      args.get('local_wifi_network') != args.get('original_local_wifi_network')):
    problems.append('Type the wifi password again when changing the wifi network.')

  hide = args.get('simpleaq_hostapd_hide_ssid')
  if hide is not None and hide not in ('0', '1'):
    problems.append('"simpleaq_hostapd_hide_ssid" must be 0 or 1.')

  for key in NUMBER_KEYS:
    value = args.get(key)
    if value is not None and not re.fullmatch(r'[0-9]{1,9}', value):
      problems.append('"{}" must be a whole number.'.format(key))

  i2c_bus = args.get('i2c_bus')
  if i2c_bus is not None and not I2C_BUS_RE.fullmatch(i2c_bus):
    problems.append('"i2c_bus" must be a device path such as /dev/i2c-1.')

  mqtt_host = args.get('mqtt_host')
  if mqtt_host and not MQTT_HOST_RE.fullmatch(mqtt_host):
    problems.append('The MQTT broker must be a host name or an IP address.')

  mqtt_port = args.get('mqtt_port')
  if mqtt_port and not (re.fullmatch(r'[0-9]{1,5}', mqtt_port) and 1 <= int(mqtt_port) <= 65535):
    problems.append('The MQTT port must be a number from 1 to 65535, or empty for the usual one.')

  mqtt_tls = args.get('mqtt_tls')
  if mqtt_tls is not None and mqtt_tls not in ('0', '1'):
    problems.append('"mqtt_tls" must be 0 or 1.')

  prefix = args.get('homeassistant_discovery_prefix')
  if prefix and not DISCOVERY_PREFIX_RE.fullmatch(prefix):
    problems.append('The Home Assistant discovery prefix must be letters, digits, "_" or "-", '
                    'in up to four parts separated by "/".')

  for key in MQTT_CREDENTIAL_KEYS:
    value = args.get(key)
    if value and (MQTT_CREDENTIAL_BAD_RE.search(value) or len(value) > 128):
      problems.append('The MQTT user name and password must be at most 128 characters, '
                      'without \' or \\ or "${".')
      break

  return problems


def set_keyfile_lines(path, values):
  """Sets every line of the file at `path` that starts with `key=` to
  `key=value`, for each key and value in `values`, as
  sed -i "s/^key=.*/key=value/" did, but without a shell and with the value
  taken literally.  The file keeps its permissions; it is replaced in one step,
  so a reader never sees half of it.

  The values must already have passed update_problems.
  """
  with open(path) as f:
    lines = f.read().split('\n')

  for i, line in enumerate(lines):
    for key, value in values.items():
      if line.startswith(key + '='):
        lines[i] = key + '=' + value
        break

  mode = os.stat(path).st_mode & 0o7777
  descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix='.simpleaq-')
  try:
    with os.fdopen(descriptor, 'w') as f:
      f.write('\n'.join(lines))
    os.chmod(temporary, mode)
    os.replace(temporary, path)
  except BaseException:
    try:
      os.remove(temporary)
    except OSError:
      pass
    raise
