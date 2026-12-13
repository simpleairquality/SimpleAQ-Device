import json

import influxdb_client

from dateutil import parser
from influxdb_client.client.write_api import SYNCHRONOUS
from . import RemoteStorage


# A row's fields, and the suffix each is written under.
ROW_FIELDS = (('value', ''), ('message', '-message'), ('error', '-error'))


def points(rows):
  """The InfluxDB points for rows from local storage, each the JSON text of a
  reading (or the reading itself): its value, and any message or error, as
  fields of its point at its time.  Rows without a point, field or time are
  left out."""
  for row in rows:
    if isinstance(row, (str, bytes)):
      row = json.loads(row)
    point, field, time = row.get('point'), row.get('field'), row.get('time')
    if not (point and field and time):
      continue
    when = parser.parse(time)
    for key, suffix in ROW_FIELDS:
      value = row.get(key)
      # A value of 0 is a reading too.
      if value is None or value == '':
        continue
      yield influxdb_client.Point(point).field(field + suffix, value).time(when)


class InfluxStorage(RemoteStorage): 
  def __init__(self, endpoint=None, bucket=None, organization=None, token=None):
    super().__init__(endpoint=endpoint, bucket=bucket, organization=organization, token=token)
    self.influx = None

  def write(self, data_json):
    """Writes the rows to InfluxDB in one request.  Raises if InfluxDB doesn't
    take them, so that they stay in local storage and are sent again."""
    batch = list(points(data_json))
    if not batch:
      return
    with self.influx.write_api(write_options=SYNCHRONOUS) as client:
      client.write(self.bucket, self.organization, batch)

  def __enter__(self):
    self.influx = influxdb_client.InfluxDBClient(url=self.endpoint, token=self.token, org=self.organization)
    return self

  def __exit__(self, type, value, traceback):
    self.influx.close() 
