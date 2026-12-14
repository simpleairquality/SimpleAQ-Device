"""Tests for pi_setup_system.py, with stand-ins for nmcli, wpa_passphrase and
the SimpleAQ server, so they run on any computer with the device's Python
requirements: python3 -m unittest test_pi_setup_system
"""

import http.server
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

import pi_setup_system as p

FAKE_COMMAND = r'''#!/usr/bin/env python3
import json, os, sys
log = os.environ['FAKE_LOG']
with open(log, 'a') as f:
  f.write(json.dumps([os.path.basename(sys.argv[0])] + sys.argv[1:]) + '\n')
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
if name == 'wpa_passphrase':
  print('network={\n\tssid="%s"\n\t#psk="%s"\n\tpsk=%s\n}' % (args[0], args[1], 'ab' * 32))
elif args[:4] == ['-g', 'NAME', 'connection', 'show']:
  print('Wifi\nSimpleAQ-AP' + ('\nSimpleAQ-Setup-Test' if os.path.exists(log + '.test-exists') else ''))
elif args[:2] == ['-g', '802-11-wireless.ssid']:
  print(open(log + '.ssid').read() if os.path.exists(log + '.ssid') else 'your_wifi_name')
elif args[:2] == ['connection', 'modify'] and '802-11-wireless.ssid' in args:
  with open(log + '.ssid', 'w') as f:
    f.write(args[args.index('802-11-wireless.ssid') + 1])
elif args[:2] == ['connection', 'add']:
  open(log + '.test-exists', 'w').close()
elif args[:2] == ['connection', 'delete']:
  os.remove(log + '.test-exists')
elif 'up' in args and 'SimpleAQ-Setup-Test' in args and os.path.exists(log + '.fail-up'):
  print('Error: Connection activation failed: Secrets were required, but not provided', file=sys.stderr)
  sys.exit(4)
'''

ENV = """endpoint_type='SIMPLEAQ'
influx_bucket='old-device'
influx_token='old-token'
influx_server='https://www.simpleaq.org/api/dataupload'
simpleaq_hostapd_name=SimpleAQ
image_name=simpleaq-test-image
reboot_status_file={dir}/reboot_status_file
"""


class FakeServer(http.server.BaseHTTPRequestHandler):
  answer = (200, '{"count":0}')

  def do_POST(self):
    self.rfile.read(int(self.headers['Content-Length']))
    FakeServer.received = self.headers['Content-Type']
    code, body = FakeServer.answer
    self.send_response(code)
    self.end_headers()
    self.wfile.write(body.encode())

  def log_message(self, *args):
    pass


