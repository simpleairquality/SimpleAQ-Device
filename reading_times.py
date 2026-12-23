"""The right time for readings taken before the Pi's clock was set.

A Raspberry Pi has no clock that keeps time while it is off.  Until chrony sets
the clock, from the internet or a GPS, the system time is whatever
fake-hwclock saved last (on a new card, the day the image was built), so
readings taken then carry a wrong time.  A never-set-up Pi that had been on for
a while uploaded readings stamped five days in the past when it was set up.

So a reading taken while the clock isn't set is marked with the boot it was
taken in and the seconds since that boot (a count the wrong clock doesn't
touch).  As soon as the true time on this boot is known, settle() writes each
marked reading's true time into local storage and takes the mark off, so the
reading keeps it through a power cut.  The true time comes from the clock once
chrony has set it, else from a GPS fix, else from the Date of the server's
answer.  A marked reading from an earlier boot can't be placed in time, so it
is dropped.  While the true time can't be learnt (no GPS fix and no network),
marked readings wait in local storage and aren't uploaded.
"""
import ctypes
import ctypes.util
import datetime
import email.utils
import json
import time

import requests
from absl import logging

# The key of the mark in a stored reading.  It never reaches the server.
MARK = 'clock_unset'

# adjtimex(2)'s answer when the kernel's clock is not synchronised.
_TIME_ERROR = 5

# How long a time learnt from the server is used before asking again.
SERVER_TIME_MAX_AGE_SEC = 3600

# A GPS time earlier than this is wrong: a receiver that has lost count of GPS
# weeks (a "week rollover") gives a date about 20 years back.
GPS_TIME_FLOOR = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)

_libc = None

# Whether local storage may hold marked readings: at start (from an earlier
# run) and after mark() has given one.  settle() looks only then.
_unsettled = True


def clock_synchronized():
  """Whether the kernel says the clock is synchronised.  chrony tells it once
  it has set the clock (with `rtcsync` in chrony.conf, as on the image).  Where
  the kernel can't be asked, True: readings then keep their times, as before."""
  global _libc
  try:
    if _libc is None:
      _libc = ctypes.CDLL(ctypes.util.find_library('c') or 'libc.so.6', use_errno=True)
    # A zeroed struct timex (modes 0) only reads the state.  512 bytes is more
    # than the struct takes on any architecture.
    state = _libc.adjtimex(ctypes.create_string_buffer(512))
  except (OSError, AttributeError):
    return True
  return state != _TIME_ERROR


def boot_id():
  """This boot's id, or None where there is none (not Linux)."""
  try:
    with open('/proc/sys/kernel/random/boot_id') as f:
      return f.read().strip() or None
  except OSError:
    return None


def seconds_since_boot():
  return time.clock_gettime(time.CLOCK_BOOTTIME)


def mark(synchronized=None, boot=None, since_boot=None):
  """The mark for a reading taken now, or None when the clock is set."""
  global _unsettled
  if (synchronized or clock_synchronized)():
    return None
  this_boot = (boot or boot_id)()
  if not this_boot:
    return None
  _unsettled = True
  return {'boot': this_boot, 'since_boot': round((since_boot or seconds_since_boot)(), 3)}


def server_time(url, head=requests.head):
  """The time in the Date of `url`'s answer, as an aware datetime.
  None when there was no answer; False when the answer had no usable Date."""
  try:
    response = head(url, timeout=10, allow_redirects=False)
  except requests.RequestException:
    return None
  try:
    when = email.utils.parsedate_to_datetime(response.headers.get('Date') or '')
  except (TypeError, ValueError):
    return False
  if when is None or when.tzinfo is None:
    return False
  return when


