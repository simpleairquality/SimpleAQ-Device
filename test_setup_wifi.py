"""Tests for the setup wifi run by hostapd (setup_wifi.py and the image's
files for it; issue #121).  Run with: python3 -m unittest test_setup_wifi

Nothing on the computer running them is changed: hostapd's file, the
environment file and systemctl are stood in for.
"""

import ast
import os
import re
import subprocess
import tempfile
import unittest
from unittest import mock

import setup_wifi

HERE = os.path.dirname(os.path.abspath(__file__))
STAGE = os.path.join(HERE, 'custom_pigen', 'stage2', '04-install-requirements')
FILES = os.path.join(STAGE, 'files')


def read(*path):
  with open(os.path.join(*path)) as f:
    return f.read()


def settings(text):
  """The "key=value" lines of a hostapd or dnsmasq file, as a list of pairs."""
  pairs = []
  for line in text.splitlines():
    if line and not line.startswith('#'):
      key, _, value = line.partition('=')
      pairs.append((key, value))
  return pairs


class SetupWifiTest(unittest.TestCase):

  def setUp(self):
    self.directory = tempfile.TemporaryDirectory()
    self.addCleanup(self.directory.cleanup)
    self.conf = self.path('simpleaq.conf')
    with open(os.path.join(FILES, 'simpleaq-ap.conf')) as shipped, open(self.conf, 'w') as f:
      f.write(shipped.read())
    os.chmod(self.conf, 0o600)
    self.environment = self.path('environment')
    self.machine_id = self.path('machine-id')
    with open(self.machine_id, 'w') as f:
      f.write('4dfb0123456789abcdef0123456789ab\n')
    self.runs = []
    self.said = []

  def path(self, name):
    return os.path.join(self.directory.name, name)

  def set_environment(self, text):
    with open(self.environment, 'w') as f:
      f.write("influx_bucket='device-1'\n" + text)

  def from_environment(self):
    return setup_wifi.from_environment(self.environment, self.conf, self.machine_id,
                                       run=self.runs.append, say=self.said.append)

  # write_settings, as the settings page uses it

  def test_the_name_password_and_hidden_setting_are_written_as_they_are(self):
    self.assertTrue(setup_wifi.write_settings('Back porch_2', 'Str0ng!pass#word', '1', self.conf))
    conf = setup_wifi.read_conf(self.conf)
    self.assertEqual(conf['ssid'], 'Back porch_2')
    self.assertEqual(conf['wpa_passphrase'], 'Str0ng!pass#word')
    self.assertEqual(conf['ignore_broadcast_ssid'], '1')

  def test_the_rest_of_the_file_is_kept(self):
    before = setup_wifi.read_conf(self.conf)
    setup_wifi.write_settings('Garden', 'another-password', '0', self.conf)
    after = setup_wifi.read_conf(self.conf)
    for key in ('ssid', 'wpa_passphrase', 'ignore_broadcast_ssid'):
      before.pop(key), after.pop(key)
    self.assertEqual(after, before)
    self.assertEqual(os.stat(self.conf).st_mode & 0o777, 0o600)

  def test_anything_but_1_shows_the_setup_wifi(self):
    setup_wifi.write_settings(hidden='1', conf_file=self.conf)
    setup_wifi.write_settings(hidden='0', conf_file=self.conf)
    self.assertEqual(setup_wifi.read_conf(self.conf)['ignore_broadcast_ssid'], '0')

  def test_an_empty_name_or_password_is_not_written(self):
    setup_wifi.write_settings('', '', None, self.conf)
    conf = setup_wifi.read_conf(self.conf)
    self.assertEqual((conf['ssid'], conf['wpa_passphrase']), ('SimpleAQ', 'SimpleAQ'))

  def test_without_hostapds_file_nothing_is_done(self):
    self.assertFalse(setup_wifi.write_settings('Garden', 'another-password', '1', self.path('missing.conf')))
    self.assertFalse(os.path.exists(self.path('missing.conf')))

  def test_restarting_leaves_a_stopped_setup_wifi_stopped(self):
    setup_wifi.restart_if_running(run=self.runs.append)
    self.assertEqual(self.runs, [['systemctl', '--no-block', 'try-restart', 'simpleaq-ap.service']])

  # from_environment, as the setup wifi's service runs it before each start

  def test_a_new_device_gets_its_name_from_the_machine_id(self):
    self.set_environment('simpleaq_hostapd_name=SimpleAQ\nsimpleaq_hostapd_password=SimpleAQ\n'
                         'simpleaq_hostapd_hide_ssid=0\n')
    self.assertTrue(self.from_environment())
    self.assertEqual(setup_wifi.read_conf(self.conf)['ssid'], 'SimpleAQ-4dfb')
    self.assertIn('simpleaq_hostapd_name=SimpleAQ-4dfb\n', read(self.environment))
    self.assertIn("influx_bucket='device-1'\n", read(self.environment))
    self.assertEqual(self.runs, [['systemctl', '--no-block', 'try-restart', 'simpleaq-ap.service']])

  def test_before_a_start_nothing_is_restarted(self):
    # simpleaq-ap-interface runs it with --no-restart while the service is
    # starting: a restart then would kill that start (seen at first boot).
    self.set_environment('simpleaq_hostapd_name=SimpleAQ\nsimpleaq_hostapd_password=SimpleAQ\n')
    self.assertTrue(setup_wifi.from_environment(self.environment, self.conf, self.machine_id,
                                                run=self.runs.append, say=self.said.append, restart=False))
    self.assertEqual(setup_wifi.read_conf(self.conf)['ssid'], 'SimpleAQ-4dfb')
    self.assertEqual(self.runs, [])

  def test_the_next_start_changes_nothing(self):
    self.set_environment('simpleaq_hostapd_name=SimpleAQ\nsimpleaq_hostapd_password=SimpleAQ\n')
    self.from_environment()
    self.runs.clear()
    self.assertFalse(self.from_environment())
    self.assertEqual(self.runs, [])

  def test_saved_settings_are_applied(self):
    self.set_environment('simpleaq_hostapd_name=Garden sensor\nsimpleaq_hostapd_password=Str0ng!pass#word\n'
                         'simpleaq_hostapd_hide_ssid=1\n')
    self.from_environment()
    conf = setup_wifi.read_conf(self.conf)
    self.assertEqual((conf['ssid'], conf['wpa_passphrase'], conf['ignore_broadcast_ssid']),
                     ('Garden sensor', 'Str0ng!pass#word', '1'))

  def test_a_saved_password_hostapd_cannot_use_is_left_out(self):
    # Settings saved by firmware that did not check them must not stop the setup wifi.
    self.set_environment('simpleaq_hostapd_name=Garden\nsimpleaq_hostapd_password=short\n')
    self.from_environment()
    conf = setup_wifi.read_conf(self.conf)
    self.assertEqual((conf['ssid'], conf['wpa_passphrase']), ('Garden', 'SimpleAQ'))
    self.assertTrue(self.said)

  def test_a_saved_name_hostapd_cannot_use_is_left_out(self):
    self.set_environment('simpleaq_hostapd_name=$(reboot)\nsimpleaq_hostapd_password=SimpleAQ\n')
    self.from_environment()
    self.assertEqual(setup_wifi.read_conf(self.conf)['ssid'], 'SimpleAQ')
    self.assertIn('simpleaq_hostapd_name=$(reboot)\n', read(self.environment))

  def test_the_name_is_worked_out_as_the_bluetooth_setup_shows_it(self):
    import pi_setup_system
    self.set_environment('simpleaq_hostapd_name=SimpleAQ\n')
    with mock.patch.object(pi_setup_system, 'MACHINE_ID_FILE', self.machine_id):
      system = pi_setup_system.PiSystem.__new__(pi_setup_system.PiSystem)
      with mock.patch.object(system, '_env', return_value={'simpleaq_hostapd_name': 'SimpleAQ'}, create=True):
        shown = system.setup_wifi_name()
    self.assertEqual(setup_wifi.setup_wifi_name('SimpleAQ', self.machine_id), shown)

  def test_without_hostapds_file_rc_local_goes_on(self):
    self.set_environment('simpleaq_hostapd_name=SimpleAQ\n')
    os.remove(self.conf)
    self.assertFalse(self.from_environment())
    self.assertEqual(self.runs, [])


