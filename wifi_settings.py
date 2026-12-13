"""Setting the home wifi network a Raspberry Pi device joins.

Used by the settings page (hostap_config.py) and the Bluetooth setup
(ble_setup.py).  Every command is run without a shell.
"""

import logging
import re
import subprocess

log = logging.getLogger(__name__)


def get_psk(ssid, password):
  psk_output = subprocess.check_output(['wpa_passphrase', ssid, password], text=True)

  # Extract the 'psk=' line that is *not* the commented passphrase
  psk_line = next(line for line in psk_output.splitlines() if line.strip().startswith("psk=") and not line.strip().startswith("#"))
  psk_value = psk_line.split("=", 1)[1]

  return psk_value


def psk_for(ssid, password):
  """The PSK to store for a password, as the settings page has always done
  it: empty for an open network, a 64-digit hexadecimal key as it is, and a
  passphrase hashed with the network name."""
  if password == '':
    return ''
  if len(password) == 64 and re.fullmatch(r'[0-9A-Fa-f]{64}', password):
    return password
  if len(password) < 8:
    return password    # not valid for WPA; NetworkManager will refuse it
  return get_psk(ssid, password)


def set_wifi_credentials(ssid, psk, connection_name="Wifi"):
    """
    Set or update the Wi-Fi credentials (SSID and PSK) for a connection.

    Parameters:
        ssid (str): The SSID of the Wi-Fi network.
        psk (str): The password for the Wi-Fi network.
        connection_name (str): The name of the connection profile (optional).
                               If not provided, defaults to the SSID.
    """
    if not connection_name:
        connection_name = ssid  # Use SSID as connection name if none provided

    try:
        if psk:
          # Connection better already exist, update the SSID and PSK
          subprocess.run(
              ["nmcli", "connection", "modify", connection_name,
               "802-11-wireless.ssid", ssid,
               "802-11-wireless-security.key-mgmt", "wpa-psk",
               "connection.autoconnect", "yes",
               "connection.autoconnect-retries", "0",
               "802-11-wireless.powersave", "2",
               "802-11-wireless.band", "bg",
               "802-11-wireless-security.psk", psk,
               "802-11-wireless-security.psk-flags", "0",
               "ipv4.dns-priority", "-100",
               "ipv4.route-metric", "100"],
              check=True,
              )
        else:
          # If no password is provided, connect without one.
          subprocess.run(
              ["nmcli", "connection", "modify", connection_name,
               "802-11-wireless.ssid", ssid,
               "802-11-wireless.band", "bg",
               "connection.autoconnect", "yes",
               "connection.autoconnect-retries", "0",
               "802-11-wireless.powersave", "2",
               "ipv4.dns-priority", "-100",
               "ipv4.route-metric", "100"],
              check=True,
              )

          subprocess.run(
              ["nmcli", "connection", "modify", connection_name,
               "remove", "802-11-wireless-security"],
              check=True,
          )



    except subprocess.CalledProcessError as e:
        log.error(str(e))
