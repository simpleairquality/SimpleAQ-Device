"""Reports readings to Home Assistant over MQTT, as well as to SimpleAQ or InfluxDB.

It is off unless mqtt_host is set in the environment file.  When on, every
reading a sensor takes is also published to the MQTT broker Home Assistant
uses (for example its Mosquitto add-on), with Home Assistant's MQTT discovery,
so the device and its sensors appear in Home Assistant without any
configuration there.

This runs beside the usual upload and never in its way: readings are saved to
the local backlog and uploaded exactly as before, publishing happens on
paho-mqtt's own thread, and nothing is queued while the broker can't be
reached.  Home Assistant gets the current readings only; the backlog of an
outage is not replayed to it.

Topics, with <node> standing for this device's id (see node_id()):
  <prefix>/sensor/<node>/<object>/config   discovery, retained (prefix: homeassistant)
  simpleaq/<node>/<object>                 each reading's value, as a number
  simpleaq/<node>/availability             online / offline, retained; offline is
                                           also the last will

Settings (environment file):
  mqtt_host                        broker host name or address; empty = off
  mqtt_port                        default 1883, or 8883 with TLS
  mqtt_username, mqtt_password     optional
  mqtt_tls                         1 to connect with TLS, checked against the
                                   system's certificate authorities, so the
                                   broker needs a certificate from a public
                                   authority for the name in mqtt_host
  homeassistant_discovery_prefix   default homeassistant

Apart from paho-mqtt, which is imported only when this is on, only the
standard library is used, so it can be tested on any computer:
python3 -m unittest test_home_assistant
"""

import hashlib
import json
import logging
import math
import os
import re
import socket
import ssl
import threading

logger = logging.getLogger(__name__)

DEFAULT_DISCOVERY_PREFIX = 'homeassistant'
STATE_BASE = 'simpleaq'

UG_M3 = 'μg/m³'   # as Home Assistant writes it, with a Greek mu
MICRO = 'μm'

# Readings Home Assistant gets nothing useful from: position, which is
# personal and not a sensor, and the clock.
SKIPPED_POINTS = {'GPS'}
SKIPPED_FIELDS = {'system_time_utc', 'timestamp_utc', 'last_known_gps_reading',
                  'latitude_degrees', 'longitude_degrees', 'altitude_m', 'altitude_meters'}

# How each sensor is named in Home Assistant, after the quantity: "PM2.5 (SEN5X)".
SOURCE_LABELS = {
    'PM25': 'PMSA003I',
    'PCBArtistsDecibel': 'sound meter',
}

# SEN5X / SEN6X particle fields: pm1.0_ug_m3 and so on.
SENSIRION_PM = {
    'pm1.0': ('PM1', 'pm1'),
    'pm2.5': ('PM2.5', 'pm25'),
    'pm4.0': ('PM4', None),
    'pm10.0': ('PM10', 'pm10'),
}

# The PMSA003I's names (Adafruit's): pm10 is PM1.0, pm100 is PM10.
PLANTOWER_PM = {
    'pm10': ('PM1', 'pm1'),
    'pm25': ('PM2.5', 'pm25'),
    'pm100': ('PM10', 'pm10'),
}


def _label(point):
  return SOURCE_LABELS.get(point, point)


