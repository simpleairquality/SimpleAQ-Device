from flask import Flask, render_template, request, make_response, Response, redirect
import dotenv
import os
import json
import re
import subprocess
import sqlite3
import logging
from localstorage.localsqlite import LocalSqlite

import netifaces as ni

import settings_safety
from wifi_settings import get_psk, set_wifi_credentials

app = Flask(__name__)
app.logger.setLevel(logging.INFO)

# The web server logs each request line, query string and all, and anyone on the
# setup wifi can read that log at /debug/hostap/.
logging.getLogger('werkzeug').addFilter(settings_safety.QueryStringFilter())

@app.before_request
def read_settings():
  """Reads the environment file again before each request.  systemd read it
  when this service started, but the Bluetooth setup writes it while the page
  is up, and this service restarts only at the end of the recorder's next
  cycle.  A page showing the old values would write them back when saved."""
  env_file = os.getenv('env_file')
  if env_file and os.path.exists(env_file):
    dotenv.load_dotenv(env_file, override=True)

def get_mac(interface='wlan0'):
  return ni.ifaddresses(interface)[ni.AF_LINK][0]['addr']

def get_wifi_field(field):
    """Retrieve the PSK for a given connection name."""
    try:
        # "Wifi" set in files/wifi.nmconnection
        result = subprocess.run(
            ["sudo", "nmcli", "-s", "-g", field, "connection", "show", "Wifi"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError as e:
        app.logger.error(str(e))
    return ""

@app.route('/')
def main():
  ssid_re = re.compile(r'^\s*ssid="(.*)"\s*$')
  psk_re = re.compile(r'^\s*psk="(.*)"\s*$')

  local_ssid = get_wifi_field('802-11-wireless.ssid')
  local_psk = get_wifi_field('802-11-wireless-security.psk') 

  num_data_points = "Database Error"
  size = ''
  with LocalSqlite(os.getenv("sqlite_db_path")) as local_storage:
    try:
      num_data_points = local_storage.countrecords()
      size = rough_size(download_size(local_storage, num_data_points))
    except Exception:
      # Don't let this break things.
      pass

  warn_message = ''
  if os.path.exists(os.getenv('reboot_status_file')):
    warn_message = 'These settings may be out of date, as previous settings are still being applied.  Please refresh this page in a few minutes for up to date settings.'

  return render_template(
      'index.html',
      warn_message=warn_message,
      num_data_points=num_data_points,
      download_size=size,
      local_wifi_network=local_ssid,
      # Never the saved secrets themselves: anyone who joins the setup wifi can
      # read this page.  See settings_safety.SAVED.
      local_wifi_password=settings_safety.shown(local_psk),
      endpoint_type_simpleaq="selected" if os.getenv('endpoint_type') == "SIMPLEAQ" else "",
      endpoint_type_influxdb="selected" if os.getenv('endpoint_type') == "INFLUXDB" else "",
      influx_options_disabled="" if os.getenv('endpoint_type') == "INFLUXDB" else "disabled",
      simpleaq_logo='static/simpleaq_logo.png',
      influx_org=os.getenv('influx_org'),
      influx_bucket=os.getenv('influx_bucket'),
      influx_token=settings_safety.shown(os.getenv('influx_token'), settings_safety.TOKEN_PLACEHOLDERS),
      influx_server=os.getenv('influx_server'),
      simpleaq_interval=os.getenv('simpleaq_interval'),
      simpleaq_hostapd_name=os.getenv('simpleaq_hostapd_name'),
      simpleaq_hostapd_password=os.getenv('simpleaq_hostapd_password'),
      simpleaq_hostapd_hide_ssid_checked=('checked' if os.getenv('simpleaq_hostapd_hide_ssid') == '1' else ''),
      hostap_retry_interval_sec=os.getenv('hostap_retry_interval_sec'),
      max_backlog_writes=os.getenv('max_backlog_writes'),
      detected_devices=os.getenv('detected_devices'),
      i2c_bus=os.getenv('i2c_bus'),
      mqtt_host=os.getenv('mqtt_host', ''),
      mqtt_port=os.getenv('mqtt_port', ''),
      mqtt_username=os.getenv('mqtt_username', ''),
      # Never the password itself: anyone who joins the setup wifi can read this page.
      mqtt_password_set=bool(os.getenv('mqtt_password')),
      mqtt_tls_on=('selected' if os.getenv('mqtt_tls') == '1' else ''),
      homeassistant_discovery_prefix=os.getenv('homeassistant_discovery_prefix', ''),
      mac_addr=str(get_mac()))

# The download is named after the device (issue #102).  The readings in it
# don't say which device took them, and someone downloading from several
# devices got several files all called simpleaq.ndjson.  A device not set up
# for SimpleAQ (none yet, or a private InfluxDB) keeps that name.
DEVICE_ID_RE = re.compile(r'[A-Za-z0-9_-]{1,64}')

def download_name():
  device_id = os.getenv('influx_bucket') or ''
  if (os.getenv('endpoint_type') != 'SIMPLEAQ' or device_id.startswith('YOUR_')
      or not DEVICE_ID_RE.fullmatch(device_id)):
    return 'simpleaq.ndjson'
  return device_id + '.ndjson'

# About how big the download is (issue #103), so that whoever starts it has an
# idea how long they'll be there.  Worked out from the newest readings, not all
# of them: adding up every row's length would read the whole database from the
# SD card each time the page is opened, and a backlog can be large.
SIZE_SAMPLE_ROWS = 200

def download_size(local_storage, count):
  """About how many bytes the download of `count` readings is."""
  rows = local_storage.getrecent(SIZE_SAMPLE_ROWS)
  if not rows:
    return 0
  # Each reading is a line of JSON as stored (ASCII), and its newline.
  return count * sum(len(row[1]) + 1 for row in rows) / len(rows)

def rough_size(size):
  """`size` in bytes as a rough figure, such as "about 12 MB"."""
  if size <= 0:
    return ''
  for unit, scale in (('GB', 1e9), ('MB', 1e6), ('kB', 1e3)):
    if size >= scale:
      value = size / scale
      return 'about {} {}'.format(('{:.1f}' if value < 9.95 else '{:.0f}').format(value), unit)
  return 'under 1 kB'

@app.route('/simpleaq.ndjson', methods=('GET',))
def download():
  touch_every = int(os.getenv('hostap_retry_interval_sec', '100'))

  def generate(connection, cursor):
    count = 0
    data = cursor.fetchone()

    while data:
      try:
        # Maybe prevent HostAP switching during a large download.
        count += 1
        if count > touch_every:
          count = 0

        # Make sure we only return valid JSON
        data_jsonstr = json.dumps(json.loads(data[1]))
        yield data_jsonstr + '\n'
      except Exception:
        # Doesn't matter, don't let a bad file spoil the download.
        pass

      data = cursor.fetchone()

    cursor.close()
    connection.close()

  # Make sure there's a place to actually put the backlog database if necessary.
  os.makedirs(os.path.dirname(os.getenv("sqlite_db_path")), exist_ok=True)

  # Implcitly create the database.
  with LocalSqlite(os.getenv("sqlite_db_path")) as local_storage:
    pass

  # No, we cannot use contextlib.closing or a with block here.
  # The WSGI middleware in the streaming response generator will close them before
  # generate can be called!  
  # There is no clear path to refactor this into the local_storage paradigm.
  # TODO:  Figure out a way.  Maybe if "generate" existed within the "with" block?
  # That would be weird but might just work.

  # This implicitly creates the database.
  db_conn = sqlite3.connect(os.getenv("sqlite_db_path"))

  # OK, we need a table to store backlog data if it doesn't exist.
  cursor = db_conn.cursor()
  cursor.execute("SELECT * FROM data")

  return Response(generate(db_conn, cursor), mimetype='application/x-ndjson',
                  headers={'Content-Disposition': 'attachment; filename="{}"'.format(download_name())})

@app.route('/update/', methods=('GET', 'POST'))
def update():
  # The settings page posts its form, so the secrets aren't in the address.
  # GET stays for the website's guided setup and the SimpleAQ app.
  params = request.form if request.method == 'POST' else request.args

  # Refuse the whole request, changing nothing, if any value could change the
  # meaning of the files and commands it ends up in.  See settings_safety.py.
  problems = settings_safety.update_problems(params)
  if problems:
    app.logger.warning('Refused settings: %s', ' '.join(problems))
    response = make_response('Nothing was changed.\n\n' + '\n'.join(problems) + '\n', 400)
    response.mimetype = 'text/plain'
    return response

  new_local_wifi_psk = None
  
  new_local_wifi_network = params.get('local_wifi_network')
  new_local_wifi_password = params.get('local_wifi_password')
  original_local_wifi_network = params.get('original_local_wifi_network')
  original_local_wifi_password = params.get('original_local_wifi_password')

  # Check if WiFi settings changed
  wifi_changed = (new_local_wifi_network != original_local_wifi_network or
                  new_local_wifi_password != original_local_wifi_password)
  if new_local_wifi_password == settings_safety.SAVED:
    # The page's stand-in for the saved password, sent back as it was, on the
    # same network (update_problems refuses it with a new one): keep it.
    wifi_changed = False

  if wifi_changed and new_local_wifi_network:
    if new_local_wifi_password == '':
      # Explicitly empty = open network
      new_local_wifi_psk = ''
    elif len(new_local_wifi_password) < 8:
      # This is not normally a valid thing, leading to an HTTP 500 when get_psk fails.
      # Let them try I guess.
      new_local_wifi_psk = new_local_wifi_password
    elif len(new_local_wifi_password) < 64:
      # Short password = needs hashing
      new_local_wifi_psk = get_psk(new_local_wifi_network, new_local_wifi_password)
    else:
      # 64 chars = already a PSK
      new_local_wifi_psk = new_local_wifi_password

    set_wifi_credentials(new_local_wifi_network, new_local_wifi_psk)

  # Update environment variables.
  keys = ['influx_org', 'influx_bucket', 'influx_token', 'influx_server',
          'simpleaq_interval', 'simpleaq_hostapd_name', 'endpoint_type',
          'simpleaq_hostapd_password', 'hostap_retry_interval_sec',
          'max_backlog_writes', 'i2c_bus']

  no_quote_keys = ['simpleaq_hostapd_name', 'simpleaq_hostapd_password']

  for key in keys:
    # SAVED is the page's stand-in for the saved token: keep that.
    if key in params.keys() and params.get(key) != settings_safety.SAVED:
      dotenv.set_key(os.getenv('env_file'), key, params.get(key),
                     quote_mode='never' if key in no_quote_keys else 'always')

  # Home Assistant (MQTT).  Only what is sent is changed, so the app's and the
  # website's setup requests, which don't send these, leave them alone.
  for key in ['mqtt_host', 'mqtt_port', 'mqtt_username', 'mqtt_tls',
              'homeassistant_discovery_prefix']:
    if key in params.keys():
      dotenv.set_key(os.getenv('env_file'), key, params.get(key), quote_mode='always')

  # The page never shows the stored password, so its field comes back empty
  # unless a new one was typed: empty keeps it.  Clearing the user name clears it.
  if params.get('mqtt_password'):
    dotenv.set_key(os.getenv('env_file'), 'mqtt_password', params.get('mqtt_password'),
                   quote_mode='always')
  elif params.get('mqtt_username') == '':
    dotenv.set_key(os.getenv('env_file'), 'mqtt_password', '', quote_mode='always')

  # Checkbox needs to be handled separately.
  dotenv.set_key(
      os.getenv('env_file'),
      'simpleaq_hostapd_hide_ssid',
      params.get('simpleaq_hostapd_hide_ssid', '0'),
      quote_mode='never')

  # Update hostapd settings if requested.  It will be rebooted by SimpleAQ services.
  nm_connection_file = '/etc/NetworkManager/system-connections/simpleaq-ap.nmconnection'

  # The values were checked above; they are written as they are, with no shell.
  ap_values = {}
  if params.get('simpleaq_hostapd_name'):
    ap_values['ssid'] = params.get('simpleaq_hostapd_name')
  if params.get('simpleaq_hostapd_password') is not None:
    ap_values['psk'] = params.get('simpleaq_hostapd_password')
  if ap_values:
    settings_safety.set_keyfile_lines(nm_connection_file, ap_values)

  # Handle hidden SSID (0 = visible, 1 = hidden)
  hide_ssid = params.get('simpleaq_hostapd_hide_ssid', '0')
  if hide_ssid == '1':
    # Set to hidden=true or add if doesn't exist
    os.system(r'grep -q "^hidden=" {} && sed -i "s/^hidden=.*/hidden=true/" {} || sed -i "/^\[wifi\]/a hidden=true" {}'.format(
        nm_connection_file, nm_connection_file, nm_connection_file
    ))
  else:
    # Set to hidden=false
    os.system(r'sed -i "s/^hidden=.*/hidden=false/" {}'.format(nm_connection_file))

  # Schedule a Reboot.
  with open(os.getenv('reboot_status_file'), 'a'):
    pass

  # The user may never see this before the system restarts.
  return render_template('update.html')

@app.route("/purge_warn/", methods=('GET',))
def purge_warn():
  return render_template('purge_warn.html', simpleaq_logo='/static/simpleaq_logo.png')

@app.route("/purge/", methods=('POST',))
def purge():
  # Make sure there's a place to actually put the backlog database if necessary.
  os.makedirs(os.path.dirname(os.getenv("sqlite_db_path")), exist_ok=True)

  # This implicitly creates the database.
  with LocalSqlite(os.getenv("sqlite_db_path")) as local_storage:
    local_storage.deleteall()

  return redirect('/')


@app.route('/debug/dmesg/')
def dmesg():
  result = subprocess.run(['dmesg'], stdout=subprocess.PIPE)
  response = make_response(result.stdout, 200)
  response.mimetype = 'text/plain'
  return response

@app.route('/debug/simpleaq/')
def simpleaq():
  result = subprocess.run(['journalctl', '-u', 'simpleaq.service'], stdout=subprocess.PIPE)
  response = make_response(result.stdout, 200)
  response.mimetype = 'text/plain'
  return response

@app.route('/debug/networkmanager/')
def networkmanager():
  result = subprocess.run(['journalctl', '-u', 'NetworkManager'], stdout=subprocess.PIPE)
  response = make_response(result.stdout, 200)
  response.mimetype = 'text/plain'
  return response

@app.route('/debug/hostap/')
def hostap():
  result = subprocess.run(['journalctl', '-u', 'hostap_config.service'], stdout=subprocess.PIPE)
  response = make_response(result.stdout, 200)
  response.mimetype = 'text/plain'
  return response

@app.route('/debug/bluetooth/')
def bluetooth():
  result = subprocess.run(['journalctl', '-u', 'simpleaq_ble.service', '-u', 'bluetooth.service'], stdout=subprocess.PIPE)
  response = make_response(result.stdout, 200)
  response.mimetype = 'text/plain'
  return response

@app.route('/debug/wpa_supplicant/')
def wpa_supplicant():
  result = subprocess.run(['journalctl', '-u', 'wpa_supplicant.service'], stdout=subprocess.PIPE)
  response = make_response(result.stdout, 200)
  response.mimetype = 'text/plain'
  return response

@app.route('/debug/wifi-watchdog/')
def wifi_watchdog():
  result = subprocess.run(['journalctl', '-t', 'wifi-watchdog'], stdout=subprocess.PIPE)
  response = make_response(result.stdout, 200)
  response.mimetype = 'text/plain'
  return response
