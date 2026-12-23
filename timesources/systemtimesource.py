import datetime

import reading_times

from . import TimeSource

class SystemTimeSource(TimeSource): 
  def __init__(self):
    pass

  def set_time(self, time):
    pass

  def get_time(self):
    return datetime.datetime.now().astimezone().isoformat()

  def get_mark(self):
    return reading_times.mark()