def describe(point, field):
  """How the reading `field` of sensor `point` appears in Home Assistant: a dict
  with its name and, where they apply, device_class, unit_of_measurement,
  suggested_display_precision, entity_category and enabled_by_default.  None
  for readings that are not sent.
  """
  if point in SKIPPED_POINTS or field in SKIPPED_FIELDS:
    return None

  source = _label(point)
  gas_probe = point.startswith('DFRobotMultiGas')

  if field == 'temperature_C':
    if gas_probe:
      # The probe's own thermistor, used to correct its reading; not the room's.
      return dict(name='{} probe temperature'.format(point[len('DFRobotMultiGas'):]),
                  device_class='temperature', unit_of_measurement='°C',
                  suggested_display_precision=1, entity_category='diagnostic',
                  enabled_by_default=False)
    return dict(name='Temperature ({})'.format(source), device_class='temperature',
                unit_of_measurement='°C', suggested_display_precision=1)

  if field == 'relative_humidity_pct':
    return dict(name='Humidity ({})'.format(source), device_class='humidity',
                unit_of_measurement='%', suggested_display_precision=0)

  if field == 'pressure_hPa':
    return dict(name='Pressure ({})'.format(source), device_class='atmospheric_pressure',
                unit_of_measurement='hPa', suggested_display_precision=1)

  match = re.fullmatch(r'(pm[0-9.]+)_ug_m3', field)
  if match and match.group(1) in SENSIRION_PM:
    name, device_class = SENSIRION_PM[match.group(1)]
    description = dict(name='{} ({})'.format(name, source), unit_of_measurement=UG_M3,
                       suggested_display_precision=1)
    if device_class:
      description['device_class'] = device_class
    return description

  match = re.fullmatch(r'(pm10|pm25|pm100) (env|standard) ug per m3', field)
  if match:
    name, device_class = PLANTOWER_PM[match.group(1)]
    if match.group(2) == 'env':
      return dict(name='{} ({})'.format(name, source), device_class=device_class,
                  unit_of_measurement=UG_M3, suggested_display_precision=0)
    return dict(name='{} standard ({})'.format(name, source), device_class=device_class,
                unit_of_measurement=UG_M3, suggested_display_precision=0,
                enabled_by_default=False)

  match = re.fullmatch(r'particles ([0-9]+)um per dL', field)
  if match:
    size = int(match.group(1)) / 10
    return dict(name='Particles over {:g} {} ({})'.format(size, MICRO, source),
                unit_of_measurement='per 0.1 L', suggested_display_precision=0,
                enabled_by_default=False)

  if field == 'voc_index':
    return dict(name='VOC index ({})'.format(source), suggested_display_precision=0)

  if field == 'nox_index':
    return dict(name='NOx index ({})'.format(source), suggested_display_precision=0)
  if field in ('voc_raw_ticks', 'nox_raw_ticks'):
    # The raw signals behind the indices, kept for absolute estimates later
    # (SimpleAQ-Frontend#374); of no use on their own in Home Assistant.
    return dict(name='{} raw signal ({})'.format('VOC' if field.startswith('voc') else 'NOx', source),
                unit_of_measurement='ticks', suggested_display_precision=0,
                entity_category='diagnostic', enabled_by_default=False)

  if field == 'co2_ppm':
    return dict(name='CO2 ({})'.format(source), device_class='carbon_dioxide',
                unit_of_measurement='ppm', suggested_display_precision=0)

  if field == 'voc_ohms':
    return dict(name='Gas resistance ({})'.format(source), unit_of_measurement='Ω',
                suggested_display_precision=0)

  if field == 'sound_level_dB':
    return dict(name='Sound level', device_class='sound_pressure', unit_of_measurement='dB',
                suggested_display_precision=1)

  match = re.fullmatch(r'([A-Za-z0-9]+)_(uncorrected_)?concentration_(ppm|percent)', field)
  if match:
    gas, uncorrected, units = match.groups()
    description = dict(name=gas + (' (uncorrected)' if uncorrected else ''),
                       unit_of_measurement='ppm' if units == 'ppm' else '%',
                       suggested_display_precision=2)
    # Home Assistant takes ppm only for carbon monoxide among these gases.
    if gas == 'CO' and units == 'ppm':
      description['device_class'] = 'carbon_monoxide'
    if uncorrected:
      description['enabled_by_default'] = False
    return description

  if point == 'System' and field == 'device_uptime_sec':
    return dict(name='Uptime', device_class='duration', unit_of_measurement='s',
                suggested_display_precision=0, entity_category='diagnostic')

  if point == 'System' and field == 'service_uptime_sec':
    return dict(name='Service uptime', device_class='duration', unit_of_measurement='s',
                suggested_display_precision=0, entity_category='diagnostic',
                enabled_by_default=False)

  # A reading added since: sent plainly, so it shows up without a change here.
  return dict(name='{} ({})'.format(field, source))


def object_id(point, field):
  """The part of the topics and ids that names one reading: sen5x_pm2_5_ug_m3."""
  return re.sub(r'[^a-z0-9]+', '_', '{}_{}'.format(point, field).lower()).strip('_')


