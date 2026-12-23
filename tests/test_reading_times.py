"""Readings taken before the clock was set get their true time as soon as it
is known, in local storage."""
import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

# The repository root, not this folder: tests/devices must not be found as
# the firmware's `devices` package.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import reading_times
from devices.sensor import Sensor
from localstorage.localsqlite import LocalSqlite
from tests.simpleaq_stubs import SIMPLEAQ_PY
from timesources.synctimesource import SyncTimeSource
from timesources.systemtimesource import SystemTimeSource

UTC = datetime.timezone.utc
BOOT = 'boot-now'
TRUE_NOW = datetime.datetime(2026, 12, 22, 21, 0, 0, tzinfo=UTC)


def row(row_id, reading):
  return (row_id, json.dumps(reading))


def reading(time='2026-12-16T10:00:00+00:00', mark=None, value=1.0):
  r = {'point': 'SEN5X', 'field': 'pm2.5_ug_m3', 'value': value, 'time': time}
  if mark is not None:
    r[reading_times.MARK] = mark
  return r


class FakeTrueTime(object):
  boot = BOOT

  def __init__(self, reference):
    self._reference = reference
    self.asked = 0

  def reference(self):
    self.asked += 1
    return self._reference

  def check_clock(self):
    return False


def taken_at(text):
  return datetime.datetime.fromisoformat(json.loads(text)['time'])


class TestMark(unittest.TestCase):

  def test_no_mark_while_the_clock_is_set(self):
    self.assertIsNone(reading_times.mark(synchronized=lambda: True, boot=lambda: BOOT, since_boot=lambda: 5.0))

  def test_the_boot_and_the_seconds_since_it_while_it_is_not(self):
    self.assertEqual(reading_times.mark(synchronized=lambda: False, boot=lambda: BOOT, since_boot=lambda: 5.0004),
                     {'boot': BOOT, 'since_boot': 5.0})

  def test_no_mark_where_there_is_no_boot_id(self):
    self.assertIsNone(reading_times.mark(synchronized=lambda: False, boot=lambda: None, since_boot=lambda: 5.0))

  def test_the_kernel_can_be_asked_here(self):
    self.assertIn(reading_times.clock_synchronized(), (True, False))
    self.assertTrue(reading_times.boot_id())


class Storage(object):
  """Local storage in a temporary SQLite file, as on the Pi."""

  def __init__(self, test, readings):
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    self.db = LocalSqlite(os.path.join(folder.name, 'data.db')).__enter__()
    test.addCleanup(self.db.__exit__, None, None, None)
    for r in readings:
      self.db.writejson(r)

  def rows(self):
    return {row_id: json.loads(text) for row_id, text in self.db.getbatch(1000)}


class SettleTest(unittest.TestCase):

  def setUp(self):
    reading_times._unsettled = True
    self.addCleanup(setattr, reading_times, '_unsettled', True)


