#!/usr/bin/env python3

import contextlib
import datetime
import json
import os
import time
import RPi.GPIO as GPIO
import subprocess

from absl import app, flags, logging

import dotenv

from devices.system import System
from devices.bme688 import Bme688
from devices.bmp3xx import Bmp3xx
from devices.gps import Gps
from devices.pm25 import Pm25
from devices.sen5x import Sen5x
from devices.sen6x import Sen6x
from devices.dfrobot_multigassensor import DFRobotMultiGas00 
from devices.dfrobot_multigassensor import DFRobotMultiGas01
from devices.dfrobot_multigassensor import DFRobotMultiGas10
from devices.dfrobot_multigassensor import DFRobotMultiGas11
from devices.pcbartists_decibel import PCBArtistsDecibel 
from devices.uartnmeagps import UartNmeaGps
from devices.scd4x import Scd4x
from devices.lps28 import Lps28
from devices.lps22 import Lps22

from localstorage.localdummy import LocalDummy
from localstorage.localsqlite import LocalSqlite 
from remotestorage.dummystorage import DummyStorage
from remotestorage.influxstorage import InfluxStorage
from remotestorage.simpleaqstorage import SimpleAQStorage

from home_assistant import HomeAssistantMqtt

from timesources.systemtimesource import SystemTimeSource
from timesources.synctimesource import SyncTimeSource
import reading_times

from sensirion_i2c_driver import LinuxI2cTransceiver

FLAGS = flags.FLAGS
flags.DEFINE_string('env', None, 'Location of an alternate .env file, if desired.')

def do_graceful_reboot():
  if os.path.exists(os.getenv("reboot_status_file")):
    os.remove(os.getenv("reboot_status_file"))
    return True
  return False

# Enumerate the list of supported devices here.
device_map = {
    'system': System,
    'bme688': Bme688,
    'bmp3xx': Bmp3xx,
    # The Adafruit PA1010D on I2C is looked for before a UART GPS: a unit that
    # has it doesn't wait for gpsd (see devices/uartnmeagps.py).
    'gps': Gps,
    'uartnmeagps': UartNmeaGps,
    'pm25': Pm25,
    'sen5x': Sen5x,
    'sen6x': Sen6x,
    'dfrobotmultigas00': DFRobotMultiGas00,
    'dfrobotmultigas01': DFRobotMultiGas01,
    'dfrobotmultigas10': DFRobotMultiGas10,
    'dfrobotmultigas11': DFRobotMultiGas11,
    'pcbartistsdecibel': PCBArtistsDecibel,
    'scd4x': Scd4x,
    'lps28': Lps28,
    # Adafruit LPS22 (product 4633).  It shares the LPS28's addresses; each
    # driver claims only its own chip ID.
    'lps22': Lps22,
}

priority_devices = ['gps', 'dfrobotgps', 'uartnmeagps']

# Find the set of devices that are installed in this system.
def detect_devices(env_file):
  detected_devices = set()
  test_timesource = SystemTimeSource()

  # Figure out what devices are connected.
  with contextlib.closing(LocalDummy()) as local_storage:
    with DummyStorage() as remote_storage:
      with LinuxI2cTransceiver(os.getenv('i2c_bus')) as i2c_transceiver:
        for name, device in device_map.items():
          device_object = None
          try:
            device_object = device(remotestorage=remote_storage, localstorage=local_storage, i2c_transceiver=i2c_transceiver, timesource=test_timesource, env_file=env_file, log_errors=False,
                                   detected=frozenset(detected_devices))
            device_object.publish()
            detected_devices.add(name)
            logging.info("Detected device: {}".format(name))
          except Exception:
            logging.info("Device not detected: {}".format(name))
          finally:
            if device_object:
              del device_object

  # Get the existing devices
  current_devices = set(os.getenv('detected_devices').split(','))

  # Now let's see if these are the same devices listed in the environment variables.
  # If a file is provided, then we set and reboot.
  if env_file and current_devices != detected_devices:
    dotenv.set_key(
        env_file,
        'detected_devices',
        ','.join(sorted(detected_devices)))

    os.environ['detected_devices'] = ','.join(sorted(detected_devices))

    # Restart the hostap service so that it reads correctly.
    subprocess.run(['systemctl', 'restart', os.getenv('hostap_config_service')])

  # Let's make sure that if any priority devices were detected, they are listed first.
  device_objects = []

  for priority_device in priority_devices:
    if priority_device in detected_devices:
      device_objects.append(device_map[priority_device])
      detected_devices.remove(priority_device)

  # Ok, add the rest.
  for device in detected_devices:
   device_objects.append(device_map[device])

  return device_objects


