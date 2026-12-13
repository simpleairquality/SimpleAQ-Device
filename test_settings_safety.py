"""Tests for settings_safety.py.  Run with: python3 -m unittest test_settings_safety"""

import logging
import os
import stat
import tempfile
import unittest

import settings_safety


# What the device's own settings form sends for a device with the usual settings.
FORM = {
    'local_wifi_network': 'Home Network',
    'local_wifi_password': 'correct horse battery staple',
    'original_local_wifi_network': 'Home Network',
    'original_local_wifi_password': 'correct horse battery staple',
    'endpoint_type': 'SIMPLEAQ',
    'influx_org': '',
    'influx_bucket': 'my-device-id',
    'influx_token': 'abcdefABCDEF0123456789-_',
    'influx_server': 'https://www.simpleaq.org',
    'simpleaq_interval': '60',
    'simpleaq_hostapd_name': 'SimpleAQ-1a2b',
    'simpleaq_hostapd_password': 'SimpleAQ',
    'hostap_retry_interval_sec': '100',
    'max_backlog_writes': '100',
    'i2c_bus': '/dev/i2c-1',
}

# What www.simpleaq.org's guided setup sends.
WEBSITE_LINK = {
    'local_wifi_network': 'Home Network',
    'local_wifi_password': 'p@ss & more',
    'original_local_wifi_network': 'Home Networkold',
    'original_local_wifi_password': 'p@ss & moreold',
    'endpoint_type': 'SIMPLEAQ',
    'influx_bucket': 'my-device-id',
    'influx_token': 'abcdefABCDEF0123456789-_',
    'influx_server': 'https://www.simpleaq.org',
}


def with_changes(**changes):
  args = dict(FORM)
  args.update(changes)
  return args


class UpdateProblemsTest(unittest.TestCase):

  def test_the_usual_requests_pass(self):
    self.assertEqual(settings_safety.update_problems(FORM), [])
    self.assertEqual(settings_safety.update_problems(WEBSITE_LINK), [])
    self.assertEqual(settings_safety.update_problems(with_changes(simpleaq_hostapd_name='SimpleAQ')), [])
    self.assertEqual(settings_safety.update_problems(with_changes(simpleaq_hostapd_name='Back porch sensor_2')), [])
    self.assertEqual(settings_safety.update_problems(with_changes(simpleaq_hostapd_password='Str0ng!pass#word')), [])
    self.assertEqual(settings_safety.update_problems({}), [])

  def test_shell_and_sed_in_the_setup_network_name_are_refused(self):
    for name in ['x"; reboot; echo "', '$(reboot)', '`reboot`', 'a/e;#', 'a&b', 'a\\b', "it's", 'a;b',
                 '', ' leading', 'trailing ', 'x' * 33]:
      with self.subTest(name=name):
        self.assertTrue(settings_safety.update_problems(with_changes(simpleaq_hostapd_name=name)))

  def test_shell_and_sed_in_the_setup_network_password_are_refused(self):
    for password in ['x"; reboot; echo "', '$(reboot)xxxx', '`reboot`xxx', 'abcdefgh/e;#', 'abcd&efgh',
                     'abcd\\efgh', 'abcd efgh', "abcd'efgh", 'short', '', 'x' * 64]:
      with self.subTest(password=password):
        self.assertTrue(settings_safety.update_problems(with_changes(simpleaq_hostapd_password=password)))

  def test_line_breaks_are_refused_in_every_value(self):
    for key in ['influx_token', 'influx_server', 'endpoint_type', 'local_wifi_network', 'local_wifi_password', 'anything']:
      for value in ['abc\nhostap_config_service=x;reboot', 'abc\r', 'a\x00b', 'a\x1bb']:
        with self.subTest(key=key, value=value):
          self.assertTrue(settings_safety.update_problems(with_changes(**{key: value})))

  def test_the_hide_checkbox_is_0_or_1(self):
    self.assertEqual(settings_safety.update_problems(with_changes(simpleaq_hostapd_hide_ssid='1')), [])
    self.assertTrue(settings_safety.update_problems(with_changes(simpleaq_hostapd_hide_ssid='1 x')))

  def test_numbers_must_be_numbers(self):
    for key in settings_safety.NUMBER_KEYS:
      for value in ['', '1; reboot', '-1', '1.5', 'abc']:
        with self.subTest(key=key, value=value):
          self.assertTrue(settings_safety.update_problems(with_changes(**{key: value})))

  def test_the_i2c_bus_is_a_device_path(self):
    self.assertEqual(settings_safety.update_problems(with_changes(i2c_bus='/dev/i2c-11')), [])
    for value in ['', '1', '/dev/i2c-1; reboot', '/dev/sda', '../../etc/passwd']:
      with self.subTest(value=value):
        self.assertTrue(settings_safety.update_problems(with_changes(i2c_bus=value)))

  def test_mqtt_settings(self):
    good = {'mqtt_host': 'homeassistant.local', 'mqtt_port': '1883', 'mqtt_username': 'simpleaq',
            'mqtt_password': 'p@ss word "quoted" $x', 'mqtt_tls': '1', 'homeassistant_discovery_prefix': 'homeassistant'}
    self.assertEqual(settings_safety.update_problems(good), [])
    for host in ['192.168.1.10', 'fd00::1', 'broker', '']:
      with self.subTest(host=host):
        self.assertEqual(settings_safety.update_problems({'mqtt_host': host}), [])
    self.assertEqual(settings_safety.update_problems({'mqtt_port': '', 'homeassistant_discovery_prefix': ''}), [])
    for args in [{'mqtt_host': 'ha.local; reboot'}, {'mqtt_host': 'a b'}, {'mqtt_host': '..'},
                 {'mqtt_host': '-ha.local'}, {'mqtt_port': '0'}, {'mqtt_port': '65536'}, {'mqtt_port': '1883x'},
                 {'mqtt_tls': 'yes'}, {'homeassistant_discovery_prefix': 'home/#'},
                 {'homeassistant_discovery_prefix': '/homeassistant'}, {'mqtt_username': "o'brien"},
                 {'mqtt_password': 'back\\slash'}, {'mqtt_password': '${HOME}'}, {'mqtt_password': 'x' * 129}]:
      with self.subTest(args=args):
        self.assertTrue(settings_safety.update_problems(args))


