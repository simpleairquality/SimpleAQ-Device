#!/usr/bin/env python3
import gpsd

import datetime
import dotenv
import os
import time
import sys
from pathlib import Path
from absl import logging
from . import Sensor
from . import gps_speed

# gpsd starts with the Pi, but can take a while to see the GPS: it starts at
# 9600 baud, and a GPS that talks at another speed went unseen for a quarter of
# an hour or more after power-on.  The check for a GPS came long before that,
# and a unit with a GPS ran without it until the program next restarted.  So
# the check now waits for gpsd, and finds the GPS's speed for it if gpsd hasn't
# recognised the GPS within GPSD_RECOGNISE_SEC (gps_speed.py).  With no GPS
# (none fitted, the GPS has failed, or gpsd isn't running), the GPS is left
# out, and chrony sets the clock from the internet's time servers (NTP) alone:
# see chrony.conf.  The wait ends when the Pi has been up GPSD_BOOT_WAIT_SEC.
# A unit with the Adafruit PA1010D on I2C (devices/gps.py) asks gpsd once,
# without waiting or looking for a speed: its GPS is the PA1010D.
GPSD_BOOT_WAIT_SEC = 120
# How long gpsd may have the port open without recognising the GPS before
# the GPS's speed is looked for.  At the right speed, gpsd needs a second.
GPSD_RECOGNISE_SEC = 6
# How often to ask gpsd again while waiting.
GPSD_RETRY_SEC = 2
# The longest a call to gpsd may take, so a stuck gpsd can't hold up readings.
GPSD_TIMEOUT_SEC = 10


class NoGpsError(Exception):
  pass


def seconds_since_boot():
  return time.clock_gettime(time.CLOCK_BOOTTIME)


def _disconnect():
  """Closes gpsd-py3's connection to gpsd, if it has one."""
  for name in ('gpsd_stream', 'gpsd_socket'):
    connection = getattr(gpsd, name, None)
    if connection is not None:
      try:
        connection.close()
      except Exception:
        pass
      setattr(gpsd, name, None)


def _connect():
  _disconnect()
  gpsd.connect()
  # gpsd-py3 would wait for gpsd's answer for ever.
  connection = getattr(gpsd, 'gpsd_socket', None)
  if connection is not None:
    connection.settimeout(GPSD_TIMEOUT_SEC)


def _find_gps_speed():
  """Gives gpsd the GPS's port at the GPS's speed.

  Returns True if it did, False if it couldn't look, and raises NoGpsError if
  no common speed carries NMEA.
  """
  try:
    ports = gps_speed.unrecognised_ports()
    if not ports:
      return False
    speed = gps_speed.give_gpsd_port_at_gps_speed(ports[0])
  except Exception as err:
    logging.warning('Could not look for the GPS\'s speed: {}'.format(err))
    return False
  if speed is None:
    raise NoGpsError('No GPS talks on {} at any common speed.'.format(ports[0]))
  logging.info('The GPS on {} talks at {} baud: gave gpsd the port at that speed.'.format(ports[0], speed))
  return True


def wait_for_gpsd(since_boot=None, sleep=None, patient=True):
  """Connects to gpsd and returns its first report on the GPS.

  Until the Pi has been up GPSD_BOOT_WAIT_SEC, waits for gpsd to start and to
  see the GPS, and finds the GPS's speed for gpsd if it needs that.  If gpsd
  hasn't seen the GPS by then, or no speed has NMEA, raises.  If not
  `patient`, asks once.
  """
  since_boot = since_boot or seconds_since_boot
  sleep = sleep or time.sleep
  deadline = GPSD_BOOT_WAIT_SEC if patient else 0
  connected = False
  waited = False
  unseen_since = None
  looked = not patient
  while True:
    try:
      if not connected:
        _connect()
        connected = True
      packet = gpsd.get_current()
      if waited:
        logging.info('gpsd saw the GPS {:.0f} s after the Pi started.'.format(since_boot()))
      return packet
    except Exception as err:
      # "GPS not active" means gpsd is running but hasn't recognised a GPS.
      # After any other error, ask again on a new connection.
      if not isinstance(err, UserWarning):
        connected = False
      elif not looked:
        if unseen_since is None:
          unseen_since = since_boot()
        # Well after power-on gpsd has had its time: look at once.
        late = since_boot() + GPSD_RETRY_SEC > deadline
        if late or since_boot() - unseen_since >= GPSD_RECOGNISE_SEC:
          looked = True
          try:
            if _find_gps_speed():
              connected = False
              deadline = max(deadline, since_boot() + GPSD_RECOGNISE_SEC)
              continue
          except NoGpsError:
            _disconnect()
            raise
      if since_boot() + GPSD_RETRY_SEC > deadline:
        _disconnect()
        raise
      if not waited:
        logging.info('Waiting for gpsd to see the GPS ({}), for up to {:.0f} s.'.format(
            err, deadline - since_boot()))
        waited = True
      sleep(GPSD_RETRY_SEC)


