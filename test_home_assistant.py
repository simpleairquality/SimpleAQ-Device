"""Tests for home_assistant.py.  Run with: python3 -m unittest test_home_assistant

Most tests use a stand-in for the MQTT client.  The PahoTest cases run the real
paho-mqtt client against TinyBroker below, a minimal MQTT 3.1.1 broker, and are
skipped when paho-mqtt isn't installed.  The settings page tests need Flask and
the other libraries hostap_config.py imports, and are skipped without them.
"""

import json
import math
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import home_assistant
from home_assistant import HomeAssistantMqtt, ReportingLocalStorage, Settings

try:
  import paho.mqtt.client  # noqa: F401
  HAVE_PAHO = True
except ImportError:
  HAVE_PAHO = False

try:
  import hostap_config
  HAVE_FLASK = True
except ImportError:
  HAVE_FLASK = False


def row(point, field, value):
  return {'point': point, 'field': field, 'value': value, 'time': '2026-12-11T00:00:00'}


# Every reading the Pi's sensor drivers write (devices/*.py), with the name it
# should get in Home Assistant, or None for one that isn't sent.
DRIVER_READINGS = [
    ('SEN5X', 'pm2.5_ug_m3', 'PM2.5 (SEN5X)'),
    ('SEN5X', 'pm1.0_ug_m3', 'PM1 (SEN5X)'),
    ('SEN5X', 'pm4.0_ug_m3', 'PM4 (SEN5X)'),
    ('SEN5X', 'pm10.0_ug_m3', 'PM10 (SEN5X)'),
    ('SEN5X', 'temperature_C', 'Temperature (SEN5X)'),
    ('SEN5X', 'relative_humidity_pct', 'Humidity (SEN5X)'),
    ('SEN5X', 'voc_index', 'VOC index (SEN5X)'),
    ('SEN5X', 'nox_index', 'NOx index (SEN5X)'),
    ('SEN6X', 'co2_ppm', 'CO2 (SEN6X)'),
    ('SCD4X', 'co2_ppm', 'CO2 (SCD4X)'),
    ('BMP3XX', 'pressure_hPa', 'Pressure (BMP3XX)'),
    ('LPS28', 'pressure_hPa', 'Pressure (LPS28)'),
    ('LPS22', 'pressure_hPa', 'Pressure (LPS22)'),
    ('LPS22', 'temperature_C', 'Temperature (LPS22)'),
    ('BME688', 'voc_ohms', 'Gas resistance (BME688)'),
    ('PM25', 'pm2.5_ug_m3', 'PM2.5 (PMSA003I)'),
    ('PM25', 'pm1.0_ug_m3', 'PM1 (PMSA003I)'),
    ('PM25', 'pm10.0_ug_m3', 'PM10 (PMSA003I)'),
    ('PM25', 'pm1.0_standard_ug_m3', 'PM1 standard (PMSA003I)'),
    ('PM25', 'pm2.5_standard_ug_m3', 'PM2.5 standard (PMSA003I)'),
    ('PM25', 'pm10.0_standard_ug_m3', 'PM10 standard (PMSA003I)'),
    ('PM25', 'particles_over_0.3um_per_dL', 'Particles over 0.3 μm (PMSA003I)'),
    ('PM25', 'particles_over_2.5um_per_dL', 'Particles over 2.5 μm (PMSA003I)'),
    ('PM25', 'particles_over_10.0um_per_dL', 'Particles over 10 μm (PMSA003I)'),
    ('PCBArtistsDecibel', 'sound_level_dB', 'Sound level'),
    ('DFRobotMultiGasNH3', 'NH3_concentration_ppm', 'NH3'),
    ('DFRobotMultiGasNH3', 'NH3_uncorrected_concentration_ppm', 'NH3 (uncorrected)'),
    ('DFRobotMultiGasO2', 'O2_concentration_percent', 'O2'),
    ('DFRobotMultiGasCO', 'CO_concentration_ppm', 'CO'),
    ('DFRobotMultiGasNH3', 'temperature_C', 'NH3 probe temperature'),
    ('System', 'device_uptime_sec', 'Uptime'),
    ('System', 'service_uptime_sec', 'Service uptime'),
    ('System', 'system_time_utc', None),
    ('GPS', 'latitude_degrees', None),
    ('GPS', 'longitude_degrees', None),
    ('GPS', 'altitude_m', None),
]


