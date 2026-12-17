#!/usr/bin/env python3
"""Bluetooth setup for SimpleAQ Raspberry Pi devices.

Offers the Bluetooth service SimpleAQ's ESP32 devices offer (see
docs/ble_setup.md), so www.simpleaq.org's guided setup and the SimpleAQ app can
set up either kind of device the same way.  It is an ordinary BlueZ GATT
server: the service and its characteristics are D-Bus objects registered with
bluetoothd, and the device advertises the service under the name of its setup
wifi.

The settings arrive in one sealed message, encrypted by the sender with a key
agreed with this device (ble_seal.py), so the wifi password and token can't be
overheard.  There is no Bluetooth pairing: pairing leaves keys on both sides,
and once one side loses its key (a phone told to forget the device, a device
that was reflashed) phones ask to pair again or fail outright.  So this device
forgets any pairing it has and doesn't let new ones be stored.  bluetoothd is
set up for this in the image (custom_pigen/.../03-run.sh): a private address,
so that phones holding a pairing from older firmware don't recognise the
device and try its old key, and no Enhanced ATT, whose channels would make
bluetoothd ask phones to pair.

What happens to the settings is decided in ble_setup_session.py and done in
pi_setup_system.py.

Run as root by simpleaq_ble.service.
"""

import logging
import sys
import threading

import dbus
import dbus.exceptions
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

import ble_seal
import ble_setup_session as session
import pi_setup_system

BLUEZ = 'org.bluez'
ADAPTER = 'org.bluez.Adapter1'
DEVICE = 'org.bluez.Device1'
GATT_MANAGER = 'org.bluez.GattManager1'
ADVERTISING_MANAGER = 'org.bluez.LEAdvertisingManager1'
GATT_SERVICE = 'org.bluez.GattService1'
GATT_CHARACTERISTIC = 'org.bluez.GattCharacteristic1'
ADVERTISEMENT = 'org.bluez.LEAdvertisement1'
OBJECT_MANAGER = 'org.freedesktop.DBus.ObjectManager'
PROPERTIES = 'org.freedesktop.DBus.Properties'

UUID_SUFFIX = '-fb4b-4746-b2b0-93f0e61122c6'
SERVICE_UUID = 'b4250400' + UUID_SUFFIX
DEVICE_ID_UUID = 'b4250404' + UUID_SUFFIX
STATUS_UUID = 'b4250405' + UUID_SUFFIX
PROVISIONED_UUID = 'b4250406' + UUID_SUFFIX
INFO_UUID = 'b4250407' + UUID_SUFFIX
KEY_UUID = 'b4250409' + UUID_SUFFIX
SEALED_UUID = 'b425040a' + UUID_SUFFIX

APP_PATH = '/org/simpleaq/setup'

log = logging.getLogger('simpleaq-ble')


class Failed(dbus.exceptions.DBusException):
  _dbus_error_name = 'org.bluez.Error.Failed'


class InProgress(dbus.exceptions.DBusException):
  _dbus_error_name = 'org.bluez.Error.InProgress'


class InvalidValueLength(dbus.exceptions.DBusException):
  _dbus_error_name = 'org.bluez.Error.InvalidValueLength'


class InvalidArgs(dbus.exceptions.DBusException):
  _dbus_error_name = 'org.freedesktop.DBus.Error.InvalidArgs'


def _offset(options):
  return int(options.get('offset', 0))


class Application(dbus.service.Object):
  """The object tree bluetoothd reads the service from."""

  def __init__(self, bus):
    self.services = []
    super().__init__(bus, APP_PATH)

  def get_path(self):
    return dbus.ObjectPath(APP_PATH)

  @dbus.service.method(OBJECT_MANAGER, out_signature='a{oa{sa{sv}}}')
  def GetManagedObjects(self):
    objects = {}
    for service in self.services:
      objects[service.get_path()] = service.get_properties()
      for characteristic in service.characteristics:
        objects[characteristic.get_path()] = characteristic.get_properties()
    return objects


class Service(dbus.service.Object):

  def __init__(self, bus, uuid):
    self.path = APP_PATH + '/service0'
    self.uuid = uuid
    self.characteristics = []
    super().__init__(bus, self.path)

  def get_path(self):
    return dbus.ObjectPath(self.path)

  def get_properties(self):
    return {GATT_SERVICE: {
        'UUID': self.uuid,
        'Primary': True,
        'Characteristics': dbus.Array([c.get_path() for c in self.characteristics], signature='o'),
    }}

  @dbus.service.method(PROPERTIES, in_signature='s', out_signature='a{sv}')
  def GetAll(self, interface):
    if interface != GATT_SERVICE:
      raise InvalidArgs()
    return self.get_properties()[GATT_SERVICE]


