#!/usr/bin/env python3

from absl import logging
import time
from sensirion_i2c_driver import LinuxI2cTransceiver
from . import Sensor

import board
import adafruit_lps28

class Lps28(Sensor):
  I2C_ADDRESS = 0x5C

  def __init__(self, remotestorage, localstorage, timesource, i2c_transceiver, **kwargs):
    super().__init__(remotestorage, localstorage, timesource)
    self.sensor = adafruit_lps28.LPS28(board.I2C())
    self.name = "Lps28"
    self.i2c_transceiver = i2c_transceiver

    if not self._probe_device():
      raise Exception("No device at LPS28's I2C address, 0x5C")

  PROBE_ATTEMPTS = 3

  def _probe_device(self):
    """Attempt to detect device presence with minimal bus interaction.

    A busy sensor can miss one probe (a SEN55 that was measuring did, on a
    restart of the service), and a sensor missed here stays undetected until
    the next restart, so the probe is tried a few times."""
    for attempt in range(self.PROBE_ATTEMPTS):
      if attempt:
        time.sleep(0.1)
      try:
        # Try a zero-byte write - many I2C implementations support this for device detection
        status, error, _ = self.i2c_transceiver.transceive(
            self.I2C_ADDRESS,
            bytes([]),  # Empty write
            0,  # No read
            read_delay=0,
            timeout=1  # Short timeout for probe
        )
      except Exception:
        continue
      # The transceiver reports success as STATUS_OK, which is 0, and an
      # address nobody answers as an error status with the OSError.
      if status == LinuxI2cTransceiver.STATUS_OK and error is None:
        return True
    return False

  def publish(self):
    logging.info('Publishing LPS28 Data')
    result = False

    try:
      # It is actually important that the try_write_to_remote happens before the result, otherwise
      # it will never be evaluated!
      result = self._try_write('LPS28', 'temperature_C', self.sensor.temperature) or result
    except Exception as err:
      self._try_write_error('LPS28', 'temperature_C', str(err))
      logging.error("Error getting data from LPS28.  Is this sensor correctly installed and the cable attached tightly:  " + str(err));
      result = self.name 

    try:
      # It is actually important that the try_write_to_remote happens before the result, otherwise
      # it will never be evaluated!
      result = self._try_write('LPS28', 'pressure_hPa', self.sensor.pressure) or result
    except Exception as err:
      self._try_write_error('LPS28', 'pressure_hPa', str(err))
      logging.error("Error getting data from LPS28.  Is this sensor correctly installed and the cable attached tightly:  " + str(err));
      result = self.name 

    return result