class DescribeTest(unittest.TestCase):

  def test_every_driver_reading(self):
    for point, field, name in DRIVER_READINGS:
      with self.subTest(point=point, field=field):
        description = home_assistant.describe(point, field)
        if name is None:
          self.assertIsNone(description)
        else:
          self.assertEqual(description['name'], name)

  def test_units_and_classes_home_assistant_accepts(self):
    pm25 = home_assistant.describe('SEN5X', 'pm2.5_ug_m3')
    self.assertEqual((pm25['device_class'], pm25['unit_of_measurement']), ('pm25', 'μg/m³'))
    self.assertNotIn('device_class', home_assistant.describe('SEN5X', 'pm4.0_ug_m3'))
    self.assertEqual(home_assistant.describe('BMP3XX', 'pressure_hPa')['device_class'], 'atmospheric_pressure')
    self.assertEqual(home_assistant.describe('SCD4X', 'co2_ppm')['device_class'], 'carbon_dioxide')
    self.assertEqual(home_assistant.describe('DFRobotMultiGasCO', 'CO_concentration_ppm')['device_class'],
                     'carbon_monoxide')
    # Home Assistant's ammonia and oxygen have no class taking these units.
    self.assertNotIn('device_class', home_assistant.describe('DFRobotMultiGasNH3', 'NH3_concentration_ppm'))
    self.assertEqual(home_assistant.describe('DFRobotMultiGasO2', 'O2_concentration_percent')['unit_of_measurement'], '%')
    # The PMSA003I's particles are the same kinds as the SEN5X's, in whole numbers.
    self.assertEqual(home_assistant.describe('PM25', 'pm2.5_ug_m3'),
                     dict(name='PM2.5 (PMSA003I)', device_class='pm25', unit_of_measurement='μg/m³',
                          suggested_display_precision=0))
    self.assertEqual(home_assistant.describe('PM25', 'pm1.0_ug_m3')['device_class'], 'pm1')
    self.assertEqual(home_assistant.describe('PM25', 'pm10.0_standard_ug_m3')['device_class'], 'pm10')
    self.assertEqual(home_assistant.describe('SEN5X', 'pm2.5_ug_m3')['suggested_display_precision'], 1)

  def test_secondary_readings_start_disabled(self):
    for point, field in [('PM25', 'pm2.5_standard_ug_m3'), ('PM25', 'particles_over_0.3um_per_dL'),
                         ('DFRobotMultiGasNH3', 'NH3_uncorrected_concentration_ppm'),
                         ('DFRobotMultiGasNH3', 'temperature_C'), ('System', 'service_uptime_sec'),
                         ('SEN5X', 'voc_raw_ticks'), ('SEN6X', 'nox_raw_ticks')]:
      with self.subTest(field=field):
        self.assertIs(home_assistant.describe(point, field)['enabled_by_default'], False)
    self.assertNotIn('enabled_by_default', home_assistant.describe('SEN5X', 'pm2.5_ug_m3'))
    self.assertNotIn('enabled_by_default', home_assistant.describe('PM25', 'pm2.5_ug_m3'))

  def test_raw_gas_signals(self):
    self.assertEqual(home_assistant.describe('SEN5X', 'voc_raw_ticks'),
                     dict(name='VOC raw signal (SEN5X)', unit_of_measurement='ticks', suggested_display_precision=0,
                          entity_category='diagnostic', enabled_by_default=False))
    self.assertEqual(home_assistant.describe('SEN6X', 'nox_raw_ticks')['name'], 'NOx raw signal (SEN6X)')

  def test_a_new_reading_is_still_sent(self):
    self.assertEqual(home_assistant.describe('NEWSENSOR', 'lux'), {'name': 'lux (NEWSENSOR)'})

  def test_object_ids(self):
    self.assertEqual(home_assistant.object_id('SEN5X', 'pm2.5_ug_m3'), 'sen5x_pm2_5_ug_m3')
    self.assertEqual(home_assistant.object_id('PM25', 'pm2.5_ug_m3'), 'pm25_pm2_5_ug_m3')
    self.assertEqual(home_assistant.object_id('PM25', 'particles_over_0.3um_per_dL'), 'pm25_particles_over_0_3um_per_dl')