class ImageFilesTest(unittest.TestCase):
  """The image's files for the setup wifi agree with each other and with the
  code that edits them."""

  def test_hostapd_offers_wpa2_alone(self):
    conf = dict(settings(read(FILES, 'simpleaq-ap.conf')))
    self.assertEqual(conf['interface'], 'ap0')
    self.assertEqual(conf['wpa'], '2')
    self.assertEqual(conf['wpa_key_mgmt'], 'WPA-PSK')
    self.assertEqual(conf['rsn_pairwise'], 'CCMP')
    self.assertEqual(conf['ieee80211w'], '0')
    self.assertEqual(conf['hw_mode'], 'g')
    self.assertNotIn('wpa_pairwise', conf)

  def test_the_edited_settings_are_there_once_each(self):
    # set_keyfile_lines and the channel scripts change lines; they never add one.
    keys = [key for key, _ in settings(read(FILES, 'simpleaq-ap.conf'))]
    for key in ('ssid', 'wpa_passphrase', 'ignore_broadcast_ssid', 'channel'):
      self.assertEqual(keys.count(key), 1, key)

  def test_the_defaults_are_as_before(self):
    conf = dict(settings(read(FILES, 'simpleaq-ap.conf')))
    self.assertEqual((conf['ssid'], conf['wpa_passphrase'], conf['ignore_broadcast_ssid']),
                     ('SimpleAQ', 'SimpleAQ', '0'))
    example = read(HERE, 'example.env')
    self.assertIn('simpleaq_hostapd_password=' + conf['wpa_passphrase'] + '\n', example)

  def test_phones_get_the_same_address_range_and_name(self):
    dnsmasq = settings(read(FILES, 'simpleaq-ap-dnsmasq.conf'))
    self.assertIn(('interface', 'ap0'), dnsmasq)
    self.assertIn(('address', '/simpleaq.setup/192.168.4.1'), dnsmasq)
    self.assertIn(('dhcp-range', '192.168.4.10,192.168.4.254,255.255.255.0,60m'), dnsmasq)
    self.assertIn('ADDRESS=192.168.4.1/24', read(FILES, 'simpleaq-ap-interface'))

  def test_networkmanager_leaves_ap0_alone(self):
    self.assertIn('\n[keyfile]\nunmanaged-devices=interface-name:ap0\n', read(FILES, 'NetworkManager.conf'))

  def test_the_image_build_installs_and_starts_it(self):
    run = read(STAGE, '03-run.sh')
    packages = read(STAGE, '00-packages').split()
    self.assertIn('hostapd', packages)
    self.assertIn('dnsmasq-base', packages)
    for name in ('simpleaq-ap.conf', 'simpleaq-ap-dnsmasq.conf', 'simpleaq-ap-interface',
                 'simpleaq-ap.service', 'simpleaq-ap-dhcp.service'):
      self.assertIn('cp files/' + name + ' ', run, name)
      self.assertTrue(os.path.exists(os.path.join(FILES, name)), name)
    self.assertIn('systemctl enable simpleaq-ap simpleaq-ap-dhcp', run)
    self.assertIn('systemctl mask hostapd.service', run)
    for gone in ('simpleaq-ap.nmconnection', 'ap0-setup', 'dnsmasq-shared.d'):
      self.assertNotIn(gone, run)

  def test_the_services_use_the_files_where_the_build_puts_them(self):
    run = read(STAGE, '03-run.sh')
    ap = read(FILES, 'simpleaq-ap.service')
    dhcp = read(FILES, 'simpleaq-ap-dhcp.service')
    self.assertIn('ExecStartPre=/usr/local/bin/simpleaq-ap-interface\n', ap)
    self.assertIn('/usr/local/bin/simpleaq-ap-interface"', run)
    self.assertIn('ExecStart=/usr/sbin/hostapd ' + setup_wifi.CONF_FILE + '\n', ap)
    self.assertIn('"${ROOTFS_DIR}' + setup_wifi.CONF_FILE + '"', run)
    self.assertIn('--conf-file=/etc/simpleaq-ap/dnsmasq.conf', dhcp)
    self.assertIn('"${ROOTFS_DIR}/etc/simpleaq-ap/dnsmasq.conf"', run)
    self.assertIn('Wants=simpleaq-ap-dhcp.service', ap)
    for script in ('simpleaq-ap-interface', '90-simpleaq-ap-channel'):
      self.assertIn('CONF=' + setup_wifi.CONF_FILE + '\n', read(FILES, script), script)
    self.assertIn('AP_SERVICE="' + setup_wifi.SERVICE + '"', read(FILES, 'wifi-watchdog.sh'))
    self.assertIn('SERVICE=' + setup_wifi.SERVICE + '\n', read(FILES, '90-simpleaq-ap-channel'))

  def test_nothing_refers_to_the_old_networkmanager_hotspot(self):
    for name in os.listdir(FILES):
      for old in ('SimpleAQ-AP', 'ap0-setup', 'dnsmasq-shared'):
        self.assertNotIn(old, read(FILES, name), name)
    for name in ('simpleaq.py', 'hostap_config.py', 'pi_setup_system.py', 'setup_wifi.py'):
      text = read(HERE, name)
      self.assertNotIn('SimpleAQ-AP', text, name)
      self.assertNotIn('simpleaq-ap.nmconnection', text, name)

  def test_the_scripts_parse(self):
    for name, shell in (('simpleaq-ap-interface', 'bash'), ('90-simpleaq-ap-channel', 'bash'),
                        ('wifi-watchdog.sh', 'bash'), ('rc.local', 'sh'), ('../03-run.sh', 'bash')):
      result = subprocess.run([shell, '-n', os.path.join(FILES, name)], capture_output=True, text=True)
      self.assertEqual(result.returncode, 0, name + ': ' + result.stderr)

  def test_rc_local_leaves_the_setup_wifi_to_its_service(self):
    rc_local = read(FILES, 'rc.local')
    self.assertNotIn('setup_wifi', rc_local)
    self.assertNotIn('nmcli', rc_local)
    self.assertNotIn('sed ', rc_local)

  def test_the_service_applies_the_saved_settings_before_hostapd_starts(self):
    interface = read(FILES, 'simpleaq-ap-interface')
    self.assertIn('python3 /simpleaq/setup_wifi.py from-environment --no-restart || true\n', interface)
    service = read(FILES, 'simpleaq-ap.service')
    self.assertLess(service.index('ExecStartPre=/usr/local/bin/simpleaq-ap-interface'),
                    service.index('ExecStart=/usr/sbin/hostapd'))

  def test_the_debug_build_still_drops_only_the_firewall_lines(self):
    # 03-run.sh makes the debug build's rc.local with this sed.
    result = subprocess.run(['sed', '/^# Don.t allow any connections/,/-j DROP$/d', os.path.join(FILES, 'rc.local')],
                            capture_output=True, text=True, check=True)
    self.assertNotIn('iptables', result.stdout)
    self.assertIn('exit 0', result.stdout)

  def test_the_channel_script_follows_the_home_wifi(self):
    # Run the dispatcher script with iw, logger and systemctl stood in for.
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    bin_dir = os.path.join(directory.name, 'bin')
    os.mkdir(bin_dir)
    log = os.path.join(directory.name, 'log')
    stand_ins = {
        'iw': 'echo "Interface wlan0"; echo "	channel 11 (2462 MHz), width: 20 MHz"',
        'logger': 'echo "logger $*" >> ' + log,
        'systemctl': 'echo "systemctl $*" >> ' + log,
    }
    for name, body in stand_ins.items():
      with open(os.path.join(bin_dir, name), 'w') as f:
        f.write('#!/bin/sh\n' + body + '\n')
      os.chmod(os.path.join(bin_dir, name), 0o755)
    conf = os.path.join(directory.name, 'simpleaq.conf')
    with open(conf, 'w') as f:
      f.write(read(FILES, 'simpleaq-ap.conf'))
    script = read(FILES, '90-simpleaq-ap-channel').replace('CONF=' + setup_wifi.CONF_FILE, 'CONF=' + conf)
    script_path = os.path.join(directory.name, 'dispatcher')
    with open(script_path, 'w') as f:
      f.write(script)
    environment = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ['PATH'])

    subprocess.run(['bash', script_path, 'wlan0', 'up'], env=environment, check=True)
    self.assertEqual(setup_wifi.read_conf(conf)['channel'], '11')
    self.assertIn('systemctl --no-block try-restart simpleaq-ap.service', read(log))

    os.remove(log)
    subprocess.run(['bash', script_path, 'wlan0', 'up'], env=environment, check=True)
    self.assertFalse(os.path.exists(log))   # already there: nothing done

    subprocess.run(['bash', script_path, 'ap0', 'up'], env=environment, check=True)
    subprocess.run(['bash', script_path, 'wlan0', 'down'], env=environment, check=True)
    self.assertFalse(os.path.exists(log))

  def run_interface_script(self, link):
    # simpleaq-ap-interface with iw, nmcli, ip, sysctl, iptables-legacy and
    # python3 stood in for; returns the channel it leaves in hostapd's file.
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    bin_dir = os.path.join(directory.name, 'bin')
    os.mkdir(bin_dir)
    log = os.path.join(directory.name, 'log')
    stand_ins = {
        'iw': 'case "$*" in *" link") echo "%s";; *" info") echo "Interface wlan0"; '
              'echo "	channel 1 (2412 MHz), width: 20 MHz";; *) exit 0;; esac' % link,
        'nmcli': 'echo wlan0',
        'ip': 'exit 0',
        'sysctl': 'exit 0',
        'iptables-legacy': 'exit 0',
        'python3': 'echo "python3 $*" >> ' + log,
    }
    for name, body in stand_ins.items():
      with open(os.path.join(bin_dir, name), 'w') as f:
        f.write('#!/bin/sh\n' + body + '\n')
      os.chmod(os.path.join(bin_dir, name), 0o755)
    conf = os.path.join(directory.name, 'simpleaq.conf')
    with open(conf, 'w') as f:
      f.write(read(FILES, 'simpleaq-ap.conf'))
    script = read(FILES, 'simpleaq-ap-interface').replace('CONF=' + setup_wifi.CONF_FILE, 'CONF=' + conf)
    script_path = os.path.join(directory.name, 'interface')
    with open(script_path, 'w') as f:
      f.write(script)
    environment = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ['PATH'])
    subprocess.run(['bash', script_path], env=environment, check=True)
    self.assertIn('python3 /simpleaq/setup_wifi.py from-environment --no-restart', read(log))
    return setup_wifi.read_conf(conf)['channel']

  def test_an_idle_home_wifi_leaves_the_default_channel(self):
    self.assertEqual(self.run_interface_script('Not connected.'), '4')

  def test_a_connected_home_wifi_sets_the_channel(self):
    self.assertEqual(self.run_interface_script('Connected to 02:00:00:00:00:01 (on wlan0)'), '1')

  def test_the_settings_page_runs_no_shell(self):
    with open(os.path.join(HERE, 'hostap_config.py')) as f:
      tree = ast.parse(f.read())
    for node in ast.walk(tree):
      if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        self.assertNotEqual(node.func.attr, 'system', 'os.system at line {}'.format(node.lineno))
        for keyword in node.keywords:
          self.assertFalse(keyword.arg == 'shell' and getattr(keyword.value, 'value', None) is True,
                           'shell=True at line {}'.format(node.lineno))


if __name__ == '__main__':
  unittest.main()