class Characteristic(dbus.service.Object):
  """One characteristic.  `read()` returns bytes; `write(data, offset)` takes
  them.  Either may be None.  With `notify`, a subscriber is sent the value
  each time `changed()` is called.

  Nothing needs an encrypted link, so nothing makes a phone or computer pair:
  the one value that needs protecting arrives sealed."""

  def __init__(self, bus, service, uuid, read=None, write=None, notify=False):
    self.path = '{}/char{}'.format(service.path, len(service.characteristics))
    self.service = service
    self.uuid = uuid
    self.read = read
    self.write = write
    self.notifying = False
    self.flags = ((['read'] if read else []) +
                  (['write', 'write-without-response'] if write else []) +
                  (['notify'] if notify else []))
    super().__init__(bus, self.path)
    service.characteristics.append(self)

  def get_path(self):
    return dbus.ObjectPath(self.path)

  def get_properties(self):
    return {GATT_CHARACTERISTIC: {
        'Service': self.service.get_path(),
        'UUID': self.uuid,
        'Flags': dbus.Array(self.flags, signature='s'),
    }}

  @dbus.service.method(PROPERTIES, in_signature='s', out_signature='a{sv}')
  def GetAll(self, interface):
    if interface != GATT_CHARACTERISTIC:
      raise InvalidArgs()
    return self.get_properties()[GATT_CHARACTERISTIC]

  @dbus.service.method(GATT_CHARACTERISTIC, in_signature='a{sv}', out_signature='ay')
  def ReadValue(self, options):
    if not self.read:
      raise Failed('not readable')
    try:
      value = self.read()
    except Exception as error:
      log.warning('Reading %s failed: %r', self.uuid, error)
      raise Failed('could not read')
    return dbus.Array([dbus.Byte(b) for b in value[_offset(options):]], signature='y')

  @dbus.service.method(GATT_CHARACTERISTIC, in_signature='aya{sv}')
  def WriteValue(self, value, options):
    if not self.write:
      raise Failed('not writable')
    try:
      self.write(bytes(value), _offset(options))
    except session.Busy:
      raise InProgress('an attempt is under way')
    except ValueError:
      raise InvalidValueLength()

  @dbus.service.method(GATT_CHARACTERISTIC)
  def StartNotify(self):
    if 'notify' not in self.flags:
      raise Failed('cannot notify')
    self.notifying = True
    self.changed()

  @dbus.service.method(GATT_CHARACTERISTIC)
  def StopNotify(self):
    self.notifying = False

  @dbus.service.signal(PROPERTIES, signature='sa{sv}as')
  def PropertiesChanged(self, interface, changed, invalidated):
    pass

  def changed(self):
    """Send the current value to a subscriber.  Call on the main loop."""
    if self.notifying:
      value = dbus.Array([dbus.Byte(b) for b in self.read()], signature='y')
      self.PropertiesChanged(GATT_CHARACTERISTIC, {'Value': value}, dbus.Array([], signature='s'))
    return False   # for GLib.idle_add: do not call again


class Advertisement(dbus.service.Object):

  PATH = APP_PATH + '/advertisement0'

  def __init__(self, bus, name, include_name=True):
    self.name = name
    self.include_name = include_name
    super().__init__(bus, self.PATH)

  def get_path(self):
    return dbus.ObjectPath(self.PATH)

  def get_properties(self):
    properties = {
        'Type': 'peripheral',
        'ServiceUUIDs': dbus.Array([SERVICE_UUID], signature='s'),
        'Discoverable': dbus.Boolean(True),
    }
    if self.include_name:
      properties['LocalName'] = dbus.String(self.name)
    return {ADVERTISEMENT: properties}

  @dbus.service.method(PROPERTIES, in_signature='s', out_signature='a{sv}')
  def GetAll(self, interface):
    if interface != ADVERTISEMENT:
      raise InvalidArgs()
    return self.get_properties()[ADVERTISEMENT]

  @dbus.service.method(ADVERTISEMENT, in_signature='', out_signature='')
  def Release(self):
    log.info('bluetoothd released the advertisement')


def find_adapter(bus):
  manager = dbus.Interface(bus.get_object(BLUEZ, '/'), OBJECT_MANAGER)
  for path, interfaces in manager.GetManagedObjects().items():
    if GATT_MANAGER in interfaces and ADVERTISING_MANAGER in interfaces:
      return path
  return None


