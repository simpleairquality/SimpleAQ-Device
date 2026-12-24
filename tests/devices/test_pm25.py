"""Regression tests for devices/pm25.py."""
import os
import sys
import unittest
from unittest import mock


class TestPm25(unittest.TestCase):

    @mock.patch.dict('sys.modules', {
        'board': mock.MagicMock(),
        'busio': mock.MagicMock(),
        'adafruit_pm25': mock.MagicMock(),
        'adafruit_pm25.i2c': mock.MagicMock(),
    })
    @mock.patch('devices.pm25.PM25_I2C')
    def test_publish_returns_sensor_name_on_read_failure(self, mock_pm25_i2c):
        """If an exception escapes read(), publish() must return self.name.

        The buggy code referenced undefined `device.name`; this test guards
        against that NameError and verifies the intended behavior.
        """
        from devices.pm25 import Pm25

        sensor = Pm25(remotestorage=None, localstorage=None, timesource=None)
        mock_pm25_i2c.return_value.read.side_effect = Exception('read failed')

        result = sensor.publish()

        self.assertEqual(result, 'PM25')


# What Adafruit's library returns for one reading of a PMSA003I: its twelve
# names, with whole numbers.
ADAFRUIT_READING = {
    'pm10 standard': 3, 'pm25 standard': 5, 'pm100 standard': 6,
    'pm10 env': 2, 'pm25 env': 4, 'pm100 env': 7,
    'particles 03um': 600, 'particles 05um': 180, 'particles 10um': 40,
    'particles 25um': 4, 'particles 50um': 1, 'particles 100um': 0,
}


class Clock(object):
    def get_time(self):
        return '2026-12-24T09:00:00+00:00'

    def get_mark(self):
        return None


class Storage(object):
    def __init__(self):
        self.rows = []

    def writejson(self, row):
        self.rows.append(row)


class TestPm25Names(unittest.TestCase):
    """The PMSA003I's readings are sent under the names the Sensirion sensors
    use, so that its PM2.5 is taken for PM2.5 (issue #82)."""

    def publish(self, reading):
        with mock.patch.dict('sys.modules', {
            'board': mock.MagicMock(),
            'busio': mock.MagicMock(),
            'adafruit_pm25': mock.MagicMock(),
            'adafruit_pm25.i2c': mock.MagicMock(),
        }):
            import devices.pm25
            with mock.patch.object(devices.pm25, 'PM25_I2C') as pm25_i2c:
                pm25_i2c.return_value.read.return_value = dict(reading)
                storage = Storage()
                sensor = devices.pm25.Pm25(remotestorage=None, localstorage=storage, timesource=Clock())
                result = sensor.publish()
        return result, {row['field']: row for row in storage.rows}

    def test_the_readings_for_the_air_around_it_are_sent_as_pm1_pm25_and_pm10(self):
        result, rows = self.publish(ADAFRUIT_READING)
        self.assertFalse(result)
        self.assertEqual(rows['pm1.0_ug_m3']['value'], 2.0)
        self.assertEqual(rows['pm2.5_ug_m3']['value'], 4.0)
        self.assertEqual(rows['pm10.0_ug_m3']['value'], 7.0)
        self.assertTrue(all(row['point'] == 'PM25' for row in rows.values()))
        self.assertTrue(all(row['time'] == '2026-12-24T09:00:00+00:00' for row in rows.values()))

    def test_the_other_readings_keep_names_of_their_own(self):
        _, rows = self.publish(ADAFRUIT_READING)
        self.assertEqual(sorted(rows), sorted([
            'pm1.0_ug_m3', 'pm2.5_ug_m3', 'pm10.0_ug_m3',
            'pm1.0_standard_ug_m3', 'pm2.5_standard_ug_m3', 'pm10.0_standard_ug_m3',
            'particles_over_0.3um_per_dL', 'particles_over_0.5um_per_dL', 'particles_over_1.0um_per_dL',
            'particles_over_2.5um_per_dL', 'particles_over_5.0um_per_dL', 'particles_over_10.0um_per_dL',
        ]))
        self.assertEqual(rows['pm2.5_standard_ug_m3']['value'], 5.0)
        self.assertEqual(rows['particles_over_0.3um_per_dL']['value'], 600.0)
        self.assertEqual(rows['particles_over_10.0um_per_dL']['value'], 0.0)

    def test_pm_names_are_the_sensirion_ones(self):
        _, rows = self.publish(ADAFRUIT_READING)
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, '..', '..', 'devices', 'sen5x.py')) as f:
            sen5x = f.read()
        for field in ('pm1.0_ug_m3', 'pm2.5_ug_m3', 'pm10.0_ug_m3'):
            with self.subTest(field=field):
                self.assertIn("'SEN5X', '{}'".format(field), sen5x)
        self.assertNotIn('pm25 env ug per m3', rows)

    def test_a_reading_the_list_does_not_know_is_still_sent(self):
        _, rows = self.publish({'pm25 env': 4, 'aqi pm25 us': 17})
        self.assertEqual(rows['aqi_pm25_us']['value'], 17.0)
        self.assertEqual(rows['pm2.5_ug_m3']['value'], 4.0)

    def test_home_assistant_knows_every_name(self):
        import home_assistant
        _, rows = self.publish(ADAFRUIT_READING)
        for field in rows:
            with self.subTest(field=field):
                description = home_assistant.describe('PM25', field)
                # A reading it doesn't know is named "<field> (<sensor>)".
                self.assertNotIn(field, description['name'])
                self.assertIn('(PMSA003I)', description['name'])
