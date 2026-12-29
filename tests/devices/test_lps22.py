"""Tests for devices/lps22.py, with a stand-in I2C bus."""
import unittest
from unittest import mock

from sensirion_i2c_driver import LinuxI2cTransceiver

from devices import lps22
from devices.lps22 import Lps22

NO_ANSWER = (LinuxI2cTransceiver.STATUS_UNSPECIFIED_ERROR, OSError(121, 'Remote I/O error'), b'')


class FakeChip:
  """Registers of one chip on the bus.  A one-shot request makes the data ready."""

  def __init__(self, chip_id, pressure_raw=0, temperature_raw=0, never_ready=False):
    self.registers = {lps22.WHO_AM_I: chip_id, lps22.CTRL_REG1: 0x00, lps22.CTRL_REG2: 0x10,
                      lps22.STATUS: 0x00}
    self.set_data(pressure_raw, temperature_raw)
    self.never_ready = never_ready
    self.one_shots = 0

  def set_data(self, pressure_raw, temperature_raw):
    p = pressure_raw & 0xFFFFFF
    t = temperature_raw & 0xFFFF
    for offset, value in enumerate([p & 0xFF, (p >> 8) & 0xFF, p >> 16, t & 0xFF, t >> 8]):
      self.registers[lps22.PRESS_OUT_XL + offset] = value

  def write(self, register, value):
    if register == lps22.CTRL_REG2 and value & lps22.CTRL_REG2_ONE_SHOT:
      self.one_shots += 1
      if not self.never_ready:
        self.registers[lps22.STATUS] = lps22.STATUS_P_DA | lps22.STATUS_T_DA
      value &= ~lps22.CTRL_REG2_ONE_SHOT   # the chip clears it when done
    self.registers[register] = value

  def read(self, register, length):
    # Auto-increment (CTRL_REG2 bit 4) reads consecutive registers.
    data = bytes(self.registers.get(register + i, 0) for i in range(length))
    if register <= lps22.PRESS_OUT_XL + 4 and register + length > lps22.PRESS_OUT_XL:
      self.registers[lps22.STATUS] = 0   # reading the data clears "ready"
    return data


class FakeBus:
  """The transceiver's interface: transceive(address, tx, rx_length, ...)."""

  def __init__(self, chips):
    self.chips = chips
    self.calls = []

  def transceive(self, address, tx_data, rx_length, read_delay=0, timeout=0):
    self.calls.append((address, bytes(tx_data or b''), rx_length))
    chip = self.chips.get(address)
    if chip is None:
      return NO_ANSWER
    if rx_length:
      return LinuxI2cTransceiver.STATUS_OK, None, chip.read(tx_data[0], rx_length)
    if len(tx_data) == 2:
      chip.write(tx_data[0], tx_data[1])
    return LinuxI2cTransceiver.STATUS_OK, None, b''


def make(bus):
  storage = mock.MagicMock()
  timesource = mock.MagicMock()
  timesource.get_time.return_value = '2026-12-29T12:00:00Z'
  timesource.get_mark = None
  return Lps22(remotestorage=None, localstorage=storage, timesource=timesource,
               i2c_transceiver=bus, log_errors=True)


def written(sensor):
  return [call.args[0] for call in sensor.localstorage.writejson.call_args_list]


@mock.patch('time.sleep')
class TestDetection(unittest.TestCase):

  def test_nothing_on_the_bus_is_not_detected(self, _sleep):
    bus = FakeBus({})
    with self.assertRaises(Exception) as raised:
      make(bus)
    self.assertIn('0x5D', str(raised.exception))
    # Each address asked a few times: a busy sensor can miss one probe.
    self.assertEqual(len(bus.calls), 2 * Lps22.PROBE_ATTEMPTS)

  def test_another_chip_id_is_not_claimed(self, _sleep):
    bus = FakeBus({0x5D: FakeChip(0x55)})
    with self.assertRaises(Exception):
      make(bus)

  def test_an_lps28_at_0x5c_is_left_to_its_own_driver(self, _sleep):
    lps28 = FakeChip(0xB4)
    bus = FakeBus({0x5C: lps28})
    with self.assertRaises(Exception):
      make(bus)
    # Only its WHO_AM_I was read; nothing was written to it.
    self.assertTrue(all(tx == bytes([lps22.WHO_AM_I]) for address, tx, _ in bus.calls if address == 0x5C))

  def test_0x5d_is_preferred_to_0x5c(self, _sleep):
    bus = FakeBus({0x5D: FakeChip(lps22.LPS22HB_ID), 0x5C: FakeChip(lps22.LPS22HB_ID)})
    self.assertEqual(make(bus).address, 0x5D)

  def test_the_jumpered_address_is_found(self, _sleep):
    bus = FakeBus({0x5C: FakeChip(lps22.LPS22HB_ID)})
    self.assertEqual(make(bus).address, 0x5C)

  def test_an_lps22hh_is_claimed_too(self, _sleep):
    bus = FakeBus({0x5D: FakeChip(lps22.LPS22HH_ID)})
    self.assertEqual(make(bus).address, 0x5D)

  def test_an_lps22_beside_an_lps28_is_found(self, _sleep):
    bus = FakeBus({0x5C: FakeChip(0xB4), 0x5D: FakeChip(lps22.LPS22HB_ID)})
    self.assertEqual(make(bus).address, 0x5D)

  def test_one_missed_probe_does_not_hide_the_sensor(self, _sleep):
    chip = FakeChip(lps22.LPS22HB_ID)
    bus = FakeBus({0x5D: chip})
    real = bus.transceive
    misses = [True]

    def flaky(address, tx_data, rx_length, **kwargs):
      if misses and address == 0x5D:
        misses.pop()
        return NO_ANSWER
      return real(address, tx_data, rx_length, **kwargs)
    bus.transceive = flaky
    self.assertEqual(make(bus).address, 0x5D)

  def test_set_up_for_one_shot_measurements(self, _sleep):
    chip = FakeChip(lps22.LPS22HB_ID)
    make(FakeBus({0x5D: chip}))
    self.assertEqual(chip.registers[lps22.CTRL_REG1], 0x02)   # power-down between readings, BDU on
    self.assertEqual(chip.registers[lps22.CTRL_REG2], 0x10)   # auto-increment kept


