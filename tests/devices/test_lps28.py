"""Regression tests for devices/lps28.py."""
import sys
import unittest
from unittest import mock

from sensirion_i2c_driver import LinuxI2cTransceiver


class TestLps28(unittest.TestCase):

    def test_init_raises_when_probe_returns_false(self):
        """If the I2C probe finds no device, __init__ must raise an exception.

        The buggy code treated the method object itself as truthy, so it never
        detected a missing device.
        """
        with mock.patch.dict('sys.modules', {
            'board': mock.MagicMock(),
            'adafruit_lps28': mock.MagicMock(),
        }):
            from devices.lps28 import Lps28

            mock_transceiver = mock.MagicMock()
            # What the transceiver gives for an address nobody answers.
            mock_transceiver.transceive.return_value = (
                LinuxI2cTransceiver.STATUS_UNSPECIFIED_ERROR, OSError(121, 'Remote I/O error'), b'')

            with self.assertRaises(Exception) as ctx:
                Lps28(remotestorage=None,
                      localstorage=None,
                      timesource=None,
                      i2c_transceiver=mock_transceiver)

        self.assertIn('0x5C', str(ctx.exception))

    def test_init_succeeds_when_the_device_answers(self):
        """A sensor that answers makes the transceiver return STATUS_OK (0) and
        no error, so it must be detected.  `status and not error` read that 0
        as "no device"."""
        with mock.patch.dict('sys.modules', {
            'board': mock.MagicMock(),
            'adafruit_lps28': mock.MagicMock(),
        }):
            from devices.lps28 import Lps28

            mock_transceiver = mock.MagicMock()
            mock_transceiver.transceive.return_value = (LinuxI2cTransceiver.STATUS_OK, None, b'')

            sensor = Lps28(remotestorage=None,
                         localstorage=None,
                         timesource=None,
                         i2c_transceiver=mock_transceiver)

        self.assertEqual(sensor.I2C_ADDRESS, 0x5C)
        mock_transceiver.transceive.assert_called_once()

    def test_init_succeeds_when_the_device_misses_one_probe(self):
        """A busy sensor can miss a probe; one miss must not hide it."""
        with mock.patch.dict('sys.modules', {
            'board': mock.MagicMock(),
            'adafruit_lps28': mock.MagicMock(),
        }), mock.patch('time.sleep'):
            from devices.lps28 import Lps28

            mock_transceiver = mock.MagicMock()
            mock_transceiver.transceive.side_effect = [
                (LinuxI2cTransceiver.STATUS_UNSPECIFIED_ERROR, OSError(121, 'Remote I/O error'), b''),
                (LinuxI2cTransceiver.STATUS_OK, None, b''),
            ]

            Lps28(remotestorage=None,
                  localstorage=None,
                  timesource=None,
                  i2c_transceiver=mock_transceiver)

        self.assertEqual(mock_transceiver.transceive.call_count, 2)

    def test_a_missing_device_is_probed_a_few_times(self):
        with mock.patch.dict('sys.modules', {
            'board': mock.MagicMock(),
            'adafruit_lps28': mock.MagicMock(),
        }), mock.patch('time.sleep'):
            from devices.lps28 import Lps28

            mock_transceiver = mock.MagicMock()
            mock_transceiver.transceive.return_value = (
                LinuxI2cTransceiver.STATUS_UNSPECIFIED_ERROR, OSError(121, 'Remote I/O error'), b'')

            with self.assertRaises(Exception):
                Lps28(remotestorage=None,
                      localstorage=None,
                      timesource=None,
                      i2c_transceiver=mock_transceiver)

        self.assertEqual(mock_transceiver.transceive.call_count, Lps28.PROBE_ATTEMPTS)
