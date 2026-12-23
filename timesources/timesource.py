from abc import ABC, abstractmethod

class TimeSource(ABC): 
  def __init__(self):
    pass

  @abstractmethod
  def set_time(self, time):
    pass

  @abstractmethod
  def get_time(self):
    pass

  def get_mark(self):
    """reading_times' mark for a reading stamped with get_time(): None
    when the clock is set."""
    return None
