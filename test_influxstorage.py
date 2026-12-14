"""Tests for remotestorage/influxstorage.py.  Run with: python3 -m unittest test_influxstorage"""

import json
import unittest

try:
  from remotestorage import influxstorage
  HAVE_INFLUX = True
except ImportError:
  HAVE_INFLUX = False


def saved(**row):
  """A row as simpleaq.py hands it over: the JSON text local storage keeps."""
  return json.dumps(row)


class FakeWriteApi:
  def __init__(self, writes):
    self.writes = writes

  def __enter__(self):
    return self

  def __exit__(self, *args):
    pass

  def write(self, bucket, org, record):
    self.writes.append((bucket, org, [p.to_line_protocol() for p in record]))


class FakeInflux:
  def __init__(self):
    self.writes = []

  def write_api(self, write_options=None):
    return FakeWriteApi(self.writes)


@unittest.skipUnless(HAVE_INFLUX, 'influxdb_client is not installed')
class InfluxStorageTest(unittest.TestCase):

  def storage(self):
    storage = influxstorage.InfluxStorage(endpoint='http://influx:8086', bucket='air', organization='home', token='t')
    storage.influx = FakeInflux()
    return storage

  def test_rows_as_local_storage_keeps_them(self):
    storage = self.storage()
    storage.write([
        saved(point='SEN5X', field='pm2.5_ug_m3', value=4.2, time='2026-12-13T19:00:00Z'),
        saved(point='SEN5X', field='nox_index', value=0.0, time='2026-12-13T19:00:00Z'),
        saved(point='Gps', field='latitude', message='No fix', time='2026-12-13T19:00:01Z'),
        saved(point='System', field='devices', error='I2C bus stuck', time='2026-12-13T19:00:02Z'),
    ])
    self.assertEqual(storage.influx.writes, [('air', 'home', [
        'SEN5X pm2.5_ug_m3=4.2 1797188400000000000',
        'SEN5X nox_index=0 1797188400000000000',  # a float: integers end in i
        'Gps latitude-message="No fix" 1797188401000000000',
        'System devices-error="I2C bus stuck" 1797188402000000000',
    ])])

  def test_one_request_per_batch(self):
    storage = self.storage()
    storage.write([saved(point='System', field='uptime', value=float(n), time='2026-12-13T19:00:00Z')
                   for n in range(100)])
    self.assertEqual(len(storage.influx.writes), 1)
    self.assertEqual(len(storage.influx.writes[0][2]), 100)

  def test_rows_already_read(self):
    storage = self.storage()
    storage.write([{'point': 'Bmp3xx', 'field': 'pressure_hpa', 'value': 1013.25, 'time': '2026-12-13T19:00:00Z'}])
    self.assertEqual(storage.influx.writes[0][2], ['Bmp3xx pressure_hpa=1013.25 1797188400000000000'])

  def test_incomplete_rows_are_left_out(self):
    storage = self.storage()
    storage.write([saved(field='x', value=1.0, time='2026-12-13T19:00:00Z'),
                   saved(point='P', value=1.0, time='2026-12-13T19:00:00Z'),
                   saved(point='P', field='x', value=1.0),
                   saved(point='P', field='x', time='2026-12-13T19:00:00Z')])
    self.assertEqual(storage.influx.writes, [])

  def test_an_error_from_influxdb_reaches_the_caller(self):
    # simpleaq.py keeps the rows in local storage when write raises.
    storage = self.storage()
    def refuse(bucket, org, record):
      raise RuntimeError('unauthorized')
    api = FakeWriteApi([])
    api.write = refuse
    storage.influx.write_api = lambda write_options=None: api
    with self.assertRaises(RuntimeError):
      storage.write([saved(point='P', field='x', value=1.0, time='2026-12-13T19:00:00Z')])


if __name__ == '__main__':
  unittest.main()
