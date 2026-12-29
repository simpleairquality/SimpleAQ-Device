import os
import time

from absl import logging

import reading_times


class Sensor(object):
  # The same error for the same reading is written at most once in this many
  # seconds, so a sensor that stays broken doesn't add a row per field every
  # cycle to local storage (and to InfluxDB, which keeps them).
  ERROR_REPEAT_S = 600

  def __new__(cls, *args, log_errors=None, **kwargs):
    # Error rows (_try_write_error) are written only by a sensor made with
    # log_errors=True, as simpleaq.py makes them.  The drivers call
    # super().__init__(remotestorage, localstorage, timesource) and don't pass
    # it on, so from December 2024 until this no error row was ever written.
    # It is taken here, from the arguments the driver was made with, whatever
    # its own __init__ passes on.
    instance = super().__new__(cls)
    instance.log_errors = bool(log_errors)
    instance._errors_written = {}
    return instance

  def __init__(self, remotestorage, localstorage, timesource, log_errors=None, **kwargs):
    self.remotestorage = remotestorage
    self.localstorage = localstorage
    self.timesource = timesource
    if log_errors is not None:
      self.log_errors = bool(log_errors)

  # Even though we never explicitly create rows, InfluxDB assigns a type
  # when a row is first written.  Apparently, sometimes intended float values are incorrectly
  # interpreted as a int and changing field types after the fact is hard.
  # So let's avoid that hassle entirely.
  def _make_ints_to_float(self, value):
    if isinstance(value, int):
      return float(value)
    return value

  # The reading's time, and while the clock isn't set, the mark that lets the
  # upload put the true time on it later (see reading_times.py).
  def _stamped(self, data_json):
    data_json['time'] = self.timesource.get_time()
    get_mark = getattr(self.timesource, 'get_mark', None)
    mark = get_mark() if callable(get_mark) else None
    if isinstance(mark, dict):
      data_json[reading_times.MARK] = mark
    return data_json

  def _try_write_error(self, point, field, error):
    if self.name == 'System':
      error_field = 'error'
    else:
      error_field = 'message'

    if self.log_errors and self._new_error(point, field, error):
      try:
        data_json = self._stamped({
            'point': point,
            'field': field,
            error_field: str(error),
        })

        self.localstorage.writejson(data_json);
      except Exception as backup_err:
        logging.error("Error saving data to local disk: " + str(backup_err))

  def _new_error(self, point, field, error):
    """False if this error for this reading was written less than
    ERROR_REPEAT_S ago; otherwise True, and the time is remembered."""
    written = getattr(self, '_errors_written', None)
    if written is None:
      written = self._errors_written = {}
    key = (point, field, str(error))
    now = time.monotonic()
    last = written.get(key)
    if last is not None and now - last < self.ERROR_REPEAT_S:
      return False
    written[key] = now
    return True

  def _try_write(self, point, field, value):
    # Always save to disk first.
    try:
      data_json = self._stamped({
          'point': point,
          'field': field,
          'value': self._make_ints_to_float(value),
      })

      self.localstorage.writejson(data_json);

      return False
    except Exception as backup_err:
      # Something has truly gone sideways.  We can't even write backup data.
      logging.error("Error saving data to local disk: " + str(backup_err))
      return self.name

  def __enter__(self):
    pass

  def __exit__(self, exception_type, exception_value, traceback):
    pass
