"""The UART GPS says where the device was last known to be when it can't
say where it is: with no fix, and also when gpsd has gone away or the fix
couldn't be read (issue #91).  A fix is sent even when the environment file,
where the last-known position is kept for after a restart, can't be written."""
import datetime
import os
import unittest
from unittest import mock

from tests.devices.test_gpsd_wait import FakeGpsd, GpsdTest, no_fix

FIX_TIME = datetime.datetime(2026, 12, 23, 9, 0, 0)


def fix(latitude=40.0, longitude=-83.0):
    packet = mock.Mock(mode=3)
    packet.altitude.return_value = 200.0
    packet.position.return_value = (latitude, longitude)
    packet.get_time.return_value = FIX_TIME
    return packet


class Clock(object):
    def get_time(self):
        return '2026-12-23T09:00:00+00:00'

    def get_mark(self):
        return None


class Storage(object):
    def __init__(self):
        self.rows = []

    def writejson(self, row):
        self.rows.append(row)


class TestLastKnownPosition(GpsdTest):

    def make(self, polls, env=None, **kwargs):
        """A UART GPS whose gpsd answers `polls`, the first while it starts."""
        patcher = mock.patch.dict(os.environ, env or {})
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ('last_latitude', 'last_longitude'):
            if key not in (env or {}):
                os.environ.pop(key, None)
        module = self.load(FakeGpsd(polls=polls))
        patcher = mock.patch.object(module, 'seconds_since_boot', return_value=600)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.storage = Storage()
        kwargs.setdefault('send_last_known_gps', True)
        return module.UartNmeaGps(remotestorage=None, localstorage=self.storage, timesource=Clock(), **kwargs)

    def position(self):
        """The position fields written since the last call."""
        rows, self.storage.rows = self.storage.rows, []
        return {row['field']: row['value'] for row in rows
                if row['field'] in ('latitude_degrees', 'longitude_degrees', 'last_known_gps_reading')}

    def test_a_fix_is_sent_as_it_is(self):
        gps = self.make([no_fix(), fix()])
        self.assertFalse(gps.publish())
        self.assertEqual(self.position(), {'latitude_degrees': 40.0, 'longitude_degrees': -83.0,
                                           'last_known_gps_reading': 0.0})

    def test_when_gpsd_goes_away_the_last_fix_is_sent_as_last_known(self):
        gps = self.make([no_fix(), fix(), BrokenPipeError()])
        gps.publish()
        self.position()
        with self.assertLogs('absl', level='ERROR'):
            self.assertEqual(gps.publish(), 'UARTNMEAGPS')   # the error is still reported
        self.assertEqual(self.position(), {'latitude_degrees': 40.0, 'longitude_degrees': -83.0,
                                           'last_known_gps_reading': 1.0})

    def test_the_position_saved_before_a_restart_is_sent_too(self):
        gps = self.make([no_fix(), ConnectionResetError()],
                        env={'last_latitude': '39.5', 'last_longitude': '-82.5'})
        self.assertEqual(gps.publish(), 'UARTNMEAGPS')
        self.assertEqual(self.position(), {'latitude_degrees': 39.5, 'longitude_degrees': -82.5,
                                           'last_known_gps_reading': 1.0})

    def test_with_no_fix_the_last_known_position_is_sent_as_before(self):
        gps = self.make([no_fix(), fix(), no_fix()])
        gps.publish()
        self.position()
        self.assertFalse(gps.publish())
        self.assertEqual(self.position(), {'latitude_degrees': 40.0, 'longitude_degrees': -83.0,
                                           'last_known_gps_reading': 1.0})

    def test_a_fix_that_cannot_be_read_sends_the_last_known_position(self):
        broken = fix()
        broken.position.side_effect = ValueError('no position in the report')
        gps = self.make([no_fix(), fix(), broken])
        gps.publish()
        self.position()
        self.assertEqual(gps.publish(), 'UARTNMEAGPS')
        self.assertEqual(self.position(), {'latitude_degrees': 40.0, 'longitude_degrees': -83.0,
                                           'last_known_gps_reading': 1.0})

    def test_nothing_is_sent_unless_asked_for(self):
        # A private InfluxDB gets no last-known position (simpleaq.py).
        gps = self.make([no_fix(), fix(), BrokenPipeError(), no_fix()], send_last_known_gps=False)
        gps.publish()
        self.position()
        self.assertEqual(gps.publish(), 'UARTNMEAGPS')
        self.assertFalse(gps.publish())
        self.assertEqual(self.position(), {})

    def test_without_a_last_known_position_nothing_is_sent(self):
        for env in ({}, {'last_latitude': '', 'last_longitude': ''},
                    {'last_latitude': 'nowhere', 'last_longitude': '-82.5'}):
            with self.subTest(env=env):
                gps = self.make([no_fix(), BrokenPipeError(), no_fix()], env=env)
                self.assertEqual(gps.publish(), 'UARTNMEAGPS')
                self.assertFalse(gps.publish())
                self.assertEqual(self.position(), {})

    def test_a_fix_is_sent_even_when_it_cannot_be_saved(self):
        gps = self.make([no_fix(), fix(), BrokenPipeError()], env_file='/nonexistent/environment')
        with mock.patch.object(self.module.dotenv, 'set_key', side_effect=OSError('Read-only file system')), \
             self.assertLogs('absl', level='WARNING') as logs:
            self.assertFalse(gps.publish())
        self.assertTrue(any('last-known position' in line for line in logs.output))
        self.assertEqual(self.position(), {'latitude_degrees': 40.0, 'longitude_degrees': -83.0,
                                           'last_known_gps_reading': 0.0})
        # And it is still the last-known position for this run.
        self.assertEqual(gps.publish(), 'UARTNMEAGPS')
        self.assertEqual(self.position(), {'latitude_degrees': 40.0, 'longitude_degrees': -83.0,
                                           'last_known_gps_reading': 1.0})

    def test_a_fix_is_saved_for_after_a_restart(self):
        gps = self.make([no_fix(), fix(41.25, -81.5)], env_file='/somewhere/environment')
        with mock.patch.object(self.module.dotenv, 'set_key') as set_key:
            self.assertFalse(gps.publish())
        set_key.assert_has_calls([mock.call('/somewhere/environment', 'last_latitude', '41.25'),
                                  mock.call('/somewhere/environment', 'last_longitude', '-81.5')])


if __name__ == '__main__':
    unittest.main()