PROFILE = """[connection]
id=SimpleAQ-AP
type=wifi

[wifi]
mode=ap
ssid=SimpleAQ
hidden=false

[wifi-security]
key-mgmt=wpa-psk
psk=SimpleAQ

[ipv4]
address1=192.168.4.1/24
"""


class SetKeyfileLinesTest(unittest.TestCase):

  def setUp(self):
    self.directory = tempfile.TemporaryDirectory()
    self.path = os.path.join(self.directory.name, 'simpleaq-ap.nmconnection')
    with open(self.path, 'w') as f:
      f.write(PROFILE)
    os.chmod(self.path, 0o600)

  def tearDown(self):
    self.directory.cleanup()

  def read(self):
    with open(self.path) as f:
      return f.read()

  def test_sets_the_lines_and_leaves_the_rest(self):
    settings_safety.set_keyfile_lines(self.path, {'ssid': 'Back porch_2', 'psk': 'Str0ng!pass#word'})
    expected = PROFILE.replace('ssid=SimpleAQ', 'ssid=Back porch_2').replace('psk=SimpleAQ', 'psk=Str0ng!pass#word')
    self.assertEqual(self.read(), expected)

  def test_keeps_the_permissions_and_leaves_no_temporary_file(self):
    settings_safety.set_keyfile_lines(self.path, {'ssid': 'Other'})
    self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
    self.assertEqual(os.listdir(self.directory.name), ['simpleaq-ap.nmconnection'])

  def test_takes_values_literally(self):
    # update_problems refuses these; this only shows nothing is interpreted.
    settings_safety.set_keyfile_lines(self.path, {'ssid': 'a&b\\1/e', 'psk': '$(reboot)'})
    self.assertIn('\nssid=a&b\\1/e\n', self.read())
    self.assertIn('\npsk=$(reboot)\n', self.read())


class SavedSecretsTest(unittest.TestCase):

  def test_a_saved_secret_is_never_shown(self):
    self.assertEqual(settings_safety.shown('hunter22'), settings_safety.SAVED)
    self.assertEqual(settings_safety.shown('abcdef0123', settings_safety.TOKEN_PLACEHOLDERS),
                     settings_safety.SAVED)

  def test_nothing_saved_shows_nothing(self):
    self.assertEqual(settings_safety.shown(''), '')
    self.assertEqual(settings_safety.shown(None), '')

  def test_token_placeholders_are_shown_as_they_are(self):
    # The SimpleAQ app reads these as "not set up yet".
    for value in ('YOUR_TOKEN_HERE', 'None', ''):
      self.assertEqual(settings_safety.shown(value, settings_safety.TOKEN_PLACEHOLDERS), value)

  def test_the_page_sent_back_unchanged_passes(self):
    form = with_changes(local_wifi_password=settings_safety.SAVED,
                        original_local_wifi_password=settings_safety.SAVED,
                        influx_token=settings_safety.SAVED)
    self.assertEqual(settings_safety.update_problems(form), [])

  def test_a_new_network_needs_its_password_typed(self):
    form = with_changes(local_wifi_network='Other Network',
                        local_wifi_password=settings_safety.SAVED,
                        original_local_wifi_password=settings_safety.SAVED)
    self.assertEqual(settings_safety.update_problems(form),
                     ['Type the wifi password again when changing the wifi network.'])

  def test_the_stand_in_is_not_a_possible_wifi_password(self):
    # WPA passwords are printable ASCII.
    self.assertFalse(settings_safety.SAVED.isascii())


class QueryStringFilterTest(unittest.TestCase):

  def record(self, msg, *args):
    return logging.LogRecord('werkzeug', logging.INFO, __file__, 1, msg, args, None)

  def test_request_lines_lose_their_query_string(self):
    record = self.record('%s - - "%s" %s %s', '192.168.4.20',
                         'GET /update/?local_wifi_network=Home&local_wifi_password=hunter22&influx_token=abc HTTP/1.1',
                         200, '-')
    self.assertTrue(settings_safety.QueryStringFilter().filter(record))
    message = record.getMessage()
    self.assertNotIn('hunter22', message)
    self.assertNotIn('abc', message)
    self.assertEqual(message, '192.168.4.20 - - "GET /update/?(left out) HTTP/1.1" 200 -')

  def test_other_lines_are_left_alone(self):
    record = self.record('"%s" %s %s', 'GET /debug/hostap/ HTTP/1.1', 200, '-')
    settings_safety.QueryStringFilter().filter(record)
    self.assertEqual(record.getMessage(), '"GET /debug/hostap/ HTTP/1.1" 200 -')


if __name__ == '__main__':
  unittest.main()