def attempt_reset_i2c_bus(bus_number):
  # Attempt to detect bus stuckness.
  logging.info("Checking for stuck bus condition.")

  start_time = time.time()
  subprocess.run(['i2cdetect', '-y', str(bus_number)])
  end_time = time.time()

  # This generally completes almost immediately.  
  # If it took longer than a second, we should try resetting.
  if end_time - start_time > 1:
    logging.info("The I2C bus appears to be stuck.  Device should be power cycled.")
    return True
  return False

def _tail_lines(text, n):
  """Return the last n lines of text as a single newline-joined string."""
  return "\n".join(text.splitlines()[-n:])


def _output(command):
  """What a command printed, run without a shell; '' if it could not run."""
  try:
    return subprocess.run(command, capture_output=True, text=True, timeout=60).stdout
  except (OSError, subprocess.SubprocessError) as err:
    return 'could not run {}: {}\n'.format(command[0], err)


def _collect_diagnostic_logs():
  """Collect recent diagnostic logs without invoking a shell.

  The last 100 lines of dmesg and of the simpleaq and NetworkManager services,
  the last 50 of the wifi watchdog, and the wifi state.  journalctl is asked
  for the last lines only, so it doesn't read the whole journal.
  """
  # Do not save HostAP logs, as these may contain sensitive information.
  try:
    with open('/etc/resolv.conf') as f:
      resolv_conf = f.read()
  except OSError as err:
    resolv_conf = 'could not read /etc/resolv.conf: {}\n'.format(err)
  return {
      'dmesg': _tail_lines(_output(['dmesg']), 100),
      'simpleaq': _output(['journalctl', '-u', 'simpleaq.service', '-n', '100', '--no-pager']),
      'networkmanager': _output(['journalctl', '-u', 'NetworkManager', '-n', '100', '--no-pager']),
      'wifi-watchdog': _output(['journalctl', '-t', 'wifi-watchdog', '-n', '50', '--no-pager']),
      'network state': (_output(['nmcli', 'device', 'show', 'wlan0']) + '\n' +
                        _output(['ip', 'addr']) + '\n' + resolv_conf),
  }


SETUP_WIFI = 'SimpleAQ-AP'


def restart_setup_wifi():
  """Restart the setup wifi if it's on, so it picks up reloaded settings."""
  active = _output(['nmcli', '-t', '-f', 'NAME', 'connection', 'show', '--active']).splitlines()
  if SETUP_WIFI in active:
    if subprocess.run(['nmcli', 'connection', 'down', SETUP_WIFI]).returncode == 0:
      subprocess.run(['nmcli', 'connection', 'up', SETUP_WIFI])


def next_cycle_start(previous_start, interval, now):
  """When the next reading cycle starts.

  One interval after the previous start, so the time a cycle takes doesn't add
  up over the day.  A cycle that ran longer than the interval (a slow upload,
  say) is followed by the next one straight away, and the schedule restarts
  from there, rather than by a burst of cycles to catch up.
  """
  return max(previous_start + interval, now)


