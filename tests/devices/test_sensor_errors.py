"""Error rows (Sensor._try_write_error) reach local storage when the sensor
was made with log_errors=True, as simpleaq.py makes every detected sensor,
even though the drivers don't pass log_errors on to Sensor.__init__.  From
December 2024 until this was fixed, no error row was ever written."""
import json
import unittest
from unittest import mock

from sensirion_i2c_driver import LinuxI2cTransceiver

from devices import sensor as sensor_module
from devices.sensor import Sensor


class FakeStorage:
  def __init__(self):
    self.rows = []

  def writejson(self, row):
    self.rows.append(row)


class FakeTime:
  def get_time(self):
    return '2026-12-29T12:00:00+00:00'


class DropsTheArguments(Sensor):
  """Made the way every driver in devices/ is: it calls
  super().__init__(remotestorage, localstorage, timesource) and nothing else."""

  def __init__(self, remotestorage, localstorage, timesource, i2c_transceiver=None, **kwargs):
    super().__init__(remotestorage, localstorage, timesource)
    self.name = 'Probe'


# The arguments simpleaq.py gives each detected sensor in its main loop.
def made_as_in_simpleaq(cls, storage, log_errors, **extra):
  return cls(remotestorage=None, localstorage=storage, timesource=FakeTime(), interval=60,
             i2c_transceiver=mock.MagicMock(), log_errors=log_errors, env_file='/dev/null',
             send_last_known_gps=False, true_time=None, **extra)


class TestErrorRows(unittest.TestCase):

  def test_a_driver_that_drops_the_arguments_still_writes_error_rows(self):
    storage = FakeStorage()
    probe = made_as_in_simpleaq(DropsTheArguments, storage, log_errors=True)
    probe._try_write_error('Probe', 'pressure_hPa', 'loose cable')
    self.assertEqual(len(storage.rows), 1)
    self.assertEqual(storage.rows[0]['message'], 'loose cable')
    self.assertEqual((storage.rows[0]['point'], storage.rows[0]['field']), ('Probe', 'pressure_hPa'))
    self.assertNotIn('value', storage.rows[0])

  def test_without_log_errors_no_error_row_is_written(self):
    for log_errors in (False, None):
      storage = FakeStorage()
      probe = made_as_in_simpleaq(DropsTheArguments, storage, log_errors=log_errors)
      probe._try_write_error('Probe', 'pressure_hPa', 'loose cable')
      self.assertEqual(storage.rows, [], log_errors)

  def test_when_detecting_devices_no_error_row_is_written(self):
    # detect_devices makes each driver with log_errors=False.
    storage = FakeStorage()
    probe = DropsTheArguments(remotestorage=None, localstorage=storage, timesource=FakeTime(),
                              i2c_transceiver=None, env_file=None, log_errors=False, detected=frozenset())
    probe._try_write_error('Probe', 'pressure_hPa', 'loose cable')
    self.assertEqual(storage.rows, [])

  def test_an_explicit_value_passed_to_sensor_init_still_counts(self):
    class PassesItOn(Sensor):
      def __init__(self, remotestorage, localstorage, timesource, log_errors=False, **kwargs):
        super().__init__(remotestorage, localstorage, timesource, log_errors=log_errors)
        self.name = 'Probe'
    storage = FakeStorage()
    PassesItOn(None, storage, FakeTime(), log_errors=True)._try_write_error('Probe', 'x', 'e')
    self.assertEqual(len(storage.rows), 1)

  def test_the_same_error_is_written_once_in_ten_minutes(self):
    storage = FakeStorage()
    probe = made_as_in_simpleaq(DropsTheArguments, storage, log_errors=True)
    with mock.patch.object(sensor_module.time, 'monotonic', side_effect=[100.0, 160.0, 220.0, 701.0]):
      probe._try_write_error('Probe', 'pressure_hPa', 'loose cable')   # written
      probe._try_write_error('Probe', 'pressure_hPa', 'loose cable')   # a minute later: not again
      probe._try_write_error('Probe', 'pressure_hPa', 'bus error')     # another error: written
      probe._try_write_error('Probe', 'pressure_hPa', 'loose cable')   # ten minutes on: written again
    self.assertEqual([row['message'] for row in storage.rows], ['loose cable', 'bus error', 'loose cable'])

  def test_the_system_driver_made_as_in_simpleaq_writes_its_error_field(self):
    from devices.system import System
    storage = FakeStorage()
    system = made_as_in_simpleaq(System, storage, log_errors=True)
    system._try_write_error('System', 'device_uptime_sec', 'no uptime')
    self.assertEqual(len(storage.rows), 1)
    self.assertEqual(storage.rows[0]['error'], 'no uptime')

  def test_a_failing_lps28_made_as_in_simpleaq_writes_an_error_row(self):
    with mock.patch.dict('sys.modules', {'board': mock.MagicMock(), 'adafruit_lps28': mock.MagicMock()}):
      from devices.lps28 import Lps28
      transceiver = mock.MagicMock()
      transceiver.transceive.return_value = (LinuxI2cTransceiver.STATUS_OK, None, b'')
      storage = FakeStorage()
      lps28 = Lps28(remotestorage=None, localstorage=storage, timesource=FakeTime(), interval=60,
                    i2c_transceiver=transceiver, log_errors=True, env_file='/dev/null',
                    send_last_known_gps=False, true_time=None)
      type(lps28.sensor).temperature = mock.PropertyMock(side_effect=OSError(121, 'Remote I/O error'))
      type(lps28.sensor).pressure = mock.PropertyMock(return_value=1013.25)
      lps28.publish()
    errors = [row for row in storage.rows if 'message' in row]
    self.assertEqual([(row['point'], row['field']) for row in errors], [('LPS28', 'temperature_C')])
    self.assertIn('Remote I/O error', errors[0]['message'])
    self.assertIn(1013.25, [row.get('value') for row in storage.rows])