def node_id(machine_id_path='/etc/machine-id'):
  """This device's id in Home Assistant: stable for as long as the card isn't
  reflashed, and not the SimpleAQ device id, so pairing the device again
  doesn't make a new device in Home Assistant.  The machine id is hashed
  rather than shown, as it is meant to stay on the device.
  """
  try:
    with open(machine_id_path) as f:
      machine_id = f.read().strip()
  except OSError:
    machine_id = ''
  if not machine_id:
    return 'simpleaq'
  return 'simpleaq_' + hashlib.sha256(machine_id.encode()).hexdigest()[:12]


def numeric_value(row):
  """The reading in a backlog row as a float, or None if it has none: rows of
  text (firmware versions, models), errors, and values that aren't finite."""
  value = row.get('value')
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return None
  value = float(value)
  if not math.isfinite(value):
    return None
  return value


class Settings(object):
  def __init__(self, host, port=None, username='', password='', tls=False,
               discovery_prefix=DEFAULT_DISCOVERY_PREFIX):
    self.host = host
    self.tls = tls
    self.port = port or (8883 if tls else 1883)
    self.username = username or ''
    self.password = password or ''
    self.discovery_prefix = (discovery_prefix or DEFAULT_DISCOVERY_PREFIX).strip('/')

  @classmethod
  def from_env(cls, env=None):
    """The settings in `env` (default: the process environment), or None when
    mqtt_host is empty, which means Home Assistant reporting is off."""
    env = os.environ if env is None else env
    host = (env.get('mqtt_host') or '').strip()
    if not host:
      return None
    port = (env.get('mqtt_port') or '').strip()
    return cls(host=host,
               port=int(port) if port.isdigit() else None,
               username=env.get('mqtt_username') or '',
               password=env.get('mqtt_password') or '',
               tls=(env.get('mqtt_tls') or '0').strip() == '1',
               discovery_prefix=(env.get('homeassistant_discovery_prefix') or '').strip())


def _paho_client(client_id):
  import paho.mqtt.client as mqtt

  class Client(mqtt.Client):
    # paho-mqtt calls on_connect_fail without saying why the connection failed:
    # keep the reason, so the log can say "its certificate wasn't accepted"
    # rather than "could not reach" a broker that answered.
    last_connect_error = None

    def reconnect(self):
      try:
        result = super().reconnect()
      except OSError as error:
        self.last_connect_error = error
        raise
      self.last_connect_error = None
      return result

  return Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                client_id=client_id, protocol=mqtt.MQTTv311)


CERTIFICATE_REFUSED = ("Could not connect to the MQTT broker for Home Assistant at %s: its certificate "
                       "wasn't accepted (%s). TLS needs a certificate from a public authority, such as "
                       "Let's Encrypt, issued for the broker's name; a self-signed one won't do. On your "
                       "own network, plain MQTT (TLS off) works instead.")
HANDSHAKE_FAILED = 'Could not connect to the MQTT broker for Home Assistant at %s: the TLS handshake failed (%s).'
UNREACHABLE = 'Could not reach the MQTT broker for Home Assistant at %s%s.'


def connect_failure(error):
  """The log message for a connection attempt that failed with `error` (an
  OSError from paho-mqtt's connect, or None when unknown), and its arguments
  after the broker's address.  Each message is its own kind of failure."""
  if isinstance(error, ssl.SSLCertVerificationError):
    return CERTIFICATE_REFUSED, ((error.verify_message or 'not trusted').rstrip('.'),)
  if isinstance(error, ssl.SSLError):
    return HANDSHAKE_FAILED, (error.reason or str(error),)
  if isinstance(error, socket.gaierror):
    return UNREACHABLE, (": the name wasn't found",)
  if isinstance(error, ConnectionRefusedError):
    return UNREACHABLE, (': nothing accepted the connection on that port',)
  if isinstance(error, (socket.timeout, TimeoutError)):
    return UNREACHABLE, (': no answer',)
  if isinstance(error, OSError) and error.strerror:
    return UNREACHABLE, (': ' + error.strerror,)
  return UNREACHABLE, ('',)