class TestSettle(SettleTest):

  def test_a_marked_reading_from_this_boot_gets_its_true_time_in_storage(self):
    # Taken 600 s after boot; the true time was TRUE_NOW at 4200 s after boot.
    storage = Storage(self, [reading(mark={'boot': BOOT, 'since_boot': 600.0}), reading(value=2.0)])
    self.assertEqual(reading_times.settle(storage.db, FakeTrueTime((TRUE_NOW, 4200.0))), (1, 0))
    rows = storage.rows()
    self.assertEqual(datetime.datetime.fromisoformat(rows[1]['time']), TRUE_NOW - datetime.timedelta(hours=1))
    self.assertNotIn(reading_times.MARK, rows[1])
    self.assertEqual(rows[1]['value'], 1.0)
    self.assertEqual(rows[2], reading(value=2.0))

  def test_one_from_an_earlier_boot_is_deleted(self):
    storage = Storage(self, [reading(mark={'boot': 'boot-before', 'since_boot': 600.0}), reading(value=2.0)])
    self.assertEqual(reading_times.settle(storage.db, FakeTrueTime((TRUE_NOW, 4200.0))), (0, 1))
    self.assertEqual(list(storage.rows().values()), [reading(value=2.0)])

  def test_marked_readings_wait_while_the_time_cant_be_learnt(self):
    marked = [reading(mark={'boot': BOOT, 'since_boot': 1.0}), reading(mark={'boot': 'boot-before', 'since_boot': 1.0})]
    storage = Storage(self, marked)
    true_time = FakeTrueTime(None)
    self.assertEqual(reading_times.settle(storage.db, true_time), (0, 0))
    self.assertEqual(storage.rows(), {1: marked[0], 2: marked[1]})
    # Still looked for at the next call.
    reading_times.settle(storage.db, true_time)
    self.assertEqual(true_time.asked, 2)

  def test_without_a_date_from_the_server_they_keep_the_times_they_have(self):
    storage = Storage(self, [reading(mark={'boot': 'boot-before', 'since_boot': 1.0})])
    self.assertEqual(reading_times.settle(storage.db, FakeTrueTime(reading_times.TrueTime.AS_THEY_ARE)), (1, 0))
    self.assertEqual(list(storage.rows().values()), [reading()])

  def test_a_reference_learnt_before_the_reading_works_too(self):
    # The time was learnt at 100 s; the reading was taken at 160 s.
    storage = Storage(self, [reading(mark={'boot': BOOT, 'since_boot': 160.0})])
    reading_times.settle(storage.db, FakeTrueTime((TRUE_NOW, 100.0)))
    self.assertEqual(datetime.datetime.fromisoformat(storage.rows()[1]['time']), TRUE_NOW + datetime.timedelta(seconds=60))

  def test_a_broken_mark_is_deleted_not_raised(self):
    storage = Storage(self, [reading(mark={'boot': BOOT}), reading(mark={'boot': BOOT, 'since_boot': 'x'}), reading(mark='x')])
    self.assertEqual(reading_times.settle(storage.db, FakeTrueTime((TRUE_NOW, 1.0))), (0, 3))
    self.assertEqual(storage.rows(), {})

  def test_a_reading_that_only_mentions_the_mark_is_left_alone(self):
    mention = {'point': 'System', 'field': 'error', 'error': 'log: "clock_unset" seen', 'time': 'T'}
    storage = Storage(self, [mention])
    self.assertEqual(reading_times.settle(storage.db, FakeTrueTime((TRUE_NOW, 1.0))), (0, 0))
    self.assertEqual(storage.rows()[1], mention)

  def test_once_settled_storage_isnt_searched_until_a_new_mark(self):
    storage = Storage(self, [reading(mark={'boot': BOOT, 'since_boot': 1.0})])
    true_time = FakeTrueTime((TRUE_NOW, 1.0))
    reading_times.settle(storage.db, true_time)
    with mock.patch.object(storage.db, 'getmarked') as getmarked:
      self.assertEqual(reading_times.settle(storage.db, true_time), (0, 0))
      getmarked.assert_not_called()
      reading_times.mark(synchronized=lambda: False, boot=lambda: BOOT, since_boot=lambda: 2.0)
      getmarked.return_value = []
      reading_times.settle(storage.db, true_time)
      getmarked.assert_called_once()

  def test_a_failed_write_is_tried_again(self):
    storage = Storage(self, [reading(mark={'boot': BOOT, 'since_boot': 1.0})])
    true_time = FakeTrueTime((TRUE_NOW, 1.0))
    with mock.patch.object(storage.db, 'rewrite', side_effect=OSError('disk')):
      with self.assertRaises(OSError):
        reading_times.settle(storage.db, true_time)
    self.assertEqual(reading_times.settle(storage.db, true_time), (1, 0))


class TestPrepare(unittest.TestCase):

  def test_readings_without_a_mark_go_as_they_are(self):
    rows = [row(1, reading()), (2, 'not json'), row(3, reading(mark=None) | {reading_times.MARK: None})]
    self.assertEqual(reading_times.prepare(rows), ([rows[0][1], 'not json', rows[2][1]], [1, 2, 3], 0))

  def test_marked_readings_are_held_back(self):
    rows = [row(1, reading(mark={'boot': BOOT, 'since_boot': 1.0})), row(2, reading())]
    self.assertEqual(reading_times.prepare(rows), ([rows[1][1]], [2], 1))


class FakeResponse(object):
  def __init__(self, date):
    self.headers = {} if date is None else {'Date': date}


