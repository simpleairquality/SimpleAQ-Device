#!/usr/bin/env python3
"""Adafruit LPS22 pressure sensor (product 4633): ST's LPS22HB, or the LPS22HH.

Read through the I2C transceiver the other sensors share, register by register,
so no extra package is needed.  Each publish() asks for one measurement
(one-shot mode) and reads it, the way devices/bmp3xx.py forces one BMP3XX
measurement: the sensor sleeps between readings, and a reading is never a
stale one left from earlier.

The LPS28 (devices/lps28.py) answers at the same two addresses, 0x5C and 0x5D.
The chip's WHO_AM_I register tells them apart: 0xB1 (LPS22HB) or 0xB3
(LPS22HH) is claimed here, and the LPS28's 0xB4 is left to its own driver,
whose library refuses anything but 0xB4.
"""

import time

from absl import logging
from sensirion_i2c_driver import LinuxI2cTransceiver

from . import Sensor

# Registers, the same on the LPS22HB and the LPS22HH.
WHO_AM_I = 0x0F
CTRL_REG1 = 0x10
CTRL_REG2 = 0x11
STATUS = 0x27
PRESS_OUT_XL = 0x28   # then PRESS_OUT_L, PRESS_OUT_H, TEMP_OUT_L, TEMP_OUT_H

LPS22HB_ID = 0xB1
LPS22HH_ID = 0xB3
LPS22_IDS = (LPS22HB_ID, LPS22HH_ID)

# CTRL_REG1: output data rate 000 (power-down; one-shot measurements only),
# low-pass filter off, block data update on so a read never mixes the bytes of
# two measurements.
CTRL_REG1_ONE_SHOT_MODE = 0x02
# CTRL_REG2: register address auto-increment (bit 4, the chip's default) kept,
# so one read returns all five data bytes.
CTRL_REG2_IF_ADD_INC = 0x10
CTRL_REG2_ONE_SHOT = 0x01

STATUS_P_DA = 0x01
STATUS_T_DA = 0x02

# The sensor's specified range.  A value outside it is a bus or chip fault.
PRESSURE_RANGE_HPA = (260.0, 1260.0)
TEMPERATURE_RANGE_C = (-40.0, 85.0)


def pressure_hpa(xl, l, h):
  """24-bit two's complement, 4096 counts per hPa."""
  raw = xl | (l << 8) | (h << 16)
  if raw & 0x800000:
    raw -= 1 << 24
  return raw / 4096.0


def temperature_c(l, h):
  """16-bit two's complement, 100 counts per degree Celsius."""
  raw = l | (h << 8)
  if raw & 0x8000:
    raw -= 1 << 16
  return raw / 100.0


class Lps22(Sensor):
  # Adafruit's board answers at 0x5D; with its address jumper closed, at 0x5C.
  ADDRESSES = (0x5D, 0x5C)
  PROBE_ATTEMPTS = 3
  # A one-shot measurement takes tens of milliseconds.
  MEASUREMENT_TIMEOUT_S = 0.5
  POLL_INTERVAL_S = 0.01

  def __init__(self, remotestorage, localstorage, timesource, i2c_transceiver, **kwargs):
    super().__init__(remotestorage, localstorage, timesource)
    self.name = "LPS22"
    self.i2c_transceiver = i2c_transceiver
    self.address = self._find()
    if self.address is None:
      raise Exception("No LPS22 at 0x5D or 0x5C")
    self._write(CTRL_REG1, CTRL_REG1_ONE_SHOT_MODE)
    self._write(CTRL_REG2, CTRL_REG2_IF_ADD_INC)

  def _read(self, register, length, address=None):
    status, error, data = self.i2c_transceiver.transceive(
        self.address if address is None else address,
        bytes([register]),
        length,
        read_delay=0,
        timeout=1)
    if status != LinuxI2cTransceiver.STATUS_OK or error is not None or len(data) != length:
      raise Exception("LPS22: reading register 0x{:02X} failed: {}".format(register, error or status))
    return data

  def _write(self, register, value):
    status, error, _ = self.i2c_transceiver.transceive(
        self.address,
        bytes([register, value]),
        None,
        read_delay=0,
        timeout=1)
    if status != LinuxI2cTransceiver.STATUS_OK or error is not None:
      raise Exception("LPS22: writing register 0x{:02X} failed: {}".format(register, error or status))

  def _find(self):
    """The first address whose chip says it is an LPS22.

    A busy sensor can miss one probe (as devices/lps28.py found), and a sensor
    missed here stays undetected until the next restart, so each address is
    asked a few times before moving on."""
    for address in self.ADDRESSES:
      for attempt in range(self.PROBE_ATTEMPTS):
        if attempt:
          time.sleep(0.1)
        try:
          chip_id = self._read(WHO_AM_I, 1, address)[0]
        except Exception:
          continue
        if chip_id in LPS22_IDS:
          return address
        # Something else answers here (an LPS28 is 0xB4): asking again won't change it.
        break
    return None

  def measure(self):
    """One measurement: (pressure in hPa, temperature in degrees Celsius)."""
    self._write(CTRL_REG2, CTRL_REG2_IF_ADD_INC | CTRL_REG2_ONE_SHOT)
    waited = 0.0
    while True:
      ready = self._read(STATUS, 1)[0] & (STATUS_P_DA | STATUS_T_DA)
      if ready == STATUS_P_DA | STATUS_T_DA:
        break
      if waited >= self.MEASUREMENT_TIMEOUT_S:
        raise Exception("Timed out waiting for data in LPS22")
      time.sleep(self.POLL_INTERVAL_S)
      waited += self.POLL_INTERVAL_S
    xl, l, h, t_l, t_h = self._read(PRESS_OUT_XL, 5)
    pressure = pressure_hpa(xl, l, h)
    temperature = temperature_c(t_l, t_h)
    if not PRESSURE_RANGE_HPA[0] <= pressure <= PRESSURE_RANGE_HPA[1]:
      raise Exception("LPS22 pressure out of range: {:.2f} hPa".format(pressure))
    if not TEMPERATURE_RANGE_C[0] <= temperature <= TEMPERATURE_RANGE_C[1]:
      raise Exception("LPS22 temperature out of range: {:.2f} C".format(temperature))
    return pressure, temperature

  def publish(self):
    logging.info('Publishing LPS22 Data')
    try:
      pressure, temperature = self.measure()
    except Exception as err:
      for field in ('temperature_C', 'pressure_hPa'):
        self._try_write_error('LPS22', field, str(err))
      logging.error("Error getting data from LPS22.  Is this sensor correctly installed and the cable attached tightly:  " + str(err))
      return self.name

    result = False
    # It is actually important that the try_write_to_remote happens before the result, otherwise
    # it will never be evaluated!
    result = self._try_write('LPS22', 'temperature_C', temperature) or result
    result = self._try_write('LPS22', 'pressure_hPa', pressure) or result
    return result