class UartNmeaGps(Sensor):
  def __init__(self, remotestorage, localstorage, timesource, interval=None, send_last_known_gps=False, env_file=None, true_time=None, detected=(), **kwargs):
    super().__init__(remotestorage, localstorage, timesource)
    # Stream represents our connection to the UART.
    self.timesource = timesource
    # reading_times.TrueTime: readings taken before the clock was set are
    # dated by the GPS's time.
    self.true_time = true_time
    self.has_transmitted_device_info = False
    self.name = "UARTNMEAGPS"
    self.has_set_time = False

    # If available, we will save last known GPS coordinates to environment variables.
    self.env_file = env_file
    self.send_last_known_gps = send_last_known_gps

    # Seed last_latitude and last_longitude from the environment variable, if available.
    self.interval = interval

    self.last_known_latitude = os.getenv('last_latitude')
    self.last_known_longitude = os.getenv('last_longitude')

    # Devices found so far, while the program looks for them.
    has_i2c_gps = 'gps' in detected
    try:
      wait_for_gpsd(patient=not has_i2c_gps)
      self.connected = True
    except Exception as err:
      logging.error("UARTNMEAGPS could not connect to GPSD: {}".format(str(err)))
      if has_i2c_gps:
        logging.info("No UART GPS: this unit's GPS is the Adafruit PA1010D on I2C.")
      else:
        logging.warning("No GPS through gpsd, so chrony has only the internet's time servers (NTP) to set the clock by.")
      raise Exception("UARTNMEAGPS could not connect to GPSD: {}".format(str(err)))

  def publish(self):
    logging.info('Publishing GPS data')

    result = False
    # Whether this reading's position has been written, live or last-known.
    position_written = False
    try:
      if not self.has_transmitted_device_info:
        try:
          result = self._try_write('GPS', 'Model', 'Generic UART NMEA/UBX GPS') or result
          self.has_transmitted_device_info = True
        except Exception as err:
          self._try_write_error('GPS', 'Model', str(err))
          raise err

      try:
        if not self.connected:
          _connect()
          self.connected = True
        packet = gpsd.get_current()
      except Exception:
        # The GPS has failed or gpsd has restarted: connect afresh next time.
        # Meanwhile chrony keeps the clock from the internet (NTP).
        self.connected = False
        _disconnect()
        raise

      # See if we actually have a fix.
      if packet.mode >= 2:

        # 3D fix.
        if packet.mode == 3:
          # Write altitude
          try:
            result = self._try_write('GPS', 'altitude_meters', packet.altitude()) or result
          except Exception as err:
            self._try_write_error('GPS', 'altitude_meters', str(err))
            raise err

        # See if we have latitude and longitude
        latitude, longitude = packet.position()

        # Write latitude and longitude
        try:
          result = self._try_write('GPS', 'latitude_degrees', latitude) or result
        except Exception as err:
          self._try_write_error('GPS', 'latitude_degrees', str(err))
          raise err

        try:
          result = self._try_write('GPS', 'longitude_degrees', longitude) or result
        except Exception as err:
          self._try_write_error('GPS', 'longitude_degrees', str(err))
          raise err

        result = self._try_write('GPS', 'last_known_gps_reading', 0) or result
        position_written = True

        # Then save them as the last-known position.  This used to come first,
        # so that when the environment file couldn't be written the fix was
        # lost too (issue #91).
        self.last_known_latitude = latitude
        self.last_known_longitude = longitude
        self._save_last_known(latitude, longitude)

        # The fix's time.  gpsd-py3 gives it in UTC, without a time zone.
        gps_time = packet.get_time(local_time=False).replace(tzinfo=datetime.timezone.utc)
        if self.true_time:
          self.true_time.gps_fix(gps_time)

        # Update time if needed.
        if gps_time:
          if self.interval:
            epoch_seconds = gps_time.timestamp()

            if abs(time.time() - epoch_seconds) > self.interval:
              logging.warning(
                  'System clock (epoch ' + str(time.time()) + ') is very different from GPS time ' + datetime.datetime.fromtimestamp(epoch_seconds).isoformat() +
                              ' (epoch ' + str(epoch_seconds) + '). This differs by ' + str(abs(time.time() - epoch_seconds)) + ', exceeding our data interval.  Jumping time.')

              os.system('chronyc makestep')

              self.timesource.set_time(datetime.datetime.now())
              self.has_set_time = True
      else:
        logging.warning("UARTNMEAGPS had no fix data available.")

        # If available, send the last-known GPS
        result = self._send_last_known() or result
        position_written = True

    except Exception as err:
      logging.error("Error getting data from GPS.  Is this sensor correctly installed and the cable attached tightly:  " + str(err));
      result = self.name
      # gpsd has gone away, or the fix couldn't be read: the device hasn't
      # moved for that, so say where it was last known to be, as when there's
      # no fix (issue #91).  The error is still reported.
      if not position_written:
        self._send_last_known()

    return result

  def _send_last_known(self):
    """Writes the last-known position, marked as last-known, if that is wanted
    and there is one.  Returns what _try_write returns, and never raises."""
    if not self.send_last_known_gps:
      return False
    try:
      latitude = float(self.last_known_latitude)
      longitude = float(self.last_known_longitude)
    except (TypeError, ValueError):
      # None yet (None, or ''), or the environment file has something else.
      return False
    result = self._try_write('GPS', 'latitude_degrees', latitude)
    result = self._try_write('GPS', 'longitude_degrees', longitude) or result
    result = self._try_write('GPS', 'last_known_gps_reading', 1) or result
    return result

  def _save_last_known(self, latitude, longitude):
    """Saves the position in the environment file, for after a restart."""
    if not self.env_file:
      return
    try:
      dotenv.set_key(self.env_file, 'last_latitude', str(latitude))
      dotenv.set_key(self.env_file, 'last_longitude', str(longitude))
    except Exception as err:
      logging.warning('Could not save the last-known position: {}'.format(err))
