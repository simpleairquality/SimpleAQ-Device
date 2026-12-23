"""Readings taken before the clock was set get their true time at upload."""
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


class TestPrepare(unittest.TestCase):

  def test_readings_without_a_mark_go_as_they_are(self):
    rows = [row(1, reading()), (2, 'not json')]
    true_time = FakeTrueTime(None)
    self.assertEqual(reading_times.prepare(rows, true_time), ([rows[0][1], 'not json'], [1, 2], []))
    self.assertEqual(true_time.asked, 0)   # nothing to date: the server isn't asked

  def test_a_marked_reading_from_this_boot_gets_its_true_time(self):
    # Taken 600 s after boot; the true time was TRUE_NOW at 4200 s after boot.
    rows = [row(7, reading(mark={'boot': BOOT, 'since_boot': 600.0}))]
    to_send, sent, dropped = reading_times.prepare(rows, FakeTrueTime((TRUE_NOW, 4200.0)))
    self.assertEqual((sent, dropped), ([7], []))
    self.assertEqual(taken_at(to_send[0]), TRUE_NOW - datetime.timedelta(hours=1))
    self.assertNotIn(reading_times.MARK, json.loads(to_send[0]))
    self.assertEqual(json.loads(to_send[0])['value'], 1.0)

  def test_one_from_an_earlier_boot_is_dropped(self):
    rows = [row(3, reading(mark={'boot': 'boot-before', 'since_boot': 600.0})), row(4, reading())]
    to_send, sent, dropped = reading_times.prepare(rows, FakeTrueTime((TRUE_NOW, 4200.0)))
    self.assertEqual((len(to_send), sent, dropped), (1, [4], [3]))

  def test_marked_readings_wait_while_the_time_cant_be_learnt(self):
    rows = [row(1, reading(mark={'boot': BOOT, 'since_boot': 1.0})), row(2, reading()),
            row(3, reading(mark={'boot': 'boot-before', 'since_boot': 1.0}))]
    true_time = FakeTrueTime(None)
    to_send, sent, dropped = reading_times.prepare(rows, true_time)
    self.assertEqual((to_send, sent, dropped), ([rows[1][1]], [2], []))
    self.assertEqual(true_time.asked, 1)

  def test_without_a_date_from_the_server_they_go_with_the_times_they_have(self):
    rows = [row(1, reading(mark={'boot': 'boot-before', 'since_boot': 1.0}))]
    to_send, sent, dropped = reading_times.prepare(rows, FakeTrueTime(reading_times.TrueTime.AS_THEY_ARE))
    self.assertEqual((sent, dropped), ([1], []))
    self.assertEqual(json.loads(to_send[0]), reading())

  def test_a_reference_learnt_before_the_reading_works_too(self):
    # The server's time was learnt at 100 s; the reading was taken at 160 s.
    rows = [row(1, reading(mark={'boot': BOOT, 'since_boot': 160.0}))]
    to_send, _, _ = reading_times.prepare(rows, FakeTrueTime((TRUE_NOW, 100.0)))
    self.assertEqual(taken_at(to_send[0]), TRUE_NOW + datetime.timedelta(seconds=60))

  def test_a_broken_mark_is_dropped_not_raised(self):
    rows = [row(1, reading(mark={'boot': BOOT})), row(2, reading(mark={'boot': BOOT, 'since_boot': 'x'}))]
    self.assertEqual(reading_times.prepare(rows, FakeTrueTime((TRUE_NOW, 1.0))), ([], [], [1, 2]))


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


class TestReadingsAreMarked(unittest.TestCase):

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

      to_send, sent, dropped = reading_times.prepare(rows, FakeTrueTime((TRUE_NOW, 650.0)))
      self.assertEqual((sorted(sent), dropped), (sorted(r[0] for r in rows), []))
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

  def test_only_what_was_sent_is_deleted_after_an_upload(self):
    with open(SIMPLEAQ_PY, encoding='utf-8') as f:
      source = f.read()
    self.assertIn('reading_times.prepare(publish_rows, true_time)', source)
    self.assertIn('for row_id in sent_ids:', source)
    self.assertNotIn('for row in publish_rows:\n                  local_storage.deleterecord(row[0])', source)


if __name__ == '__main__':
  unittest.main()
