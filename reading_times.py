"""The right time for readings taken before the Pi's clock was set.

A Raspberry Pi has no clock that keeps time while it is off.  Until chrony sets
the clock, from the internet or a GPS, the system time is whatever
fake-hwclock saved last (on a new card, the day the image was built), so
readings taken then carry a wrong time.  A never-set-up Pi that had been on for
a while uploaded readings stamped five days in the past when it was set up.

So a reading taken while the clock isn't set is marked with the boot it was
taken in and the seconds since that boot (a count the wrong clock doesn't
touch).  Before an upload, once the true time is known (from the clock, when
chrony has set it, or else from the Date of the server's answer), a marked
reading from this boot gets its true time back.  A marked reading from an
earlier boot can't be placed in time, so it is dropped.  While the true time
can't be learnt (no network), marked readings wait in local storage, as they
would for the upload anyway.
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

_libc = None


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
  if (synchronized or clock_synchronized)():
    return None
  this_boot = (boot or boot_id)()
  if not this_boot:
    return None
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
    self.from_server = None   # (time, seconds since boot) learnt from the server

  def reference(self):
    """(a true time, the seconds since boot at that time); AS_THEY_ARE; or
    None while the true time can't be learnt."""
    if self.synchronized():
      return (self.now(), self.since_boot())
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


def prepare(rows, true_time):
  """Readies rows from local storage, (id, JSON text) pairs, for an upload.

  Returns (to_send, sent_ids, dropped_ids): the JSON texts to upload, the ids
  to delete once the upload succeeds, and the ids of readings that can't be
  placed in time, to delete now.  Readings that wait are in none of them."""
  to_send, sent_ids, dropped_ids = [], [], []
  reference = 'not asked'
  for row_id, text in rows:
    try:
      reading = json.loads(text)
      stamp = reading.get(MARK) if isinstance(reading, dict) else None
    except ValueError:
      stamp = None
    if not stamp:
      to_send.append(text)
      sent_ids.append(row_id)
      continue

    if reference == 'not asked':
      reference = true_time.reference()
    if reference is None:
      continue
    del reading[MARK]
    if reference != TrueTime.AS_THEY_ARE:
      if not isinstance(stamp, dict) or stamp.get('boot') != true_time.boot:
        dropped_ids.append(row_id)
        continue
      when, at = reference
      try:
        taken = when - datetime.timedelta(seconds=at - float(stamp['since_boot']))
      except (KeyError, TypeError, ValueError):
        dropped_ids.append(row_id)
        continue
      reading['time'] = taken.astimezone().isoformat()
    to_send.append(json.dumps(reading))
    sent_ids.append(row_id)
  return to_send, sent_ids, dropped_ids
