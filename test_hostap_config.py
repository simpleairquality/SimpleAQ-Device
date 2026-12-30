"""Tests for the settings page (hostap_config.py) and what it does with the
saved secrets.  Run with: python3 -m unittest test_hostap_config

They need Flask and the other libraries hostap_config.py imports, and are
skipped without them.  Nothing on the computer running them is changed: the
wifi profile, the environment file and the shell are stood in for.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

import settings_safety
from settings_safety import SAVED

try:
  import dotenv
  import hostap_config
  HAVE_FLASK = True
except ImportError:
  HAVE_FLASK = False

WIFI_PASSWORD = 'hunter2-hunter2'
TOKEN = 'tok-0123456789abcdef'


@unittest.skipUnless(HAVE_FLASK, 'Flask and the settings page libraries are not installed')
class SettingsPageTest(unittest.TestCase):

  def setUp(self):
    self.directory = tempfile.TemporaryDirectory()
    self.addCleanup(self.directory.cleanup)
    self.env_file = os.path.join(self.directory.name, 'environment')
    with open(self.env_file, 'w') as f:
      f.write("endpoint_type='SIMPLEAQ'\ninflux_bucket='device-1'\ninflux_token='{}'\n".format(TOKEN))
    environment = {
        'env_file': self.env_file,
        'sqlite_db_path': os.path.join(self.directory.name, 'data', 'simpleaq.db'),
        'reboot_status_file': os.path.join(self.directory.name, 'reboot'),
        'endpoint_type': 'SIMPLEAQ',
        'influx_bucket': 'device-1',
        'influx_token': TOKEN,
    }
    self.wifi = {'802-11-wireless.ssid': 'Home', '802-11-wireless-security.psk': WIFI_PASSWORD}
    self.wifi_set = []
    for patcher in [
        mock.patch.dict(os.environ, environment),
        mock.patch.object(hostap_config, 'get_wifi_field', side_effect=lambda field: self.wifi[field]),
        mock.patch.object(hostap_config, 'get_mac', return_value='00:00:00:00:00:00'),
        mock.patch.object(hostap_config, 'set_wifi_credentials',
                          side_effect=lambda network, psk: self.wifi_set.append((network, psk))),
        mock.patch.object(hostap_config, 'get_psk', side_effect=lambda network, password: 'psk:' + password),
        mock.patch.object(hostap_config.settings_safety, 'set_keyfile_lines'),
        mock.patch.object(hostap_config.os, 'system', return_value=0)]:
      patcher.start()
      self.addCleanup(patcher.stop)
    self.client = hostap_config.app.test_client()

  def page(self):
    return self.client.get('/').get_data(as_text=True)

  def stored(self):
    return dotenv.dotenv_values(self.env_file)

  def form(self, **changes):
    """What the page's form sends when submitted with `changes` typed in."""
    values = {
        'original_local_wifi_network': 'Home', 'local_wifi_network': 'Home',
        'original_local_wifi_password': SAVED, 'local_wifi_password': SAVED,
        'endpoint_type': 'SIMPLEAQ', 'influx_bucket': 'device-1', 'influx_token': SAVED,
    }
    values.update(changes)
    return values

  def test_the_page_never_shows_the_saved_secrets(self):
    page = self.page()
    self.assertNotIn(WIFI_PASSWORD, page)
    self.assertNotIn(TOKEN, page)
    self.assertIn('name="local_wifi_password" type="password" value="{}"'.format(SAVED), page)
    self.assertIn('name="influx_token" type="password" value="{}"'.format(SAVED), page)
    self.assertIn('value="device-1"', page)   # the device ID stays: the app reads it
    self.assertIn('<form method="post" action="/update/">', page)

  def test_every_page_fits_a_phone(self):
    # Without the viewport tag a phone draws the page 980 px wide, tiny until zoomed.
    pages = {'/': self.page(),
             '/purge_warn/': self.client.get('/purge_warn/').get_data(as_text=True),
             '/update/': self.client.post('/update/', data=self.form()).get_data(as_text=True)}
    for path, page in pages.items():
      self.assertIn('<meta name="viewport" content="width=device-width, initial-scale=1">', page, path)
      self.assertIn('@media (max-width: 640px)', page, path)

  def test_the_page_shows_settings_saved_since_it_started(self):
    # The Bluetooth setup writes the environment file while the page is up; a
    # page still showing the old values would write them back when saved.
    dotenv.set_key(self.env_file, 'influx_bucket', 'device-2', quote_mode='always')
    dotenv.set_key(self.env_file, 'influx_server', 'https://aq.example.org/api/dataupload', quote_mode='always')
    page = self.page()
    self.assertIn('value="device-2"', page)
    self.assertIn('https://aq.example.org/api/dataupload', page)
    self.assertNotIn('device-1', page)
    self.assertEqual(self.client.post('/update/', data=self.form(influx_bucket='device-2')).status_code, 200)
    self.assertEqual(self.stored()['influx_server'], 'https://aq.example.org/api/dataupload')
    self.assertEqual(self.stored()['influx_token'], TOKEN)

  def test_download_all_local_data_has_the_stored_readings(self):
    # The download skips any row it can't re-encode, so a missing import
    # there gives an empty file rather than an error.
    from localstorage.localsqlite import LocalSqlite
    os.makedirs(os.path.dirname(os.environ['sqlite_db_path']), exist_ok=True)
    reading = {'point': 'System', 'field': 'device_uptime_sec', 'value': 12.0, 'time': '2026-12-14T00:00:00Z'}
    with LocalSqlite(os.environ['sqlite_db_path']) as storage:
      storage.writejson(reading)
    lines = self.client.get('/simpleaq.ndjson').get_data(as_text=True).splitlines()
    self.assertEqual([json.loads(line) for line in lines], [reading])

  def store(self, *readings):
    from localstorage.localsqlite import LocalSqlite
    os.makedirs(os.path.dirname(os.environ['sqlite_db_path']), exist_ok=True)
    with LocalSqlite(os.environ['sqlite_db_path']) as storage:
      for reading in readings:
        storage.writejson(reading)

  def reading(self, n, field='device_uptime_sec'):
    return {'point': 'System', 'field': field, 'value': float(n), 'time': '2026-12-14T00:00:00Z'}

  def test_the_download_is_named_after_the_device(self):
    response = self.client.get('/simpleaq.ndjson')
    self.assertEqual(response.headers['Content-Disposition'], 'attachment; filename="device-1.ndjson"')

  def test_the_download_keeps_its_old_name_without_a_simpleaq_device_id(self):
    for key, value in [('influx_bucket', 'YOUR_BUCKET_HERE'),   # not set up yet
                       ('influx_bucket', 'a "quoted" name'),     # not a device ID
                       ('influx_bucket', ''),
                       ('endpoint_type', 'INFLUXDB')]:           # a private InfluxDB's bucket
      with self.subTest(key=key, value=value):
        dotenv.set_key(self.env_file, 'endpoint_type', 'SIMPLEAQ', quote_mode='always')
        dotenv.set_key(self.env_file, 'influx_bucket', 'device-1', quote_mode='always')
        dotenv.set_key(self.env_file, key, value, quote_mode='always')
        response = self.client.get('/simpleaq.ndjson')
        self.assertEqual(response.headers['Content-Disposition'], 'attachment; filename="simpleaq.ndjson"')

  def test_the_page_says_about_how_big_the_download_is(self):
    self.store(*[self.reading(n) for n in range(50)])
    size = len(self.client.get('/simpleaq.ndjson').get_data())
    # Fifty readings are all in the sample, so the figure is the download's own.
    self.assertGreater(size, 1000)
    self.assertIn('50, {} to download'.format(hostap_config.rough_size(size)), self.page())

  def test_the_size_is_worked_out_from_the_newest_readings(self):
    self.store(self.reading(1, field='x' * 1000), self.reading(2), self.reading(3))
    newest = len(json.dumps(self.reading(3))) + 1
    from localstorage.localsqlite import LocalSqlite
    with mock.patch.object(hostap_config, 'SIZE_SAMPLE_ROWS', 2), \
         LocalSqlite(os.environ['sqlite_db_path']) as storage:
      self.assertEqual(hostap_config.download_size(storage, 3), 3 * newest)

  def test_an_empty_device_shows_no_size(self):
    page = self.page()
    self.assertNotIn('to download', page)

  def test_rough_sizes(self):
    for size, words in [(0, ''), (500, 'under 1 kB'), (1500, 'about 1.5 kB'), (9990, 'about 10 kB'),
                        (250000, 'about 250 kB'), (12345678, 'about 12 MB'), (3.4e9, 'about 3.4 GB')]:
      self.assertEqual(hostap_config.rough_size(size), words, size)

  def test_a_device_not_set_up_shows_its_placeholder(self):
    dotenv.set_key(self.env_file, 'influx_token', 'YOUR_TOKEN_HERE', quote_mode='always')
    self.assertIn('value="YOUR_TOKEN_HERE"', self.page())

  def test_the_form_sent_back_unchanged_keeps_everything(self):
    response = self.client.post('/update/', data=self.form())
    self.assertEqual(response.status_code, 200)
    self.assertEqual(self.wifi_set, [])
    self.assertEqual(self.stored()['influx_token'], TOKEN)

  def test_new_values_typed_in_replace_them(self):
    self.client.post('/update/', data=self.form(local_wifi_password='a-new-password', influx_token='tok-new'))
    self.assertEqual(self.wifi_set, [('Home', 'psk:a-new-password')])
    self.assertEqual(self.stored()['influx_token'], 'tok-new')

  def test_a_new_network_without_its_password_is_refused(self):
    response = self.client.post('/update/', data=self.form(local_wifi_network='Other'))
    self.assertEqual(response.status_code, 400)
    self.assertEqual(self.wifi_set, [])

  def test_the_websites_and_apps_get_request_still_works(self):
    # What www.simpleaq.org's guided setup and the SimpleAQ app send.
    response = self.client.get('/update/', query_string={
        'local_wifi_network': 'Home', 'local_wifi_password': 'from-the-site',
        'original_local_wifi_network': '', 'original_local_wifi_password': '',
        'endpoint_type': 'SIMPLEAQ', 'influx_bucket': 'device-2', 'influx_token': 'tok-site',
        'influx_server': 'https://www.simpleaq.org/api/dataupload'})
    self.assertEqual(response.status_code, 200)
    self.assertEqual(self.wifi_set, [('Home', 'psk:from-the-site')])
    self.assertEqual((self.stored()['influx_bucket'], self.stored()['influx_token']), ('device-2', 'tok-site'))

  def setup_wifi_written(self, **changes):
    """The values /update/ writes into hostapd's file for the setup wifi."""
    conf = os.path.join(self.directory.name, 'simpleaq.conf')
    with open(conf, 'w') as f:
      f.write('ssid=SimpleAQ\nwpa_passphrase=SimpleAQ\nignore_broadcast_ssid=0\n')
    with mock.patch.object(hostap_config.setup_wifi, 'CONF_FILE', conf):
      self.assertEqual(self.client.post('/update/', data=self.form(**changes)).status_code, 200)
    calls = [call for call in hostap_config.settings_safety.set_keyfile_lines.call_args_list
             if call.args[0] == conf]
    self.assertEqual(len(calls), 1)
    return calls[0].args[1]

  def test_the_setup_wifi_name_and_password_go_to_hostapd(self):
    written = self.setup_wifi_written(simpleaq_hostapd_name='Back porch_2',
                                      simpleaq_hostapd_password='Str0ng!pass#word')
    self.assertEqual(written, {'ssid': 'Back porch_2', 'wpa_passphrase': 'Str0ng!pass#word',
                               'ignore_broadcast_ssid': '0'})

  def test_the_hidden_box_hides_the_setup_wifi(self):
    self.assertEqual(self.setup_wifi_written(simpleaq_hostapd_hide_ssid='1'),
                     {'ignore_broadcast_ssid': '1'})

  def test_an_unticked_box_shows_it_again(self):
    self.assertEqual(self.setup_wifi_written(), {'ignore_broadcast_ssid': '0'})

  def test_a_refused_setup_wifi_password_changes_nothing(self):
    response = self.client.post('/update/', data=self.form(simpleaq_hostapd_password='short'))
    self.assertEqual(response.status_code, 400)
    hostap_config.settings_safety.set_keyfile_lines.assert_not_called()

  def test_the_setup_wifi_has_a_log_page(self):
    with mock.patch.object(hostap_config.subprocess, 'run',
                           return_value=mock.Mock(stdout=b'hostapd log')) as run:
      response = self.client.get('/debug/setup-wifi/')
    self.assertEqual(response.get_data(), b'hostapd log')
    self.assertEqual(run.call_args.args[0],
                     ['journalctl', '-u', 'simpleaq-ap.service', '-u', 'simpleaq-ap-dhcp.service'])
    self.assertIn('href="/debug/setup-wifi/"', self.page())

  def test_the_request_log_leaves_out_the_query_string(self):
    with self.assertLogs('werkzeug', level='INFO') as logs:
      import logging
      logging.getLogger('werkzeug').info('%s - - "%s" %s %s', '192.168.4.20',
                                         'GET /update/?local_wifi_password=from-the-site HTTP/1.1', 200, '-')
    self.assertNotIn('from-the-site', '\n'.join(logs.output))


if __name__ == '__main__':
  unittest.main()