class HomeAssistantMqtt(object):
  """Publishes readings to Home Assistant.  Use as a context manager around the
  sensors' lifetime, and give the sensors wrap(local_storage) in place of the
  local storage.  When off (settings None), it does nothing at all.
  """

  def __init__(self, settings, node=None, device_name=None, sw_version=None,
               interval_sec=60, client_factory=_paho_client):
    self.settings = settings
    self.node = node or node_id()
    self.device_name = device_name or 'SimpleAQ'
    self.sw_version = sw_version
    # A reading Home Assistant hasn't heard of in five intervals shows as unavailable.
    self.expire_after = max(5 * int(interval_sec or 60), 300)
    self.client_factory = client_factory
    self.client = None
    self.address = None         # host:port, for the log
    self.connected = False
    self.configs = {}           # object id -> (topic, payload), every reading seen
    self.lock = threading.Lock()
    self.failures_logged = {}   # log message -> times it happened since connecting

  @classmethod
  def from_env(cls, env=None):
    """Never raises: a mistake in the settings turns Home Assistant reporting
    off, with a log line, rather than stop the device recording."""
    env = os.environ if env is None else env
    try:
      settings = Settings.from_env(env)
      interval = (env.get('simpleaq_interval') or '60').strip()
      return cls(settings,
                 device_name=(env.get('simpleaq_hostapd_name') or '').strip() or None,
                 sw_version=(env.get('image_name') or '').strip() or None,
                 interval_sec=int(interval) if interval.isdigit() else 60)
    except Exception as err:
      logger.error('Home Assistant reporting is off: its settings could not be read: %s', err)
      return cls(None)

  @property
  def enabled(self):
    return self.settings is not None

  @property
  def availability_topic(self):
    return '{}/{}/availability'.format(STATE_BASE, self.node)

  @property
  def status_topic(self):
    return '{}/status'.format(self.settings.discovery_prefix)

  def state_topic(self, object_name):
    return '{}/{}/{}'.format(STATE_BASE, self.node, object_name)

  def config_topic(self, object_name):
    return '{}/sensor/{}/{}/config'.format(self.settings.discovery_prefix, self.node, object_name)

  def discovery(self, point, field):
    """The discovery topic and payload for a reading, or None if it isn't sent."""
    description = describe(point, field)
    if description is None:
      return None
    name = object_id(point, field)
    payload = dict(description)
    payload.update({
        'unique_id': '{}_{}'.format(self.node, name),
        'state_topic': self.state_topic(name),
        'availability_topic': self.availability_topic,
        'state_class': 'measurement',
        'expire_after': self.expire_after,
        'device': self.device(),
        'origin': self.origin(),
    })
    return self.config_topic(name), json.dumps(payload, sort_keys=True)

  def origin(self):
    origin = {'name': 'SimpleAQ', 'support_url': 'https://www.simpleaq.org'}
    if self.sw_version:
      origin['sw_version'] = self.sw_version
    return origin

  def device(self):
    device = {
        'identifiers': [self.node],
        'name': self.device_name,
        'manufacturer': 'SimpleAQ',
        'model': 'Raspberry Pi',
    }
    if self.sw_version:
      device['sw_version'] = self.sw_version
    return device

  # Reporting readings.

  def wrap(self, local_storage):
    """Local storage to give the sensors: it is local_storage, and each reading
    written to it is also offered to Home Assistant."""
    if not self.enabled:
      return local_storage
    return ReportingLocalStorage(local_storage, self)

  def offer(self, row):
    """Publishes a reading the sensors just saved.  Never raises and never
    waits on the network; a reading that can't be sent now is dropped."""
    if not self.enabled:
      return
    try:
      value = numeric_value(row)
      point, field = row.get('point'), row.get('field')
      if value is None or not point or not field:
        return
      name = object_id(point, field)
      with self.lock:
        config = self.configs.get(name)
        new = config is None
        if new:
          config = self.discovery(point, field)
          if config is None:
            return
          self.configs[name] = config
        connected = self.connected
      if not connected:
        return
      if new:
        self._publish(*config, qos=1, retain=True)
      self._publish(self.state_topic(name), json.dumps(value))
    except Exception as err:
      self._log_failure('Could not publish a reading to Home Assistant: %s', err)

  def _publish(self, topic, payload, qos=0, retain=False):
    self.client.publish(topic, payload, qos=qos, retain=retain)

  def _log_failure(self, message, *args):
    # Each kind of failure once, and again every 1000 times, so a broker that is
    # down doesn't fill the log.  Counted by kind, so a wrong password still
    # shows after "could not reach"; connecting starts the counts again, so the
    # next outage shows too.
    count = self.failures_logged.get(message, 0)
    if count % 1000 == 0:
      logger.warning(message, *args)
    self.failures_logged[message] = count + 1

  # The connection.  paho-mqtt connects, and reconnects, on its own thread.

  def _on_connect(self, client, userdata, flags, reason_code, properties=None):
    if getattr(reason_code, 'is_failure', False):
      self._log_failure('The MQTT broker refused the connection: %s', reason_code)
      return
    logger.info('Connected to the MQTT broker for Home Assistant.')
    with self.lock:
      self.connected = True
      self.failures_logged = {}
      configs = list(self.configs.values())
    client.publish(self.availability_topic, 'online', qos=1, retain=True)
    client.subscribe(self.status_topic, qos=1)
    for topic, payload in configs:
      client.publish(topic, payload, qos=1, retain=True)

  def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
    with self.lock:
      self.connected = False
    if getattr(reason_code, 'is_failure', False):
      self._log_failure('Lost the MQTT broker for Home Assistant: %s', reason_code)

  def _on_connect_fail(self, client, userdata):
    # No connection at all (a wrong address, the broker down, no route, or with
    # TLS a certificate that isn't trusted): paho calls this, not on_connect,
    # each time it tries.  Its reason is what our client kept (see _paho_client).
    error = getattr(client, 'last_connect_error', None)
    message, details = connect_failure(error if isinstance(error, OSError) else None)
    self._log_failure(message, self.address, *details)

  def _on_message(self, client, userdata, message):
    # Home Assistant says "online" here when it starts: announce everything again,
    # in case its broker didn't keep the retained discovery messages.
    if message.topic == self.status_topic and message.payload == b'online':
      with self.lock:
        configs = list(self.configs.values())
      for topic, payload in configs:
        client.publish(topic, payload, qos=1, retain=True)

  def start(self):
    if not self.enabled:
      return
    try:
      client = self.client_factory(self.node)
      if self.settings.username:
        client.username_pw_set(self.settings.username, self.settings.password or None)
      if self.settings.tls:
        client.tls_set()
      client.will_set(self.availability_topic, 'offline', qos=1, retain=True)
      client.reconnect_delay_set(min_delay=1, max_delay=120)
      client.max_queued_messages_set(100)
      self.address = '%s:%s' % (self.settings.host, self.settings.port)
      client.on_connect = self._on_connect
      client.on_connect_fail = self._on_connect_fail
      client.on_disconnect = self._on_disconnect
      client.on_message = self._on_message
      client.connect_async(self.settings.host, self.settings.port, keepalive=60)
      client.loop_start()
      self.client = client
      logger.info('Reporting to Home Assistant through the MQTT broker at %s:%s.',
                  self.settings.host, self.settings.port)
    except Exception as err:
      logger.error('Home Assistant reporting is off: %s', err)
      self.settings = None

  def stop(self):
    if self.client is None:
      return
    # Say goodbye if there's a connection to say it on; the last will covers the rest.
    try:
      if self.connected:
        info = self.client.publish(self.availability_topic, 'offline', qos=1, retain=True)
        info.wait_for_publish(timeout=2)
    except Exception as err:
      logger.warning('Could not tell Home Assistant this device is going offline: %s', err)
    try:
      self.client.disconnect()
    except Exception:
      pass
    try:
      self.client.loop_stop()
    except Exception as err:
      logger.warning('Error leaving the MQTT broker: %s', err)
    self.client = None
    self.connected = False

  def __enter__(self):
    self.start()
    return self

  def __exit__(self, exception_type, exception_value, traceback):
    self.stop()


class ReportingLocalStorage(object):
  """Local storage that also offers each reading to Home Assistant.  The row is
  saved first, as before, and an error saving it reaches the sensor as before;
  Home Assistant can't cause one."""

  def __init__(self, local_storage, home_assistant):
    self._local_storage = local_storage
    self._home_assistant = home_assistant

  def writejson(self, json_message):
    self._local_storage.writejson(json_message)
    self._home_assistant.offer(json_message)

  def __getattr__(self, name):
    return getattr(self._local_storage, name)