class NodeIdTest(unittest.TestCase):

  def test_from_the_machine_id_hashed(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as f:
      f.write('0123456789abcdef0123456789abcdef\n')
    try:
      node = home_assistant.node_id(f.name)
    finally:
      os.remove(f.name)
    self.assertRegex(node, r'^simpleaq_[0-9a-f]{12}$')
    self.assertNotIn('0123456789ab', node)

  def test_without_a_machine_id(self):
    self.assertEqual(home_assistant.node_id('/nonexistent/machine-id'), 'simpleaq')


class SettingsTest(unittest.TestCase):

  def test_off_without_a_host(self):
    self.assertIsNone(Settings.from_env({}))
    self.assertIsNone(Settings.from_env({'mqtt_host': '  ', 'mqtt_password': 'x'}))
    self.assertFalse(HomeAssistantMqtt.from_env({}).enabled)

  def test_defaults(self):
    settings = Settings.from_env({'mqtt_host': 'ha.local', 'mqtt_port': '', 'homeassistant_discovery_prefix': ''})
    self.assertEqual((settings.port, settings.tls, settings.discovery_prefix, settings.username),
                     (1883, False, 'homeassistant', ''))
    self.assertEqual(Settings.from_env({'mqtt_host': 'ha.local', 'mqtt_tls': '1'}).port, 8883)

  def test_given_values(self):
    settings = Settings.from_env({'mqtt_host': 'ha.local', 'mqtt_port': '1884', 'mqtt_username': 'u',
                                  'mqtt_password': 'p', 'mqtt_tls': '1',
                                  'homeassistant_discovery_prefix': 'ha/discovery/'})
    self.assertEqual((settings.port, settings.username, settings.password, settings.tls, settings.discovery_prefix),
                     (1884, 'u', 'p', True, 'ha/discovery'))

  def test_device_name_build_and_interval_from_the_environment(self):
    ha = HomeAssistantMqtt.from_env({'mqtt_host': 'ha.local', 'simpleaq_hostapd_name': 'SimpleAQ-1a2b',
                                     'image_name': 'SimpleAQ-test', 'simpleaq_interval': '120'})
    self.assertEqual((ha.device_name, ha.sw_version, ha.expire_after), ('SimpleAQ-1a2b', 'SimpleAQ-test', 600))


class FakeInfo(object):
  def wait_for_publish(self, timeout=None):
    pass


class FakeClient(object):
  """Records what HomeAssistantMqtt asks of paho-mqtt's client."""

  def __init__(self, client_id):
    self.client_id = client_id
    self.published = []
    self.subscribed = []
    self.calls = []
    self.fail_publish = False

  def publish(self, topic, payload=None, qos=0, retain=False):
    if self.fail_publish:
      raise OSError('broker gone')
    self.published.append((topic, payload, qos, retain))
    return FakeInfo()

  def subscribe(self, topic, qos=0):
    self.subscribed.append(topic)

  def __getattr__(self, name):
    # username_pw_set, tls_set, will_set, connect_async, loop_start and the rest.
    def record(*args, **kwargs):
      self.calls.append((name, args, kwargs))
    return record


class SUCCESS(object):
  is_failure = False


class FAILURE(object):
  is_failure = True


def make(**settings):
  settings.setdefault('host', 'ha.local')
  clients = []

  def factory(client_id):
    clients.append(FakeClient(client_id))
    return clients[-1]

  ha = HomeAssistantMqtt(Settings(**settings), node='simpleaq_abc', device_name='SimpleAQ-1a2b',
                         sw_version='SimpleAQ-test', client_factory=factory)
  return ha, clients


class ConnectFailureTest(unittest.TestCase):
  def said(self, error):
    message, details = home_assistant.connect_failure(error)
    return message % (('broker:1883',) + details)

  def test_each_reason(self):
    refused = ssl.SSLCertVerificationError(1, 'certificate verify failed')
    refused.verify_message = "Hostname mismatch, certificate is not valid for 'broker'."
    self.assertIn("its certificate wasn't accepted (Hostname mismatch, certificate is not valid for 'broker'). TLS",
                  self.said(refused))
    handshake = ssl.SSLError(1, 'wrong version number')
    handshake.reason = 'WRONG_VERSION_NUMBER'
    self.assertEqual(self.said(handshake), 'Could not connect to the MQTT broker for Home Assistant at broker:1883: '
                     'the TLS handshake failed (WRONG_VERSION_NUMBER).')
    self.assertEqual(self.said(socket.gaierror(-2, 'Name or service not known')),
                     "Could not reach the MQTT broker for Home Assistant at broker:1883: the name wasn't found.")
    self.assertEqual(self.said(TimeoutError()), 'Could not reach the MQTT broker for Home Assistant at broker:1883: no answer.')
    self.assertEqual(self.said(OSError(113, 'No route to host')),
                     'Could not reach the MQTT broker for Home Assistant at broker:1883: No route to host.')
    self.assertEqual(self.said(None), 'Could not reach the MQTT broker for Home Assistant at broker:1883.')


class PublishingTest(unittest.TestCase):

  def test_start_sets_up_the_client(self):
    ha, clients = make(username='u', password='p', tls=True)
    ha.start()
    calls = {name: (args, kwargs) for name, args, kwargs in clients[0].calls}
    self.assertEqual(calls['username_pw_set'][0], ('u', 'p'))
    self.assertIn('tls_set', calls)
    self.assertEqual(calls['will_set'], (('simpleaq/simpleaq_abc/availability', 'offline'), {'qos': 1, 'retain': True}))
    self.assertEqual(calls['connect_async'], (('ha.local', 8883), {'keepalive': 60}))
    self.assertIn('loop_start', calls)

  def test_no_credentials_or_tls_unless_set(self):
    ha, clients = make()
    ha.start()
    names = [name for name, _, _ in clients[0].calls]
    self.assertNotIn('username_pw_set', names)
    self.assertNotIn('tls_set', names)

  def test_on_connect_announces_the_device(self):
    ha, clients = make()
    ha.start()
    client = clients[0]
    ha._on_connect(client, None, None, SUCCESS())
    self.assertEqual(client.published, [('simpleaq/simpleaq_abc/availability', 'online', 1, True)])
    self.assertEqual(client.subscribed, ['homeassistant/status'])

  def test_discovery_then_state(self):
    ha, clients = make()
    ha.start()
    client = clients[0]
    ha._on_connect(client, None, None, SUCCESS())
    client.published.clear()

    ha.offer(row('SEN5X', 'pm2.5_ug_m3', 4.2))
    ha.offer(row('SEN5X', 'pm2.5_ug_m3', 5))

    config_topic, config, qos, retain = client.published[0]
    self.assertEqual((config_topic, qos, retain), ('homeassistant/sensor/simpleaq_abc/sen5x_pm2_5_ug_m3/config', 1, True))
    self.assertEqual(json.loads(config), {
        'name': 'PM2.5 (SEN5X)',
        'unique_id': 'simpleaq_abc_sen5x_pm2_5_ug_m3',
        'state_topic': 'simpleaq/simpleaq_abc/sen5x_pm2_5_ug_m3',
        'availability_topic': 'simpleaq/simpleaq_abc/availability',
        'device_class': 'pm25',
        'unit_of_measurement': 'μg/m³',
        'state_class': 'measurement',
        'suggested_display_precision': 1,
        'expire_after': 300,
        'device': {'identifiers': ['simpleaq_abc'], 'name': 'SimpleAQ-1a2b', 'manufacturer': 'SimpleAQ',
                   'model': 'Raspberry Pi', 'sw_version': 'SimpleAQ-test'},
        'origin': {'name': 'SimpleAQ', 'support_url': 'https://www.simpleaq.org', 'sw_version': 'SimpleAQ-test'},
    })
    # Announced once; each reading after that is just its value.
    self.assertEqual(client.published[1:], [
        ('simpleaq/simpleaq_abc/sen5x_pm2_5_ug_m3', '4.2', 0, False),
        ('simpleaq/simpleaq_abc/sen5x_pm2_5_ug_m3', '5.0', 0, False),
    ])

  def test_rows_that_are_not_readings_are_not_sent(self):
    ha, clients = make()
    ha.start()
    client = clients[0]
    ha._on_connect(client, None, None, SUCCESS())
    client.published.clear()
    for r in [row('SEN5X', 'serial_number', 'ABC123'), row('SEN5X', 'pm2.5_ug_m3', math.nan),
              row('SEN5X', 'pm2.5_ug_m3', math.inf), row('SEN5X', 'pm2.5_ug_m3', True),
              {'point': 'SEN5X', 'field': 'pm2.5_ug_m3', 'message': 'cable loose', 'time': 'x'},
              row('GPS', 'latitude_degrees', 42.3), row('System', 'system_time_utc', 1.7e9), {}]:
      ha.offer(r)
    self.assertEqual(client.published, [])

  def test_nothing_is_sent_or_queued_while_disconnected(self):
    ha, clients = make()
    ha.start()
    client = clients[0]
    for value in range(50):
      ha.offer(row('SEN5X', 'pm2.5_ug_m3', value))
    ha.offer(row('SCD4X', 'co2_ppm', 600))
    self.assertEqual(client.published, [])

    # Once connected, the readings seen so far are announced; their values follow with the next reading.
    ha._on_connect(client, None, None, SUCCESS())
    topics = [topic for topic, _, _, _ in client.published]
    self.assertEqual(topics, ['simpleaq/simpleaq_abc/availability',
                              'homeassistant/sensor/simpleaq_abc/sen5x_pm2_5_ug_m3/config',
                              'homeassistant/sensor/simpleaq_abc/scd4x_co2_ppm/config'])

    ha._on_disconnect(client, None, None, FAILURE())
    client.published.clear()
    ha.offer(row('SEN5X', 'pm2.5_ug_m3', 1))
    self.assertEqual(client.published, [])

  def test_home_assistant_restarting_gets_everything_announced_again(self):
    ha, clients = make()
    ha.start()
    client = clients[0]
    ha._on_connect(client, None, None, SUCCESS())
    ha.offer(row('SEN5X', 'pm2.5_ug_m3', 4.2))
    client.published.clear()

    message = mock.Mock(topic='homeassistant/status', payload=b'online')
    ha._on_message(client, None, message)
    self.assertEqual([t for t, _, _, _ in client.published],
                     ['homeassistant/sensor/simpleaq_abc/sen5x_pm2_5_ug_m3/config'])

    client.published.clear()
    ha._on_message(client, None, mock.Mock(topic='homeassistant/status', payload=b'offline'))
    self.assertEqual(client.published, [])

  def test_another_discovery_prefix(self):
    ha, clients = make(discovery_prefix='ha')
    ha.start()
    ha._on_connect(clients[0], None, None, SUCCESS())
    ha.offer(row('SEN5X', 'pm2.5_ug_m3', 4.2))
    self.assertEqual(clients[0].subscribed, ['ha/status'])
    self.assertEqual(clients[0].published[1][0], 'ha/sensor/simpleaq_abc/sen5x_pm2_5_ug_m3/config')

  def test_a_failing_client_never_reaches_the_sensors(self):
    ha, clients = make()
    ha.start()
    ha._on_connect(clients[0], None, None, SUCCESS())
    clients[0].fail_publish = True
    with self.assertLogs('home_assistant', level='WARNING') as logs:
      for value in range(5):
        ha.offer(row('SEN5X', 'pm2.5_ug_m3', value))
    self.assertEqual(len(logs.output), 1)   # not once per reading

  def test_a_broker_that_cannot_be_reached_is_logged_once(self):
    ha, clients = make(port=1884)
    ha.start()
    self.assertEqual(clients[0].on_connect_fail, ha._on_connect_fail)
    with self.assertLogs('home_assistant', level='WARNING') as logs:
      for _ in range(5):
        clients[0].on_connect_fail(clients[0], None)
    self.assertEqual(len(logs.output), 1)   # not once per try
    self.assertIn('Could not reach the MQTT broker for Home Assistant at ha.local:1884.', logs.output[0])

  def test_each_kind_of_failure_is_logged(self):
    # Fixing the address and getting the password wrong must still say so.
    ha, clients = make()
    ha.start()
    client = clients[0]
    with self.assertLogs('home_assistant', level='WARNING') as logs:
      for _ in range(3):
        client.on_connect_fail(client, None)
      for _ in range(3):
        ha._on_connect(client, None, None, FAILURE())
    self.assertEqual(len(logs.output), 2)
    self.assertIn('Could not reach the MQTT broker', logs.output[0])
    self.assertIn('The MQTT broker refused the connection', logs.output[1])

  def test_the_next_outage_is_logged_too(self):
    ha, clients = make()
    ha.start()
    client = clients[0]
    with self.assertLogs('home_assistant', level='WARNING') as logs:
      for _ in range(3):
        client.on_connect_fail(client, None)
    self.assertEqual(len(logs.output), 1)
    ha._on_connect(client, None, None, SUCCESS())
    with self.assertLogs('home_assistant', level='WARNING') as logs:
      ha._on_disconnect(client, None, None, FAILURE())
      for _ in range(3):
        client.on_connect_fail(client, None)
    self.assertEqual(len(logs.output), 2)
    self.assertIn('Lost the MQTT broker', logs.output[0])
    self.assertIn('Could not reach the MQTT broker', logs.output[1])

  def test_why_a_connection_failed_is_said(self):
    ha, clients = make(port=8883, tls=True)
    ha.start()
    client = clients[0]
    refused = ssl.SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed')
    refused.verify_message = 'self-signed certificate'
    with self.assertLogs('home_assistant', level='WARNING') as logs:
      client.last_connect_error = refused
      for _ in range(3):
        client.on_connect_fail(client, None)
      # A different kind of failure is said too, once.
      client.last_connect_error = ConnectionRefusedError(111, 'Connection refused')
      for _ in range(3):
        client.on_connect_fail(client, None)
    self.assertEqual(len(logs.output), 2)
    self.assertIn("Could not connect to the MQTT broker for Home Assistant at ha.local:8883: its certificate "
                  "wasn't accepted (self-signed certificate). TLS needs a certificate from a public authority",
                  logs.output[0])
    self.assertIn('Could not reach the MQTT broker for Home Assistant at ha.local:8883: nothing accepted the '
                  'connection on that port.', logs.output[1])

  def test_a_client_that_cannot_be_made_turns_it_off(self):
    def factory(client_id):
      raise ImportError('No module named paho')
    ha = HomeAssistantMqtt(Settings('ha.local'), node='n', client_factory=factory)
    with self.assertLogs('home_assistant', level='ERROR'):
      ha.start()
    self.assertFalse(ha.enabled)
    ha.offer(row('SEN5X', 'pm2.5_ug_m3', 4.2))
    ha.stop()

  def test_stop_says_offline(self):
    ha, clients = make()
    ha.start()
    ha._on_connect(clients[0], None, None, SUCCESS())
    ha.stop()
    self.assertEqual(clients[0].published[-1], ('simpleaq/simpleaq_abc/availability', 'offline', 1, True))
    self.assertIn('disconnect', [name for name, _, _ in clients[0].calls])
    self.assertIn('loop_stop', [name for name, _, _ in clients[0].calls])


class FakeLocalStorage(object):
  def __init__(self, fail=False):
    self.rows = []
    self.fail = fail

  def writejson(self, json_message):
    if self.fail:
      raise IOError('disk full')
    self.rows.append(json_message)

  def countrecords(self):
    return len(self.rows)


class ReportingLocalStorageTest(unittest.TestCase):

  def test_off_hands_back_the_same_storage(self):
    local = FakeLocalStorage()
    self.assertIs(HomeAssistantMqtt(None).wrap(local), local)

  def test_saves_first_then_offers(self):
    local = FakeLocalStorage()
    order = []
    ha = mock.Mock(enabled=True)
    ha.offer.side_effect = lambda r: order.append(('offered', len(local.rows)))
    storage = ReportingLocalStorage(local, ha)
    storage.writejson(row('SEN5X', 'pm2.5_ug_m3', 4.2))
    self.assertEqual(local.rows, [row('SEN5X', 'pm2.5_ug_m3', 4.2)])
    self.assertEqual(order, [('offered', 1)])
    self.assertEqual(storage.countrecords(), 1)

  def test_home_assistant_failing_does_not_lose_the_row(self):
    local = FakeLocalStorage()
    ha, clients = make()
    ha.start()
    ha._on_connect(clients[0], None, None, SUCCESS())
    clients[0].fail_publish = True
    with self.assertLogs('home_assistant', level='WARNING'):
      ha.wrap(local).writejson(row('SEN5X', 'pm2.5_ug_m3', 4.2))
    self.assertEqual(len(local.rows), 1)

  def test_a_save_error_still_reaches_the_sensor(self):
    ha, clients = make()
    ha.start()
    with self.assertRaises(IOError):
      ha.wrap(FakeLocalStorage(fail=True)).writejson(row('SEN5X', 'pm2.5_ug_m3', 4.2))


class TinyBroker(object):
  """Just enough of an MQTT 3.1.1 broker for these tests: CONNECT, PUBLISH at
  QoS 0 and 1, SUBSCRIBE, PINGREQ and DISCONNECT, and sending a message to the
  clients.  Everything received is recorded."""

  def __init__(self, port=0, tls=None):
    self.tls = tls             # an ssl.SSLContext for the server side, or None
    self.handshakes_failed = 0
    self.server = socket.socket()
    self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    self.server.bind(('127.0.0.1', port))
    self.server.listen(5)
    self.port = self.server.getsockname()[1]
    self.connects = []
    self.published = []
    self.subscribed = []
    self.clean_disconnects = 0
    self.connections = []
    self.condition = threading.Condition()
    self.closed = False
    threading.Thread(target=self._accept, daemon=True).start()

  def _accept(self):
    while not self.closed:
      try:
        connection, _ = self.server.accept()
      except OSError:
        return
      if self.tls:
        try:
          connection.settimeout(10)
          connection = self.tls.wrap_socket(connection, server_side=True)
          connection.settimeout(None)
        except (ssl.SSLError, OSError):
          self.handshakes_failed += 1
          connection.close()
          continue
      self.connections.append(connection)
      threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

  @staticmethod
  def _exactly(connection, n):
    data = b''
    while len(data) < n:
      chunk = connection.recv(n - len(data))
      if not chunk:
        raise EOFError
      data += chunk
    return data

  @staticmethod
  def _string(data, i):
    n = int.from_bytes(data[i:i + 2], 'big')
    return data[i + 2:i + 2 + n], i + 2 + n

  def _serve(self, connection):
    try:
      while True:
        first = self._exactly(connection, 1)[0]
        length, multiplier = 0, 1
        while True:
          byte = self._exactly(connection, 1)[0]
          length += (byte & 0x7f) * multiplier
          multiplier *= 128
          if not byte & 0x80:
            break
        body = self._exactly(connection, length)
        kind, flags = first >> 4, first & 0x0f

        if kind == 1:     # CONNECT
          _, i = self._string(body, 0)
          connect_flags = body[i + 1]
          i += 4
          client_id, i = self._string(body, i)
          record = {'client_id': client_id.decode()}
          if connect_flags & 0x04:
            topic, i = self._string(body, i)
            message, i = self._string(body, i)
            record['will'] = (topic.decode(), message, bool(connect_flags & 0x20))
          if connect_flags & 0x80:
            username, i = self._string(body, i)
            record['username'] = username.decode()
          if connect_flags & 0x40:
            password, i = self._string(body, i)
            record['password'] = password.decode()
          with self.condition:
            self.connects.append(record)
            self.condition.notify_all()
          connection.sendall(bytes([0x20, 2, 0, 0]))
        elif kind == 3:   # PUBLISH
          qos, retain = (flags >> 1) & 3, bool(flags & 1)
          topic, i = self._string(body, 0)
          if qos:
            packet_id = body[i:i + 2]
            i += 2
            connection.sendall(bytes([0x40, 2]) + packet_id)
          with self.condition:
            self.published.append((topic.decode(), body[i:].decode(), qos, retain))
            self.condition.notify_all()
        elif kind == 8:   # SUBSCRIBE
          packet_id, i = body[0:2], 2
          granted = []
          while i < len(body):
            topic, i = self._string(body, i)
            granted.append(body[i])
            i += 1
            with self.condition:
              self.subscribed.append(topic.decode())
              self.condition.notify_all()
          connection.sendall(bytes([0x90, 2 + len(granted)]) + packet_id + bytes(granted))
        elif kind == 12:  # PINGREQ
          connection.sendall(bytes([0xd0, 0]))
        elif kind == 14:  # DISCONNECT
          with self.condition:
            self.clean_disconnects += 1
            self.condition.notify_all()
          return
    except (EOFError, OSError):
      return
    finally:
      connection.close()

  def send(self, topic, payload):
    topic, payload = topic.encode(), payload.encode()
    body = len(topic).to_bytes(2, 'big') + topic + payload
    for connection in self.connections:
      try:
        connection.sendall(bytes([0x30, len(body)]) + body)
      except OSError:
        pass

  def wait_for(self, predicate, timeout=10):
    deadline = time.time() + timeout
    with self.condition:
      while not predicate():
        remaining = deadline - time.time()
        if remaining <= 0:
          return False
        self.condition.wait(remaining)
    return True

  def topics(self):
    return [topic for topic, _, _, _ in self.published]

  def close(self):
    self.closed = True
    for s in [self.server] + self.connections:
      try:
        s.shutdown(socket.SHUT_RDWR)
      except OSError:
        pass
      s.close()


def free_port():
  s = socket.socket()
  s.bind(('127.0.0.1', 0))
  port = s.getsockname()[1]
  s.close()
  return port


@unittest.skipUnless(HAVE_PAHO, 'paho-mqtt is not installed')
class PahoTest(unittest.TestCase):
  """The real paho-mqtt client, against TinyBroker."""

  CONFIG = 'homeassistant/sensor/simpleaq_abc/sen5x_pm2_5_ug_m3/config'
  STATE = 'simpleaq/simpleaq_abc/sen5x_pm2_5_ug_m3'
  AVAILABILITY = 'simpleaq/simpleaq_abc/availability'

  def make(self, port, **settings):
    return HomeAssistantMqtt(Settings('127.0.0.1', port=port, **settings), node='simpleaq_abc',
                             device_name='SimpleAQ-1a2b')

  def wait_until_connected(self, ha):
    deadline = time.time() + 10
    while not ha.connected and time.time() < deadline:
      time.sleep(0.02)
    self.assertTrue(ha.connected)

  def test_end_to_end(self):
    broker = TinyBroker()
    self.addCleanup(broker.close)
    with self.make(broker.port, username='simpleaq', password='broker-pass') as ha:
      self.assertTrue(broker.wait_for(lambda: self.AVAILABILITY in broker.topics()))
      self.wait_until_connected(ha)
      self.assertEqual(broker.connects[0]['will'], (self.AVAILABILITY, b'offline', True))
      self.assertEqual((broker.connects[0]['username'], broker.connects[0]['password']), ('simpleaq', 'broker-pass'))
      self.assertTrue(broker.wait_for(lambda: 'homeassistant/status' in broker.subscribed))

      ha.offer(row('SEN5X', 'pm2.5_ug_m3', 4.2))
      self.assertTrue(broker.wait_for(lambda: self.STATE in broker.topics()))
      self.assertEqual(broker.published[0], (self.AVAILABILITY, 'online', 1, True))
      config = [p for p in broker.published if p[0] == self.CONFIG]
      self.assertEqual(len(config), 1)
      self.assertEqual(config[0][2:], (1, True))
      self.assertEqual(json.loads(config[0][1])['state_topic'], self.STATE)
      self.assertEqual([p for p in broker.published if p[0] == self.STATE], [(self.STATE, '4.2', 0, False)])

      # Home Assistant restarting: everything is announced again.
      broker.send('homeassistant/status', 'online')
      self.assertTrue(broker.wait_for(lambda: broker.topics().count(self.CONFIG) == 2))

    # Leaving: offline, then a clean disconnect (so the broker doesn't send the will as well).
    self.assertTrue(broker.wait_for(lambda: broker.clean_disconnects == 1))
    self.assertEqual(broker.published[-1], (self.AVAILABILITY, 'offline', 1, True))

  def test_no_broker_never_holds_up_the_sensors(self):
    ha = self.make(free_port())   # nothing listens there
    try:
      with self.assertLogs('home_assistant', level='WARNING') as logs:
        ha.start()
        started = time.time()
        for value in range(500):
          ha.offer(row('SEN5X', 'pm2.5_ug_m3', value))
        self.assertLess(time.time() - started, 0.5)
        self.assertFalse(ha.connected)
        # paho's own thread finds nothing there, and that is logged.
        deadline = time.time() + 10
        while not logs.output and time.time() < deadline:
          time.sleep(0.05)
      self.assertIn('Could not reach the MQTT broker', logs.output[0])
    finally:
      started = time.time()
      ha.stop()
      self.assertLess(time.time() - started, 5)

  def test_the_broker_going_away_and_coming_back(self):
    broker = TinyBroker()
    port = broker.port
    with self.make(port) as ha:
      self.wait_until_connected(ha)
      ha.offer(row('SEN5X', 'pm2.5_ug_m3', 4.2))
      self.assertTrue(broker.wait_for(lambda: self.STATE in broker.topics()))

      broker.close()
      deadline = time.time() + 10
      while ha.connected and time.time() < deadline:
        time.sleep(0.02)
      self.assertFalse(ha.connected)
      started = time.time()
      for value in range(100):
        ha.offer(row('SEN5X', 'pm2.5_ug_m3', value))   # dropped, quietly and at once
      self.assertLess(time.time() - started, 0.5)

      broker = TinyBroker(port)
      self.addCleanup(broker.close)
      # paho reconnects by itself; the device is announced again, readings and all.
      self.assertTrue(broker.wait_for(lambda: self.CONFIG in broker.topics(), timeout=15))
      self.assertEqual(broker.published[0], (self.AVAILABILITY, 'online', 1, True))
      ha.offer(row('SEN5X', 'pm2.5_ug_m3', 7))
      self.assertTrue(broker.wait_for(lambda: (self.STATE, '7.0', 0, False) in broker.published))


def make_certificates(directory):
  """With the openssl command: a certificate authority, broker certificates it
  signed for 127.0.0.1 and for another name, and a self-signed one."""
  def openssl(*args):
    subprocess.run(['openssl'] + list(args), cwd=directory, check=True, capture_output=True)

  def key(name):
    openssl('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', name + '.key')

  key('ca')
  openssl('req', '-x509', '-new', '-key', 'ca.key', '-out', 'ca.pem', '-days', '2', '-subj', '/CN=SimpleAQ test CA',
          '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
          '-addext', 'subjectKeyIdentifier=hash')
  for name, alt in (('broker', 'IP:127.0.0.1'), ('other', 'DNS:broker.example')):
    key(name)
    openssl('req', '-new', '-key', name + '.key', '-out', name + '.csr', '-subj', '/CN=' + name)
    with open(os.path.join(directory, name + '.ext'), 'w') as f:
      f.write('subjectAltName=%s\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n'
              'extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n' % alt)
    openssl('x509', '-req', '-in', name + '.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key', '-CAcreateserial',
            '-out', name + '.pem', '-days', '2', '-extfile', name + '.ext')
  key('self')
  openssl('req', '-x509', '-new', '-key', 'self.key', '-out', 'self.pem', '-days', '2', '-subj', '/CN=127.0.0.1',
          '-addext', 'subjectAltName=IP:127.0.0.1')
  return directory


@unittest.skipUnless(HAVE_PAHO and shutil.which('openssl'), 'paho-mqtt or the openssl command is not installed')
class TlsTest(unittest.TestCase):
  """The real paho-mqtt client over TLS, checking the broker's certificate as on
  a device: against the certificate authorities the system trusts, which here
  are only this test's own (SSL_CERT_FILE)."""

  @classmethod
  def setUpClass(cls):
    cls.directory = tempfile.mkdtemp()
    make_certificates(cls.directory)

  @classmethod
  def tearDownClass(cls):
    shutil.rmtree(cls.directory, ignore_errors=True)

  def broker(self, name):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(os.path.join(self.directory, name + '.pem'), os.path.join(self.directory, name + '.key'))
    broker = TinyBroker(tls=context)
    self.addCleanup(broker.close)
    return broker

  def start(self, broker):
    ha = HomeAssistantMqtt(Settings('127.0.0.1', port=broker.port, tls=True), node='simpleaq_abc',
                           device_name='SimpleAQ-1a2b')
    # Python reads SSL_CERT_FILE when paho-mqtt loads the trusted certificates, in start().
    with mock.patch.dict(os.environ, {'SSL_CERT_FILE': os.path.join(self.directory, 'ca.pem'), 'SSL_CERT_DIR': ''}):
      ha.start()
    self.addCleanup(ha.stop)
    return ha

  def refusal(self, broker):
    with self.assertLogs('home_assistant', level='WARNING') as logs:
      ha = self.start(broker)
      deadline = time.time() + 10
      while not logs.output and time.time() < deadline:
        time.sleep(0.05)
    self.assertFalse(ha.connected)
    self.assertEqual(broker.connects, [])     # no MQTT at all over an untrusted connection
    return logs.output[0]

  def test_a_trusted_certificate(self):
    broker = self.broker('broker')
    ha = self.start(broker)
    self.assertTrue(broker.wait_for(lambda: 'simpleaq/simpleaq_abc/availability' in broker.topics()))
    ha.offer(row('SEN5X', 'pm2.5_ug_m3', 4.2))
    self.assertTrue(broker.wait_for(lambda: ('simpleaq/simpleaq_abc/sen5x_pm2_5_ug_m3', '4.2', 0, False)
                                    in broker.published))

  def test_a_self_signed_certificate_is_refused_and_said_so(self):
    logged = self.refusal(self.broker('self'))
    self.assertIn("its certificate wasn't accepted (self", logged)
    self.assertIn('TLS needs a certificate from a public authority', logged)

  def test_a_certificate_for_another_name_is_refused_and_said_so(self):
    logged = self.refusal(self.broker('other'))
    self.assertIn("its certificate wasn't accepted (IP address mismatch, certificate is not valid for '127.0.0.1'). TLS",
                  logged)


@unittest.skipUnless(HAVE_FLASK, 'Flask and the settings page libraries are not installed')
class SettingsPageTest(unittest.TestCase):

  def setUp(self):
    self.directory = tempfile.TemporaryDirectory()
    self.addCleanup(self.directory.cleanup)
    self.env_file = os.path.join(self.directory.name, 'environment')
    with open(self.env_file, 'w') as f:
      f.write("mqtt_host='ha.local'\nmqtt_username='simpleaq'\nmqtt_password='broker-pass-123'\n")
    environment = {
        'env_file': self.env_file,
        'sqlite_db_path': os.path.join(self.directory.name, 'data', 'simpleaq.db'),
        'reboot_status_file': os.path.join(self.directory.name, 'reboot'),
        'mqtt_host': 'ha.local',
        'mqtt_username': 'simpleaq',
        'mqtt_password': 'broker-pass-123',
    }
    for patcher in [mock.patch.dict(os.environ, environment),
                    mock.patch.object(hostap_config, 'get_wifi_field', return_value=''),
                    mock.patch.object(hostap_config, 'get_mac', return_value='00:00:00:00:00:00'),
                    mock.patch.object(hostap_config.os, 'system', return_value=0)]:
      patcher.start()
      self.addCleanup(patcher.stop)
    self.client = hostap_config.app.test_client()

  def stored(self):
    import dotenv
    return dotenv.dotenv_values(self.env_file)

  def test_the_page_never_shows_the_password(self):
    page = self.client.get('/').get_data(as_text=True)
    self.assertNotIn('broker-pass-123', page)
    self.assertIn('Saved. Type a new one to change it.', page)
    self.assertIn('value="ha.local"', page)
    self.assertIn('value="simpleaq"', page)

  def test_an_empty_password_field_keeps_the_password(self):
    response = self.client.get('/update/', query_string={
        'mqtt_host': 'ha.local', 'mqtt_port': '', 'mqtt_username': 'simpleaq', 'mqtt_password': '',
        'mqtt_tls': '0', 'homeassistant_discovery_prefix': 'homeassistant'})
    self.assertEqual(response.status_code, 200)
    self.assertEqual(self.stored()['mqtt_password'], 'broker-pass-123')
    self.assertEqual(self.stored()['mqtt_tls'], '0')

  def test_a_new_password_replaces_it(self):
    # The settings page's form posts.
    self.client.post('/update/', data={'mqtt_username': 'simpleaq', 'mqtt_password': 'new-pass-456'})
    self.assertEqual(self.stored()['mqtt_password'], 'new-pass-456')

  def test_clearing_the_user_name_clears_the_password(self):
    self.client.get('/update/', query_string={'mqtt_username': '', 'mqtt_password': ''})
    self.assertEqual(self.stored()['mqtt_password'], '')

  def test_setup_requests_without_these_fields_leave_them_alone(self):
    # What the app and the website's guided setup send.
    self.client.get('/update/', query_string={'local_wifi_network': 'Home', 'local_wifi_password': 'pw123456',
                                              'original_local_wifi_network': 'Home',
                                              'original_local_wifi_password': 'pw123456'})
    stored = self.stored()
    self.assertEqual((stored['mqtt_host'], stored['mqtt_username'], stored['mqtt_password']),
                     ('ha.local', 'simpleaq', 'broker-pass-123'))

  def test_bad_values_are_refused(self):
    response = self.client.get('/update/', query_string={'mqtt_password': "it's"})
    self.assertEqual(response.status_code, 400)
    self.assertEqual(self.stored()['mqtt_password'], 'broker-pass-123')


if __name__ == '__main__':
  unittest.main()