# This program loads environment variables only on boot.
# If the environment variables change for any reason, the systemd service
# will have to be restarted.
def main(args):
  # TODO:  Allow this to be configurable.
  #        Also, it would be better if we just used i2c_transceiver everywhere instead of this.
  if (FLAGS.env):
    dotenv.load_dotenv(FLAGS.env)
  else:
    dotenv.load_dotenv()

  # Attempt to avoid rare I2C bus error.
  i2c_bus_stuck = False
  if os.getenv('i2c_bus_number'):
    i2c_bus_stuck = attempt_reset_i2c_bus(int(os.getenv('i2c_bus_number')))

  device_objects = detect_devices(FLAGS.env)

  remote_storage_class = None
  timesource = None
  send_last_known_gps = False
  if os.getenv('endpoint_type') == 'INFLUXDB':
    remote_storage_class = InfluxStorage
    timesource = SystemTimeSource()
    send_last_known_gps = False
  else:
    remote_storage_class = SimpleAQStorage
    timesource = SyncTimeSource()
    send_last_known_gps = True

  # This implicitly creates the database.
  # Home Assistant, if set up, is told of each reading as the sensors save it;
  # it never touches the backlog or the upload below.
  with LocalSqlite(os.getenv("sqlite_db_path")) as local_storage, \
       HomeAssistantMqtt.from_env() as home_assistant:

    interval = int(os.getenv('simpleaq_interval'))
    true_time = reading_times.TrueTime(os.getenv('influx_server'))

    with remote_storage_class(endpoint=os.getenv('influx_server'), organization=os.getenv('influx_org'), bucket=os.getenv('influx_bucket'), token=os.getenv('influx_token')) as remote:
      with LinuxI2cTransceiver(os.getenv('i2c_bus')) as i2c_transceiver:
        sensors = []

        for device_object in device_objects:
          try:
            sensor = device_object(remotestorage=remote,
                                   localstorage=home_assistant.wrap(local_storage),
                                   timesource=timesource,
                                   interval=interval,
                                   i2c_transceiver=i2c_transceiver,
                                   log_errors=True,
                                   env_file=FLAGS.env,
                                   send_last_known_gps=send_last_known_gps,
                                   true_time=true_time)
            sensors.append(sensor)
          except Exception as err:
            logging.error("Failure initializing detected device: {}".format(str(err)))
            logging.warning("SimpleAQ service will restart now.")
            return 1

        last_write_succeeded = True
        # Suppress the failure snapshot early after service start: the first upload
        # attempts routinely lose the race against wifi coming up at boot, and a
        # snapshot of that tells us nothing.
        service_start_time = time.time()
        snapshot_boot_grace_sec = 300

        # This enteres a guaranteed-closing context manager for every sensors.
        # The Sen5X, for instance, requires that start_measurement is started at the beginning of a run and exited at the end.
        # Most of the others are no-ops.
        with contextlib.ExitStack() as stack:
          for sensor in sensors:
            stack.enter_context(sensor)

          do_reboot = False
          cycle_start = time.time()
          while not do_reboot:

            timesource.set_time(datetime.datetime.now())
            result_failure = [sensor.publish() for sensor in sensors]

            if any(result_failure):
              # We only report errors, we do not take the entire unit offline if a few things are malfunctioning.
              # Errors will continue to be logged and saved.
              system_device = System(remotestorage=remote, localstorage=local_storage, timesource=timesource, log_errors=True) 
              system_device._try_write("System", "error", "Devices reported errors: " + ','.join([r for r in result_failure if r]))
            elif i2c_bus_stuck:
              system_device = System(remotestorage=remote, localstorage=local_storage, timesource=timesource, log_errors=True)
              system_device._try_write("System", "error", "I2C bus stuckness was detected, and this device should be unplugged and plugged back in again.")

            # Readings taken before the clock was set get their true time in
            # local storage as soon as it is known (see reading_times.py).
            try:
              dated, dropped = reading_times.settle(local_storage, true_time)
              if dated:
                logging.info("Gave {} readings taken before the clock was set their true time.".format(dated))
              if dropped:
                logging.warning("Dropped {} readings taken before the clock was set, in an earlier run of the device: their time can't be known.".format(dropped))
            except Exception as err:
              logging.error("Failed to give readings taken before the clock was set their true time: {}".format(str(err)))

            # All data is written exclusively from local storage.
            logging.info("Getting rows from local storage")
            publish_rows = local_storage.getbatch(int(os.getenv("max_backlog_writes")))
            data_json, sent_ids, held = reading_times.prepare(publish_rows)
            if held:
              logging.info("{} readings taken before the clock was set wait until the time is known.".format(held))

            logging.info("Attempting to write {} data points to remote.".format(len(data_json)))
            # We'll try to write them in one single batch.
            if data_json:
              try:
                remote.write(data_json)
  
                # We succeeded in writing the data.  Let's delete it from our local cache.
                logging.info("Deleting written rows.")
                for row_id in sent_ids:
                  local_storage.deleterecord(row_id)

                # Re-arm the failure snapshot so the next outage gets diagnostics too.
                last_write_succeeded = True
              except Exception as err:
                logging.error("Failed to write data to remote: {}".format(str(err)))

                if last_write_succeeded and time.time() - service_start_time > snapshot_boot_grace_sec:
                    # Let's get a system device and write any useful logging information.
                    # Obviously this won't immediately succeed, but we can later help users debug errors.
                    system_device = System(remotestorage=remote, localstorage=local_storage, timesource=timesource, log_errors=True)

                    try:
                      logs = _collect_diagnostic_logs()

                      system_device._try_write("System", "error", "dmesg logs: \n" + logs['dmesg'] +
                                                                  "\n simpleaq logs: \n" + logs['simpleaq'] +
                                                                  "\n networkmanager logs: \n" + logs['networkmanager'] +
                                                                  "\n wifi-watchdog logs: \n" + logs['wifi-watchdog'] +
                                                                  "\n network state: \n" + logs['network state'])

                    except Exception:
                      logging.error("Failed to write error logs: {}".format(str(err)))

                    last_write_succeeded = False

            else:
              logging.info("No data to write!")

            # Wait until the next cycle is due (see next_cycle_start).
            cycle_start = next_cycle_start(cycle_start, interval, time.time())
            time.sleep(max(0.0, cycle_start - time.time()))

            # We attempt to reboot gracefully, at a time when we've released all of the buses,
            # to prevent inadvertently causing bus stuckness.
            do_reboot = do_graceful_reboot()

  # Now we've released all of the devices and finalized local storage.  It is safe to do a gracefull reboot.
  if do_reboot:
    logging.info("Detected request for graceful restart.  Restarting SimpleAQ services and hostapd now.")
    subprocess.run(['systemctl', 'restart', os.getenv('hostap_config_service')])
    subprocess.run(['nmcli', 'connection', 'reload'])
    restart_setup_wifi()

if __name__ == '__main__':
  app.run(main)
