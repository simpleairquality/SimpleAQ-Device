#!/usr/bin/env python3

from absl import logging

import board
import busio
from adafruit_pm25.i2c import PM25_I2C

from . import Sensor

# The names the readings are sent under, by the names Adafruit's library gives
# them (issue #82).  The "env" values, the sensor's readings for the air around
# it, are sent under the names the Sensirion sensors use, so that the website,
# the app and Home Assistant take them for PM1, PM2.5 and PM10.  Adafruit's
# "pm10" is PM1.0 and its "pm100" is PM10.  The "standard" values (Plantower's
# CF=1) and the counts of particles over each size in 0.1 L of air keep names
# of their own.  Before this the names were Adafruit's with the unit added
# ("pm25 env ug per m3"), which the website did not take for PM2.5.
FIELDS = {
    'pm10 env': 'pm1.0_ug_m3',
    'pm25 env': 'pm2.5_ug_m3',
    'pm100 env': 'pm10.0_ug_m3',
    'pm10 standard': 'pm1.0_standard_ug_m3',
    'pm25 standard': 'pm2.5_standard_ug_m3',
    'pm100 standard': 'pm10.0_standard_ug_m3',
    'particles 03um': 'particles_over_0.3um_per_dL',
    'particles 05um': 'particles_over_0.5um_per_dL',
    'particles 10um': 'particles_over_1.0um_per_dL',
    'particles 25um': 'particles_over_2.5um_per_dL',
    'particles 50um': 'particles_over_5.0um_per_dL',
    'particles 100um': 'particles_over_10.0um_per_dL',
}


def field_name(key):
  """The name the reading Adafruit's library calls `key` is sent under.  A
  reading this list doesn't know is sent under the library's own name, with
  spaces as underscores, rather than lost."""
  return FIELDS.get(key, key.replace(' ', '_'))


class Pm25(Sensor):
  def __init__(self, remotestorage, localstorage, timesource, **kwargs):
    super().__init__(remotestorage, localstorage, timesource)
    i2c = busio.I2C(board.SCL, board.SDA, frequency=100000)
    self.pm25 = PM25_I2C(i2c)
    self.name = "PM25"

  def read(self):
    try:
      aqdata = self.pm25.read()
    except RuntimeError as e:
      logging.error(f"Couldn't read data from PM2.5 sensor: {e}")
      return {}
    return aqdata

  def publish(self):
    logging.info('Publishing PM2.5 data')
    result = False
    try:
      aqdata = self.read()

      for key, val in aqdata.items():
        remote_key = field_name(key)
        # It is actually important that the try_write_to_remote happens before the result, otherwise
        # it will never be evaluated!
        try:
          result = self._try_write('PM25', remote_key, val) or result
        except Exception as err:
          self._try_write_error('PM25', remote_key, str(err)) or result
          raise err

    except Exception as err:
      logging.error("Error getting data from PM25.  Is this sensor correctly installed and the cable attached tightly:  " + str(err));
      result = self.name

    return result