class PiSystemTest(unittest.TestCase):

  def setUp(self):
    self.dir = tempfile.mkdtemp()
    bin_dir = os.path.join(self.dir, 'bin')
    os.mkdir(bin_dir)
    for name in ('nmcli', 'wpa_passphrase', 'chronyc'):
      path = os.path.join(bin_dir, name)
      with open(path, 'w') as f:
        f.write(FAKE_COMMAND)
      os.chmod(path, 0o755)
    self.log = os.path.join(self.dir, 'commands')
    self.old_env = dict(os.environ)
    os.environ['FAKE_LOG'] = self.log
    os.environ['PATH'] = bin_dir + os.pathsep + os.environ['PATH']
    self.env_file = os.path.join(self.dir, 'environment')
    with open(self.env_file, 'w') as f:
      f.write(ENV.format(dir=self.dir))
    with open(os.path.join(self.dir, 'machine-id'), 'w') as f:
      f.write('1a2b3c4d5e6f\n')
    p.MACHINE_ID_FILE = os.path.join(self.dir, 'machine-id')
    p.MODEL_FILE = os.path.join(self.dir, 'model')
    with open(p.MODEL_FILE, 'w') as f:
      f.write('Raspberry Pi Zero W Rev 1.1\x00')
    self.system = p.PiSystem(self.env_file)

  def tearDown(self):
    os.environ.clear()
    os.environ.update(self.old_env)
    shutil.rmtree(self.dir)

  def commands(self):
    if not os.path.exists(self.log):
      return []
    with open(self.log) as f:
      return [json.loads(line) for line in f]

  def wifi_brought_up(self):
    # _bring_up_wifi does not wait for nmcli, so give it a moment.
    up = ['nmcli', '--wait', '0', 'connection', 'up', 'Wifi']
    for _ in range(50):
      if up in self.commands():
        return True
      time.sleep(0.05)
    return False

  def set_env(self, text):
    with open(self.env_file, 'w') as f:
      f.write(text.format(dir=self.dir))

  def test_current(self):
    current = self.system.current()
    self.assertEqual((current.device_id, current.token, current.provisioned), ('old-device', 'old-token', True))

  def test_examples_are_not_a_device(self):
    self.set_env("endpoint_type=SIMPLEAQ\ninflux_bucket=YOUR_BUCKET_HERE\ninflux_token=YOUR_TOKEN_HERE\n")
    self.assertFalse(self.system.current().provisioned)
    self.assertEqual(self.system.current().server, p.DEFAULT_SERVER)

  def test_influxdb_is_not_a_simpleaq_device(self):
    self.set_env("endpoint_type='INFLUXDB'\ninflux_bucket='b'\ninflux_token='t'\ninflux_server='https://influx.example'\n")
    self.assertFalse(self.system.current().provisioned)

  def test_setup_wifi_name_as_rc_local_makes_it(self):
    self.assertEqual(self.system.setup_wifi_name(), 'SimpleAQ-1a2b')
    self.set_env("simpleaq_hostapd_name=Garden sensor\n")
    self.assertEqual(self.system.setup_wifi_name(), 'Garden sensor')

  def test_info(self):
    self.assertEqual(json.loads(p.info_json(self.system)), {
        'kind': 'raspberry-pi', 'model': 'Raspberry Pi Zero W Rev 1.1',
        'firmware': 'simpleaq-test-image', 'setupWifi': 'SimpleAQ-1a2b'})

  def test_try_wifi_uses_a_separate_unsaved_profile(self):
    self.assertTrue(self.system.try_wifi('Home Network', 'correct horse'))
    add, up = [c for c in self.commands() if c[0] == 'nmcli' and ('add' in c or 'up' in c)]
    self.assertEqual(add[1:6], ['connection', 'add', 'save', 'no', 'type'])
    self.assertIn('Home Network', add)
    self.assertEqual(add[add.index('802-11-wireless-security.psk') + 1], 'correct horse')
    self.assertEqual(add[add.index('connection.autoconnect') + 1], 'no')
    self.assertEqual(up[-1], 'SimpleAQ-Setup-Test')
    self.assertNotIn('Wifi', [x for c in self.commands() for x in c if c[:3] == ['nmcli', 'connection', 'modify']])

  def test_open_network_has_no_security(self):
    self.assertTrue(self.system.try_wifi('Cafe', ''))
    add = [c for c in self.commands() if 'add' in c][0]
    self.assertNotIn('802-11-wireless-security.key-mgmt', add)

  def test_failed_wifi_goes_back_to_the_old_network(self):
    open(self.log + '.fail-up', 'w').close()
    self.assertFalse(self.system.try_wifi('Home Network', 'wrong password'))
    commands = self.commands()
    self.assertIn(['nmcli', 'connection', 'delete', 'SimpleAQ-Setup-Test'], commands)
    self.assertFalse(os.path.exists(self.log + '.test-exists'))

  def test_failed_wifi_brings_back_the_home_wifi(self):
    with open(self.log + '.ssid', 'w') as f:
      f.write('Old Network')
    open(self.log + '.fail-up', 'w').close()
    self.assertFalse(self.system.try_wifi('Home Network', 'wrong password'))
    self.assertTrue(self.wifi_brought_up())

  def test_failed_wifi_on_a_new_device_leaves_the_placeholder_alone(self):
    open(self.log + '.fail-up', 'w').close()
    self.assertFalse(self.system.try_wifi('Home Network', 'wrong password'))
    self.assertFalse(self.wifi_brought_up())

  def test_save(self):
    os.chmod(self.env_file, 0o644)
    self.system.try_wifi('Home Network', 'correct horse')
    self.system.save(ssid='Home Network', password='correct horse', device_id='new-device',
                     token='new-token', server='https://preview.simpleaq.org/api/dataupload')
    modify = [c for c in self.commands() if c[:3] == ['nmcli', 'connection', 'modify']][0]
    self.assertEqual(modify[3], 'Wifi')
    self.assertEqual(modify[modify.index('802-11-wireless.ssid') + 1], 'Home Network')
    self.assertEqual(modify[modify.index('802-11-wireless-security.psk') + 1], 'ab' * 32)
    with open(self.env_file) as f:
      env = f.read()
    self.assertIn("influx_bucket='new-device'", env)
    self.assertIn("influx_token='new-token'", env)
    self.assertIn("influx_server='https://preview.simpleaq.org/api/dataupload'", env)
    self.assertIn("endpoint_type='SIMPLEAQ'", env)
    self.assertIn('simpleaq_hostapd_name=SimpleAQ\n', env)   # untouched, unquoted for rc.local
    self.assertTrue(os.path.exists(os.path.join(self.dir, 'reboot_status_file')))
    self.assertFalse(os.path.exists(self.log + '.test-exists'))
    self.assertEqual(os.stat(self.env_file).st_mode & 0o777, 0o644)   # still readable by every service
    self.assertTrue(self.wifi_brought_up())

  def serve(self, code, body):
    FakeServer.answer = (code, body)
    server = http.server.HTTPServer(('127.0.0.1', 0), FakeServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    self.addCleanup(server.shutdown)
    self.set_env("endpoint_type='SIMPLEAQ'\ninflux_bucket='d'\ninflux_token='t'\n"
                 "influx_server='http://127.0.0.1:{}/api/dataupload'\n".format(server.server_port))

  def test_ownership_check_answers(self):
    for code, body, expected in [(200, '{"count":0}', 200), (403, 'Invalid token.', 403),
                                 (404, 'Device not found.', 404), (404, '<html>Not Found</html>', -1)]:
      with self.subTest(code=code, body=body):
        self.serve(code, body)
        self.assertEqual(self.system.check_with_simpleaq('d', 'new-token'), expected)
        self.assertTrue(FakeServer.received.startswith('multipart/form-data'))

  def test_ownership_check_without_a_server(self):
    self.set_env("endpoint_type='SIMPLEAQ'\ninflux_bucket='d'\ninflux_token='t'\ninflux_server='http://127.0.0.1:9/x'\n")
    self.assertEqual(self.system.check_with_simpleaq('d', 'new-token'), -1)


class PairingKindTest(unittest.TestCase):

  ADAPTER = 'B8:27:EB:00:00:01'
  DEVICE = 'AA:BB:CC:00:00:02'

  def setUp(self):
    self.root = tempfile.mkdtemp()
    self.addCleanup(shutil.rmtree, self.root)

  def stored(self, text):
    folder = os.path.join(self.root, self.ADAPTER, self.DEVICE)
    os.makedirs(folder)
    with open(os.path.join(folder, 'info'), 'w') as f:
      f.write(text)

  def kind(self):
    return p.bluetooth_pairing_kind(self.ADAPTER.lower(), self.DEVICE.lower(), root=self.root)

  def test_secure_connections(self):
    self.stored('[General]\nName=Phone\n\n[LongTermKey]\nKey=00\nAuthenticated=2\nEncSize=16\n')
    self.assertEqual(self.kind(), 'LE Secure Connections')

  def test_legacy_pairing(self):
    self.stored('[LongTermKey]\nKey=00\nAuthenticated=0\n\n[PeripheralLongTermKey]\nKey=01\nAuthenticated=0\n')
    self.assertTrue(self.kind().startswith('legacy pairing'))

  def test_legacy_key_under_the_old_name(self):
    self.stored('[SlaveLongTermKey]\nKey=01\nAuthenticated=0\n')
    self.assertTrue(self.kind().startswith('legacy pairing'))

  def test_no_key(self):
    self.stored('[General]\nName=Phone\n')
    self.assertEqual(self.kind(), 'not recorded (no long-term key)')

  def test_not_bonded(self):
    self.assertEqual(self.kind(), 'not recorded (no stored key)')



class ServerAddressTest(unittest.TestCase):

  def test_addresses(self):
    self.assertEqual(p.server_address('https://www.simpleaq.org/api/dataupload'), ('www.simpleaq.org', 443))
    self.assertEqual(p.server_address('http://192.168.1.10:3000/api/dataupload'), ('192.168.1.10', 3000))
    self.assertEqual(p.server_address('http://aq.local/api/dataupload'), ('aq.local', 80))
    for bad in (None, '', 'ftp://x/y', 'https://', 'http://host:notaport/'):
      self.assertIsNone(p.server_address(bad), bad)

  def test_internet_means_the_server_can_be_reached(self):
    system = p.PiSystem.__new__(p.PiSystem)
    with mock.patch.object(p.socket, 'create_connection') as connect:
      self.assertTrue(system.internet('http://192.168.1.10:3000/api/dataupload'))
      connect.assert_called_once_with(('192.168.1.10', 3000), timeout=10)
    with mock.patch.object(p.socket, 'create_connection') as connect:
      self.assertTrue(system.internet(None))
      connect.assert_called_once_with(('www.simpleaq.org', 443), timeout=10)
    with mock.patch.object(p.socket, 'create_connection', side_effect=OSError('no route')):
      self.assertFalse(system.internet('https://aq.example.org/api/dataupload'))

if __name__ == '__main__':
  unittest.main()