class TrueTime(object):
  """The true time on this boot, when it can be learnt."""

  # reference() when the server answered without a Date: send marked readings
  # with the times they have, as before.
  AS_THEY_ARE = 'as they are'

  def __init__(self, server_url, synchronized=clock_synchronized, boot=boot_id,
               since_boot=seconds_since_boot, now=None, ask_server=server_time):
    self.server_url = server_url
    self.synchronized = synchronized
    self.boot = boot()
    self.since_boot = since_boot
    self.now = now or (lambda: datetime.datetime.now().astimezone())
    self.ask_server = ask_server
    # Each a (true time, seconds since boot at that time) pair, or None.
    self.from_clock = None    # when the clock was last seen set
    self.from_gps = None      # the last GPS fix
    self.from_server = None   # the server's answer

  def check_clock(self):
    """Whether the clock is set.  While it is, the time is noted, so readings
    can still be placed if the kernel later calls the clock unset."""
    if self.synchronized():
      self.from_clock = (self.now(), self.since_boot())
      return True
    return False

  def gps_fix(self, when):
    """Takes the time of a GPS fix made just now: an aware datetime, or a
    naive one in UTC (as gpsd-py3 and adafruit_gps give it).  Returns whether
    it was used."""
    if when.tzinfo is None:
      when = when.replace(tzinfo=datetime.timezone.utc)
    if when < GPS_TIME_FLOOR:
      logging.warning('Not using the GPS time {}: it is earlier than any true time.'.format(when.isoformat()))
      return False
    if self.from_gps is None:
      logging.info('The GPS gave the time {}.'.format(when.isoformat()))
    self.from_gps = (when, self.since_boot())
    return True

  def reference(self):
    """(a true time, the seconds since boot at that time); AS_THEY_ARE; or
    None while the true time can't be learnt."""
    if self.check_clock():
      return self.from_clock
    known = [pair for pair in (self.from_gps, self.from_clock) if pair]
    if known:
      return max(known, key=lambda pair: pair[1])
    if self.from_server and self.since_boot() - self.from_server[1] < SERVER_TIME_MAX_AGE_SEC:
      return self.from_server
    if not self.server_url:
      return self.AS_THEY_ARE
    when = self.ask_server(self.server_url)
    if when is None:
      return None
    if when is False:
      return self.AS_THEY_ARE
    self.from_server = (when, self.since_boot())
    logging.info('The clock is not set; using the time of the server\'s answer for readings taken meanwhile.')
    return self.from_server


def placed(stamp, reference, boot):
  """The true time a reading with this mark was taken, by `reference` (a pair
  from TrueTime.reference()), or None when it can't be placed: it is from
  another boot, or the mark is broken."""
  if not isinstance(stamp, dict) or stamp.get('boot') != boot:
    return None
  when, at = reference
  try:
    return when - datetime.timedelta(seconds=at - float(stamp['since_boot']))
  except (KeyError, TypeError, ValueError):
    return None


def settle(storage, true_time):
  """Once the true time is known, writes it into each marked reading in local
  storage and takes the mark off, so the reading keeps it through a power cut,
  and deletes marked readings from earlier boots.  While it isn't known, does
  nothing: the readings wait (prepare() holds them back from the upload).

  Returns (dated, dropped): how many readings got their true time, and how
  many were deleted."""
  global _unsettled
  if not _unsettled:
    true_time.check_clock()
    return 0, 0
  reference = true_time.reference()
  if reference is None:
    return 0, 0
  replaced, dropped = [], []
  for row_id, text in storage.getmarked(MARK):
    try:
      reading = json.loads(text)
    except ValueError:
      continue
    if not isinstance(reading, dict) or MARK not in reading:
      continue
    stamp = reading.pop(MARK)
    if stamp and reference != TrueTime.AS_THEY_ARE:
      taken = placed(stamp, reference, true_time.boot)
      if taken is None:
        dropped.append(row_id)
        continue
      reading['time'] = taken.astimezone().isoformat()
    replaced.append((row_id, json.dumps(reading)))
  if replaced or dropped:
    storage.rewrite(replaced, dropped)
  _unsettled = False
  return len(replaced), len(dropped)


def is_marked(text):
  """Whether a stored reading (JSON text) still waits for its true time."""
  try:
    reading = json.loads(text)
  except ValueError:
    return False
  return isinstance(reading, dict) and bool(reading.get(MARK))


def prepare(rows):
  """Readies rows from local storage, (id, JSON text) pairs, for an upload.

  Returns (to_send, sent_ids, held): the JSON texts to upload, the ids to
  delete once the upload succeeds, and how many readings wait for their true
  time (settle() dates them once it is known) and so are in neither."""
  to_send, sent_ids, held = [], [], 0
  for row_id, text in rows:
    if is_marked(text):
      held += 1
      continue
    to_send.append(text)
    sent_ids.append(row_id)
  return to_send, sent_ids, held