class TestTrueTime(unittest.TestCase):

  def make(self, synchronized=False, server='https://example.org/api/dataupload', answers=None):
    self.clock = {'since_boot': 1000.0}
    self.asked = []
    answers = list(answers or [])

    def ask(url):
      self.asked.append(url)
      return answers.pop(0)

    return reading_times.TrueTime(server, synchronized=lambda: synchronized, boot=lambda: BOOT,
                                  since_boot=lambda: self.clock['since_boot'], now=lambda: TRUE_NOW,
                                  ask_server=ask)

  def test_the_clock_once_it_is_set(self):
    true_time = self.make(synchronized=True)
    self.assertEqual(true_time.reference(), (TRUE_NOW, 1000.0))
    self.assertEqual(self.asked, [])

  def test_else_the_servers_time_learnt_once_an_hour(self):
    later = TRUE_NOW + datetime.timedelta(hours=2)
    true_time = self.make(answers=[TRUE_NOW, later])
    self.assertEqual(true_time.reference(), (TRUE_NOW, 1000.0))
    self.clock['since_boot'] = 4000.0
    self.assertEqual(true_time.reference(), (TRUE_NOW, 1000.0))
    self.assertEqual(len(self.asked), 1)
    self.clock['since_boot'] = 1000.0 + reading_times.SERVER_TIME_MAX_AGE_SEC
    self.assertEqual(true_time.reference(), (later, self.clock['since_boot']))
    self.assertEqual(len(self.asked), 2)

  def test_nothing_while_the_server_cant_be_reached(self):
    true_time = self.make(answers=[None, TRUE_NOW])
    self.assertIsNone(true_time.reference())
    self.assertEqual(true_time.reference(), (TRUE_NOW, 1000.0))

  def test_as_they_are_when_there_is_no_date_or_no_server(self):
    self.assertEqual(self.make(answers=[False]).reference(), reading_times.TrueTime.AS_THEY_ARE)
    self.assertEqual(self.make(server='').reference(), reading_times.TrueTime.AS_THEY_ARE)

  def test_a_gps_fix_before_the_server(self):
    true_time = self.make(answers=[])
    self.assertTrue(true_time.gps_fix(TRUE_NOW))
    self.clock['since_boot'] = 5000.0
    self.assertEqual(true_time.reference(), (TRUE_NOW, 1000.0))
    self.assertEqual(self.asked, [])

  def test_the_latest_gps_fix(self):
    true_time = self.make()
    true_time.gps_fix(TRUE_NOW)
    self.clock['since_boot'] = 1060.0
    true_time.gps_fix(TRUE_NOW + datetime.timedelta(seconds=61))
    self.assertEqual(true_time.reference(), (TRUE_NOW + datetime.timedelta(seconds=61), 1060.0))

  def test_a_gps_time_without_a_zone_is_utc(self):
    true_time = self.make()
    true_time.gps_fix(datetime.datetime(2026, 12, 22, 21, 0, 0))
    self.assertEqual(true_time.reference(), (TRUE_NOW, 1000.0))

  def test_a_gps_time_from_before_the_floor_is_not_used(self):
    # A receiver past a week rollover: 1024 weeks back.
    true_time = self.make(answers=[None])
    self.assertFalse(true_time.gps_fix(TRUE_NOW - datetime.timedelta(weeks=1024)))
    self.assertIsNone(true_time.reference())

  def test_the_clock_wins_while_it_is_set(self):
    synchronized = [False]
    true_time = self.make()
    true_time.synchronized = lambda: synchronized[0]
    true_time.gps_fix(TRUE_NOW - datetime.timedelta(seconds=30))
    synchronized[0] = True
    self.assertEqual(true_time.reference(), (TRUE_NOW, 1000.0))

  def test_the_clock_seen_set_earlier_in_this_boot(self):
    # The kernel calls the clock unset again (chrony lost its sources long
    # ago, say): the time noted while it was set still places readings.
    synchronized = [True]
    true_time = self.make(answers=[])
    true_time.synchronized = lambda: synchronized[0]
    self.assertTrue(true_time.check_clock())
    synchronized[0] = False
    self.clock['since_boot'] = 90000.0
    self.assertEqual(true_time.reference(), (TRUE_NOW, 1000.0))
    self.assertEqual(self.asked, [])


