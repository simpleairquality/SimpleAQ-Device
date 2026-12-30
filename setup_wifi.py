"""The setup wifi (SimpleAQ-xxxx): hostapd on ap0, with its settings in
CONF_FILE and its service SERVICE.

hostapd runs it, not NetworkManager, so that it can offer WPA2 alone (issue
#121).  NetworkManager adds WPA-PSK-SHA256 to a hotspot's key management
whenever wpa_supplicant supports protected management frames (1.42.4 on
bookworm, 1.52 on trixie and its main branch all do, in AP mode too and
whatever the profile's pmf setting).  The Pi's wifi chip leaves that suite out
of its beacon, so clients dropped the WPA2 handshake, and the setup wifi had
to offer WPA as well, which the chip then beaconed alone (WPA1 with TKIP).
NetworkManager still runs wlan0, the home wifi.

rc.local runs this file at every start ("from-environment") to name the setup
wifi as it always has and to apply the name, password and hidden setting saved
in /etc/environment.  The settings page writes them with write_settings when
they are saved; SimpleAQ restarts the service afterwards (simpleaq.py).
"""

import os
import subprocess
import sys

import settings_safety

CONF_FILE = '/etc/hostapd/simpleaq.conf'
SERVICE = 'simpleaq-ap.service'
ENVIRONMENT_FILE = '/etc/environment'
MACHINE_ID_FILE = '/etc/machine-id'
DEFAULT_NAME = 'SimpleAQ'


def conf_values(name=None, password=None, hidden=None):
  """The hostapd settings for a setup wifi name, password and hidden setting
  ('1' hides it, anything else shows it).  None leaves a setting as it is.
  Empty is taken as None: hostapd won't start without a name or password."""
  values = {}
  if name:
    values['ssid'] = name
  if password:
    values['wpa_passphrase'] = password
  if hidden is not None:
    values['ignore_broadcast_ssid'] = '1' if hidden == '1' else '0'
  return values


def read_conf(conf_file=None):
  """The settings in hostapd's file, as a dict; empty if there is no file."""
  values = {}
  try:
    with open(conf_file or CONF_FILE) as f:
      for line in f:
        line = line.rstrip('\n')
        if line and not line.startswith('#') and '=' in line:
          key, value = line.split('=', 1)
          values.setdefault(key, value)
  except FileNotFoundError:
    pass
  return values


def write_settings(name=None, password=None, hidden=None, conf_file=None):
  """Writes the setup wifi's name, password and hidden setting into hostapd's
  file, each as it is (no shell).  The values must already have passed
  settings_safety.update_problems.  Returns whether the file was there to
  write: without it (an image older than hostapd's setup wifi) nothing is
  done."""
  conf_file = conf_file or CONF_FILE
  if not os.path.exists(conf_file):
    return False
  values = conf_values(name, password, hidden)
  if values:
    settings_safety.set_keyfile_lines(conf_file, values)
  return True


def restart_if_running(run=subprocess.run):
  """Restarts hostapd if it is running, so it takes up new settings."""
  run(['systemctl', '--no-block', 'try-restart', SERVICE])


def environment_values(environment_file=None):
  """The setup wifi's settings in /etc/environment, as written there (never
  quoted: see example.env)."""
  wanted = ('simpleaq_hostapd_name', 'simpleaq_hostapd_password', 'simpleaq_hostapd_hide_ssid')
  values = {}
  try:
    with open(environment_file or ENVIRONMENT_FILE) as f:
      for line in f:
        key, _, value = line.rstrip('\n').partition('=')
        if key in wanted and key not in values:
          values[key] = value
  except FileNotFoundError:
    pass
  return values


def setup_wifi_name(saved_name, machine_id_file=None):
  """The setup wifi's name: the saved one, or SimpleAQ- and the first four
  characters of the machine id while it is still "SimpleAQ" (or empty)."""
  if saved_name and saved_name != DEFAULT_NAME:
    return saved_name
  try:
    with open(machine_id_file or MACHINE_ID_FILE) as f:
      return DEFAULT_NAME + '-' + f.read().strip()[:4]
  except OSError:
    return DEFAULT_NAME


def from_environment(environment_file=None, conf_file=None, machine_id_file=None,
                     run=subprocess.run, say=print, restart=True):
  """What simpleaq-ap-interface does before each start of the setup wifi
  (with restart=False): names the setup wifi, writes the name back to the
  environment file, and applies the saved name, password and hidden setting
  to hostapd's file.  With restart=True, hostapd is restarted if anything
  changed.

  A saved value that hostapd could not start with (written by firmware that
  did not check it) is left out, so the setup wifi keeps working."""
  environment_file = environment_file or ENVIRONMENT_FILE
  saved = environment_values(environment_file)
  name = setup_wifi_name(saved.get('simpleaq_hostapd_name', ''), machine_id_file)
  if not settings_safety.HOSTAPD_NAME_RE.fullmatch(name):
    say('The saved setup wifi name is not one hostapd can use; keeping the current one.')
    name = None
  password = saved.get('simpleaq_hostapd_password') or None
  if password is not None and not settings_safety.HOSTAPD_PASSWORD_RE.fullmatch(password):
    say('The saved setup wifi password is not one hostapd can use; keeping the current one.')
    password = None
  hidden = saved.get('simpleaq_hostapd_hide_ssid') or None

  if name and saved.get('simpleaq_hostapd_name') != name and os.path.exists(environment_file):
    settings_safety.set_keyfile_lines(environment_file, {'simpleaq_hostapd_name': name})

  before = read_conf(conf_file)
  if not write_settings(name, password, hidden, conf_file):
    say('No setup wifi settings file ({}); nothing to do.'.format(conf_file or CONF_FILE))
    return False
  changed = read_conf(conf_file) != before
  if changed and restart:
    say('Setup wifi settings changed (name {}); restarting it.'.format(read_conf(conf_file).get('ssid')))
    restart_if_running(run)
  elif changed:
    say('Setup wifi settings changed (name {}).'.format(read_conf(conf_file).get('ssid')))
  return changed


if __name__ == '__main__':
  if sys.argv[1:] not in (['from-environment'], ['from-environment', '--no-restart']):
    sys.exit('usage: setup_wifi.py from-environment [--no-restart]')
  from_environment(restart=sys.argv[2:] != ['--no-restart'])