class TestSimpleAQUploadLeavesOutErrorRows(unittest.TestCase):

  def test_only_rows_with_a_value_are_sent(self):
    from remotestorage import simpleaqstorage
    rows = [
        json.dumps({'point': 'SEN6X', 'field': 'pm2.5_ug_m3', 'value': 4.2, 'time': 't'}),
        json.dumps({'point': 'SEN6X', 'field': 'pm2.5_ug_m3', 'message': 'Fan blocked/broken', 'time': 't'}),
        json.dumps({'point': 'System', 'field': 'device_uptime_sec', 'error': 'no uptime', 'time': 't'}),
        json.dumps({'point': 'System', 'field': 'error', 'value': 'Devices reported errors: SEN6X', 'time': 't'}),
        json.dumps({'point': 'SEN6X', 'field': 'product_name', 'value': 'SEN66', 'time': 't'}),
    ]
    self.assertEqual(simpleaqstorage.without_error_rows(rows), [rows[0], rows[3], rows[4]])

  def test_the_upload_sends_no_error_row(self):
    from remotestorage.simpleaqstorage import SimpleAQStorage
    rows = [
        json.dumps({'point': 'SEN6X', 'field': 'pm2.5_ug_m3', 'value': 4.2, 'time': 't'}),
        json.dumps({'point': 'SEN6X', 'field': 'pm2.5_ug_m3', 'message': 'Fan blocked/broken', 'time': 't'}),
    ]
    with mock.patch('remotestorage.simpleaqstorage.requests.post') as post, \
         mock.patch('remotestorage.simpleaqstorage.MultipartEncoder') as encoder:
      post.return_value.status_code = 200
      SimpleAQStorage(endpoint='https://example.invalid/api/dataupload', bucket='d', token='t').write(rows)
    sent = encoder.call_args.args[0]['file'][1]
    self.assertEqual(sent, rows[0])

  def test_a_batch_of_only_error_rows_sends_nothing(self):
    from remotestorage.simpleaqstorage import SimpleAQStorage
    rows = [json.dumps({'point': 'BMP3XX', 'field': 'pressure_hPa', 'message': 'loose cable', 'time': 't'})]
    with mock.patch('remotestorage.simpleaqstorage.requests.post') as post:
      SimpleAQStorage(endpoint='https://example.invalid/api/dataupload', bucket='d', token='t').write(rows)
    post.assert_not_called()


if __name__ == '__main__':
  unittest.main()