class TestServerTime(unittest.TestCase):

  def test_the_date_of_the_answer(self):
    head = mock.Mock(return_value=FakeResponse('Tue, 22 Dec 2026 21:00:00 GMT'))
    self.assertEqual(reading_times.server_time('https://example.org/x', head=head), TRUE_NOW)
    head.assert_called_once_with('https://example.org/x', timeout=10, allow_redirects=False)

  def test_none_without_an_answer(self):
    head = mock.Mock(side_effect=requests.ConnectionError('offline'))
    self.assertIsNone(reading_times.server_time('https://example.org/x', head=head))

  def test_false_without_a_usable_date(self):
    for date in (None, 'yesterday', 'Tue, 22 Dec 2026 21:00:00'):
      head = mock.Mock(return_value=FakeResponse(date))
      self.assertIs(reading_times.server_time('https://example.org/x', head=head), False, date)


class Probe(Sensor):
  name = 'Probe'


class TestReadingsAreMarked(SettleTest):

  def test_through_local_storage_to_the_upload(self):
    """A sensor's reading taken before the clock is set, stored, then readied
    for upload once the clock is set: it goes with its true time."""
    with tempfile.TemporaryDirectory() as folder, LocalSqlite(os.path.join(folder, 'data.db')) as storage:
      timesource = SyncTimeSource()
      with mock.patch.object(reading_times, 'clock_synchronized', return_value=False), \
           mock.patch.object(reading_times, 'boot_id', return_value=BOOT), \
           mock.patch.object(reading_times, 'seconds_since_boot', return_value=50.0):
        timesource.set_time(datetime.datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC))
        Probe(None, storage, timesource, log_errors=True)._try_write('Probe', 'value', 3)
        Probe(None, storage, timesource, log_errors=True)._try_write_error('Probe', 'value', 'loose cable')
      timesource.set_time(datetime.datetime(2026, 12, 22, 21, 0, 0, tzinfo=UTC))
      with mock.patch.object(reading_times, 'clock_synchronized', return_value=True):
        Probe(None, storage, timesource, log_errors=True)._try_write('Probe', 'value', 4)

      rows = storage.getbatch(10)
      stored = {json.loads(text)['value'] if 'value' in json.loads(text) else 'error': json.loads(text) for _, text in rows}
      self.assertEqual(stored[3][reading_times.MARK], {'boot': BOOT, 'since_boot': 50.0})
      self.assertIn(reading_times.MARK, stored['error'])
      self.assertNotIn(reading_times.MARK, stored[4])

      self.assertEqual(reading_times.prepare(rows)[2], 2)   # held back
      self.assertEqual(reading_times.settle(storage, FakeTrueTime((TRUE_NOW, 650.0))), (2, 0))
      to_send, sent, held = reading_times.prepare(storage.getbatch(10))
      self.assertEqual((sorted(sent), held), (sorted(r[0] for r in rows), 0))
      times = sorted(taken_at(text) for text in to_send)
      self.assertEqual(times, [TRUE_NOW - datetime.timedelta(seconds=600)] * 2 + [TRUE_NOW])

  def test_the_system_time_source_marks_too(self):
    with mock.patch.object(reading_times, 'mark', return_value={'boot': BOOT, 'since_boot': 1.0}):
      self.assertEqual(SystemTimeSource().get_mark(), {'boot': BOOT, 'since_boot': 1.0})

  def test_a_time_source_without_marks_is_fine(self):
    class Plain(object):
      def get_time(self):
        return '2026-12-22T21:00:00+00:00'

    written = []
    storage = mock.Mock(writejson=written.append)
    self.assertFalse(Probe(None, storage, Plain())._try_write('Probe', 'value', 1))
    self.assertNotIn(reading_times.MARK, written[0])


class TestTheLoopUsesIt(unittest.TestCase):

  def setUp(self):
    with open(SIMPLEAQ_PY, encoding='utf-8') as f:
      self.source = f.read()

  def test_only_what_was_sent_is_deleted_after_an_upload(self):
    self.assertIn('reading_times.prepare(publish_rows)', self.source)
    self.assertIn('for row_id in sent_ids:', self.source)
    self.assertNotIn('for row in publish_rows:\n                  local_storage.deleterecord(row[0])', self.source)

  def test_storage_is_settled_before_each_upload(self):
    self.assertLess(self.source.index('reading_times.settle(local_storage, true_time)'),
                    self.source.index('publish_rows = local_storage.getbatch('))

  def test_the_sensors_are_given_the_true_time(self):
    self.assertIn('true_time=true_time)', self.source)


if __name__ == '__main__':
  unittest.main()
