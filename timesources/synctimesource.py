import datetime

import reading_times

from . import TimeSource

class SyncTimeSource(TimeSource): 
  def __init__(self):
    self.time = None
    self.mark = None

  def set_time(self, time):
    self.time = time
    self.mark = reading_times.mark()

  def get_time(self):
    if self.time is None:
      self.set_time(datetime.datetime.now())
 
    return self.time.astimezone().isoformat()

  def get_mark(self):
    return self.mark