@mock.patch('time.sleep')
class TestReadings(unittest.TestCase):

  def test_a_reading_is_converted_and_written(self, _sleep):
    # 1013.25 hPa = 4150272 counts; 21.37 C = 2137 counts.
    chip = FakeChip(lps22.LPS22HB_ID, pressure_raw=4150272, temperature_raw=2137)
    sensor = make(FakeBus({0x5D: chip}))
    self.assertFalse(sensor.publish())
    rows = written(sensor)
    self.assertEqual([(r['point'], r['field']) for r in rows],
                     [('LPS22', 'temperature_C'), ('LPS22', 'pressure_hPa')])
    self.assertAlmostEqual(rows[0]['value'], 21.37)
    self.assertAlmostEqual(rows[1]['value'], 1013.25)
    self.assertEqual(chip.one_shots, 1)

  def test_negative_temperatures(self, _sleep):
    chip = FakeChip(lps22.LPS22HB_ID, pressure_raw=4150272, temperature_raw=-1525)
    sensor = make(FakeBus({0x5D: chip}))
    pressure, temperature = sensor.measure()
    self.assertAlmostEqual(temperature, -15.25)

  def test_the_conversions_take_twos_complement(self, _sleep):
    self.assertAlmostEqual(lps22.temperature_c(0x0B, 0xFA), -15.25)   # 0xFA0B = -1525
    self.assertAlmostEqual(lps22.temperature_c(0x59, 0x08), 21.37)
    self.assertAlmostEqual(lps22.pressure_hpa(0x00, 0x00, 0x80), -2048.0)   # sign bit
    self.assertAlmostEqual(lps22.pressure_hpa(0x00, 0x54, 0x3F), 1013.25)

  def test_each_publish_takes_a_new_measurement(self, _sleep):
    chip = FakeChip(lps22.LPS22HB_ID, pressure_raw=4150272, temperature_raw=2000)
    sensor = make(FakeBus({0x5D: chip}))
    sensor.publish()
    chip.set_data(4096 * 1000, 2500)
    sensor.publish()
    self.assertEqual(chip.one_shots, 2)
    self.assertAlmostEqual(written(sensor)[-1]['value'], 1000.0)

  def test_no_data_ready_is_an_error_not_a_reading(self, _sleep):
    chip = FakeChip(lps22.LPS22HB_ID, pressure_raw=4150272, temperature_raw=2000, never_ready=True)
    sensor = make(FakeBus({0x5D: chip}))
    self.assertEqual(sensor.publish(), 'LPS22')
    self.assertEqual(written(sensor), [])   # no reading stored
    with self.assertRaises(Exception) as raised:
      sensor.measure()
    self.assertIn('Timed out', str(raised.exception))

  def test_an_impossible_pressure_is_an_error(self, _sleep):
    # All ones: a stuck bus reads 0xFF, which is -1 count.
    chip = FakeChip(lps22.LPS22HB_ID, pressure_raw=-1, temperature_raw=2000)
    sensor = make(FakeBus({0x5D: chip}))
    self.assertEqual(sensor.publish(), 'LPS22')
    self.assertEqual(written(sensor), [])

  def test_a_sensor_that_stops_answering_is_an_error(self, _sleep):
    chip = FakeChip(lps22.LPS22HB_ID, pressure_raw=4150272, temperature_raw=2000)
    bus = FakeBus({0x5D: chip})
    sensor = make(bus)
    del bus.chips[0x5D]
    self.assertEqual(sensor.publish(), 'LPS22')
    self.assertEqual(written(sensor), [])


if __name__ == '__main__':
  unittest.main()