def build(bus, setup, keys):
  """The application object tree for a SetupSession, with `keys` the
  ble_seal.KeyPair whose public key is offered."""
  system = setup.system
  app = Application(bus)
  service = Service(bus, SERVICE_UUID)
  app.services.append(service)

  Characteristic(bus, service, DEVICE_ID_UUID, read=lambda: system.current().device_id.encode('utf-8'))
  status = Characteristic(bus, service, STATUS_UUID, read=lambda: setup.read_status().encode('utf-8'),
                          notify=True)
  setup.on_status = lambda value: GLib.idle_add(status.changed)
  Characteristic(bus, service, PROVISIONED_UUID,
                 read=lambda: b'1' if system.current().provisioned else b'0')
  Characteristic(bus, service, INFO_UUID, read=lambda: pi_setup_system.info_json(system).encode('utf-8'))
  Characteristic(bus, service, KEY_UUID, read=keys.public_key)
  Characteristic(bus, service, SEALED_UUID, write=setup.write_sealed)
  return app


def forget_pairings(bus, adapter_path):
  """Removes every device this adapter has a pairing with."""
  manager = dbus.Interface(bus.get_object(BLUEZ, '/'), OBJECT_MANAGER)
  adapter = dbus.Interface(bus.get_object(BLUEZ, adapter_path), ADAPTER)
  for path, interfaces in manager.GetManagedObjects().items():
    device = interfaces.get(DEVICE)
    if device and str(device.get('Adapter')) == adapter_path and (device.get('Paired') or device.get('Bonded')):
      log.info('Forgetting a pairing from before')
      adapter.RemoveDevice(path)


def main():
  logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s', stream=sys.stdout)
  dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
  bus = dbus.SystemBus()
  loop = GLib.MainLoop()

  adapter_path = find_adapter(bus)
  if not adapter_path:
    log.error('No Bluetooth adapter that can advertise and serve GATT.')
    return 1

  system = pi_setup_system.PiSystem(pi_setup_system.env_file())
  name = system.setup_wifi_name()

  adapter = dbus.Interface(bus.get_object(BLUEZ, adapter_path), PROPERTIES)
  adapter.Set(ADAPTER, 'Powered', dbus.Boolean(True))
  adapter.Set(ADAPTER, 'Alias', dbus.String(name))
  # No pairings: not pairable (the kernel then refuses a pairing that would be
  # stored, which is every phone's), and none kept from older firmware, whose
  # setup needed them.  A device with a stored key would otherwise ask every
  # phone that connects to encrypt, and hold back its replies until it does.
  adapter.Set(ADAPTER, 'Pairable', dbus.Boolean(False))
  forget_pairings(bus, adapter_path)

  keys = ble_seal.KeyPair()
  setup = session.SetupSession(
      system,
      call_later=lambda seconds, function: GLib.timeout_add(int(seconds * 1000), function),
      run_in_background=lambda function: threading.Thread(target=function, daemon=True).start(),
      log=log.info,
      opener=keys.open)

  # A phone or computer that goes away takes its unfinished message with it,
  # and the next one gets a new key.  A pairing made anyway (none should be,
  # as the adapter isn't pairable) is forgotten once the phone has gone.
  def properties_changed(interface, changed, invalidated, path=None):
    if interface == DEVICE and changed.get('Paired'):
      log.info('A pairing was made anyway; it is forgotten when the phone disconnects')
    if interface == DEVICE and 'Connected' in changed and not changed['Connected']:
      setup.disconnected()
      keys.renew()
      forget_pairings(bus, adapter_path)

  bus.add_signal_receiver(properties_changed, dbus_interface=PROPERTIES, signal_name='PropertiesChanged',
                          arg0=DEVICE, path_keyword='path')

  app = build(bus, setup, keys)
  gatt_manager = dbus.Interface(bus.get_object(BLUEZ, adapter_path), GATT_MANAGER)
  advertising_manager = dbus.Interface(bus.get_object(BLUEZ, adapter_path), ADVERTISING_MANAGER)

  def fail(what):
    def handler(error):
      log.error('Could not register the %s: %s', what, error)
      loop.quit()
    return handler

  def register_advertisement(include_name=True):
    advertisement = Advertisement(bus, name, include_name)

    def failed(error):
      if include_name:
        # The name and the service's 128-bit UUID may not fit in one
        # advertisement; the adapter's name still shows once connected.
        log.info('Advertising without the name: %s', error)
        advertisement.remove_from_connection()
        register_advertisement(include_name=False)
      else:
        fail('advertisement')(error)

    advertising_manager.RegisterAdvertisement(
        advertisement.get_path(), {},
        reply_handler=lambda: log.info('Advertising as %s', name if include_name else '(no name)'),
        error_handler=failed)

  gatt_manager.RegisterApplication(
      app.get_path(), {},
      reply_handler=lambda: log.info('Bluetooth setup service ready'),
      error_handler=fail('service'))
  register_advertisement()

  loop.run()
  return 1   # only reached when registration failed; systemd restarts us


if __name__ == '__main__':
  sys.exit(main())
