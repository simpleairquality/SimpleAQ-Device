import json
import requests
from requests_toolbelt import MultipartEncoder
from absl import logging
from dateutil import parser
from . import RemoteStorage

def without_error_rows(rows):
  """The rows SimpleAQ can take, each the JSON text of a row from local
  storage.  An error row (a 'message' or 'error' and no 'value', written by
  Sensor._try_write_error) is left out: SimpleAQ reads a row without a value
  as "remove this reading", and would remove the reading written beside it at
  the same time.  The SEN6X writes a value and then a warning for that same
  value.  A row that isn't JSON is passed on as it is."""
  kept = []
  for row in rows:
    try:
      parsed = json.loads(row)
    except (TypeError, ValueError):
      kept.append(row)
      continue
    if isinstance(parsed, dict) and 'value' not in parsed and ('message' in parsed or 'error' in parsed):
      continue
    kept.append(row)
  return kept


class SimpleAQStorage(RemoteStorage): 
  def __init__(self, endpoint=None, bucket=None, organization=None, token=None):
    super().__init__(endpoint=endpoint, bucket=bucket, organization=organization, token=token)

  def write(self, data_json):
    rows = without_error_rows(data_json)
    if not rows:
      # Only error rows: nothing to send, and they count as written.
      return

    # Convert the list of JSON objects to an NDJSON string
    ndjson_data = "\n".join(obj for obj in rows)

    # Prepare the multipart encoder
    encoder = MultipartEncoder(
        {
            'id': self.bucket,
            'token': self.token,
            'file': ('file', ndjson_data, 'application/ndjson')
        }
    )
  
    # We do not catch requests.exceptions.Timeout here because we expect it will be captured by
    # the caller.
    # TODO:  Configurable request timeout?
    # Send the request
    response = requests.post(
        self.endpoint,
        data=encoder,
        headers={'Content-Type': encoder.content_type},
        timeout=10
    )

    if response.status_code >= 400:
      raise Exception(f"Received status {response.status_code} from SimpleAQ endpoint {self.endpoint}")
    else:
      logging.info(f"Received {response.status_code} from SimpleAQ endpoint {self.endpoint}.")

  def __enter__(self):
    return self

  def __exit__(self, type, value, traceback):
    pass
