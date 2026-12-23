"""The GPS drivers give reading_times the time of each fix, so readings taken
before the clock was set can be dated without the internet."""
import calendar
import datetime
import importlib
import sys
import unittest
from unittest import mock

UTC = datetime.timezone.utc
# A fix's time as both GPS libraries give it: UTC, without a time zone.
FIX = datetime.datetime(2026, 12, 23, 9, 0, 0)
FIX_UTC = FIX.replace(tzinfo=UTC)


class Clock(object):
    def get_time(self):
        return '2026-12-16T10:00:00+00:00'

    def get_mark(self):
        return None


def fresh_import(test, name, modules):
    """Imports `name` anew with `modules` standing in for hardware libraries."""
    patcher = mock.patch.dict(sys.modules, modules)
    patcher.start()
    test.addCleanup(patcher.stop)
    sys.modules.pop(name, None)
    return importlib.import_module(name)


class TestUartNmeaGps(unittest.TestCase):

    def make(self, mode=3, interval=None, true_time=None):
        packet = mock.Mock(mode=mode)
        packet.altitude.return_value = 200.0
        packet.position.return_value = (40.0, -83.0)
        packet.get_time.return_value = FIX
        gpsd = mock.MagicMock()
        gpsd.get_current.return_value = packet
        self.module = fresh_import(self, 'devices.uartnmeagps', {'gpsd': gpsd})
        self.storage = mock.Mock()
        return self.module.UartNmeaGps(remotestorage=None, localstorage=self.storage, timesource=Clock(),
                                       interval=interval, true_time=true_time)

    def test_a_fix_gives_its_time_in_utc(self):
        true_time = mock.Mock()
        self.assertFalse(self.make(true_time=true_time).publish())
        true_time.gps_fix.assert_called_once_with(FIX_UTC)

    def test_no_fix_no_time(self):
        true_time = mock.Mock()
        self.make(mode=1, true_time=true_time).publish()
        true_time.gps_fix.assert_not_called()

    def test_without_a_true_time_it_works_as_before(self):
        self.assertFalse(self.make().publish())
        self.assertTrue(self.storage.writejson.called)

    def test_the_clock_is_stepped_only_when_it_is_off_by_more_than_the_interval(self):
        gps = self.make(interval=60)
        with mock.patch.object(self.module.os, 'system') as system, \
             mock.patch.object(self.module.time, 'time', return_value=FIX_UTC.timestamp() + 30):
            gps.publish()
            system.assert_not_called()
        gps = self.make(interval=60)
        with mock.patch.object(self.module.os, 'system') as system, \
             mock.patch.object(self.module.time, 'time', return_value=FIX_UTC.timestamp() - 86400):
            gps.publish()
            system.assert_called_once_with('chronyc makestep')


class TestAdafruitGps(unittest.TestCase):

    def test_a_fix_gives_its_time_in_utc(self):
        reader = mock.Mock(has_fix=True, timestamp_utc=FIX.timetuple(), latitude=40.0, longitude=-83.0,
                           altitude_m=200.0)
        adafruit_gps = mock.MagicMock()
        adafruit_gps.GPS_GtopI2C.return_value = reader
        module = fresh_import(self, 'devices.gps', {'board': mock.MagicMock(), 'adafruit_gps': adafruit_gps})
        true_time = mock.Mock()
        gps = module.Gps(remotestorage=None, localstorage=mock.Mock(), timesource=Clock(), true_time=true_time)
        self.assertFalse(gps.publish())
        true_time.gps_fix.assert_called_once_with(FIX_UTC)
        self.assertEqual(calendar.timegm(FIX.timetuple()), FIX_UTC.timestamp())


class TestTheTimeReachesStoredReadings(unittest.TestCase):

    def test_a_fix_dates_readings_taken_before_it(self):
        """End to end: a reading marked before the clock is set, then a GPS
        fix: settle() writes the fix's time, less the seconds between them."""
        import json
        import os
        import tempfile
        import reading_times
        from localstorage.localsqlite import LocalSqlite

        since_boot = [100.0]
        true_time = reading_times.TrueTime('', synchronized=lambda: False, boot=lambda: 'boot-now',
                                           since_boot=lambda: since_boot[0])
        reading_times._unsettled = True
        self.addCleanup(setattr, reading_times, '_unsettled', True)
        with tempfile.TemporaryDirectory() as folder, LocalSqlite(os.path.join(folder, 'data.db')) as storage:
            storage.writejson({'point': 'SEN5X', 'field': 'pm2.5_ug_m3', 'value': 1.0,
                               'time': '2026-12-16T10:00:00+00:00',
                               reading_times.MARK: {'boot': 'boot-now', 'since_boot': 100.0}})
            since_boot[0] = 190.0
            self.assertTrue(true_time.gps_fix(FIX))
            self.assertEqual(reading_times.settle(storage, true_time), (1, 0))
            stored = json.loads(storage.getbatch(1)[0][1])
        self.assertEqual(datetime.datetime.fromisoformat(stored['time']), FIX_UTC - datetime.timedelta(seconds=90))
        self.assertNotIn(reading_times.MARK, stored)


if __name__ == '__main__':
    unittest.main()
