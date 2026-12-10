# Bluetooth setup

SimpleAQ devices can be set up over Bluetooth Low Energy: a phone or computer
sends the device the wifi network to join and the SimpleAQ device it reports
as.  The same Bluetooth service is offered by:

- ESP32 devices (`SimpleAQ-Device-ESP`), while they are waiting to be set up;
- Raspberry Pi devices (this repository, `ble_setup.py`), all the time.

It is used by the SimpleAQ Android app and by the guided setup at
<https://www.simpleaq.org/setup>, which talks to the device with Web Bluetooth
(Chrome and Edge on Android, Windows, macOS and ChromeOS).

## The service

Service `b4250400-fb4b-4746-b2b0-93f0e61122c6`, advertised.  ESP32 devices
advertise the name `SimpleAQ_Setup`; Raspberry Pi devices advertise the name of
their setup wifi, such as `SimpleAQ-1a2b`.

| UUID | Name | Access | Value |
|---|---|---|---|
| `b4250401-…` | SSID | write | The wifi network to join, UTF-8. |
| `b4250402-…` | Password | write | Its password, UTF-8.  Not written, or empty, for an open network. |
| `b4250403-…` | Token | write | The SimpleAQ device's access token. |
| `b4250404-…` | Device ID | read, write | Read: the SimpleAQ device ID the device reports as now (an ESP32 that was never set up reads as its hardware ID; a Raspberry Pi that was never set up reads as empty).  Write: the SimpleAQ device ID to report as. |
| `b4250405-…` | Status | read (Raspberry Pi: also notify) | Where the last attempt got to, see below. |
| `b4250406-…` | Provisioned | read | `1` if the device already reports as a SimpleAQ device, else `0`. |
| `b4250407-…` | Info | read | Raspberry Pi only: JSON such as `{"kind": "raspberry-pi", "model": "Raspberry Pi Zero W Rev 1.1", "firmware": "…", "setupWifi": "SimpleAQ-1a2b"}`.  A device without this characteristic is an ESP32. |
| `b4250408-…` | Server | write | Raspberry Pi only: the address to upload to, such as `https://www.simpleaq.org/api/dataupload`.  Not written: the device keeps the one it has.  ESP32 devices always upload to www.simpleaq.org. |

All UUIDs end in `-fb4b-4746-b2b0-93f0e61122c6`.  A Raspberry Pi takes writes with or
without a response; the SimpleAQ app writes without one, browsers with one.

## An attempt

1. Write Device ID (optional), Server (optional, Raspberry Pi), SSID, Password
   (optional), then Token.  The attempt starts once both SSID and Token have
   been written; values written within the next 0.75 seconds are still taken.
2. Read Status every second or two until it is one of the final values.  On a
   Raspberry Pi you can subscribe to Status instead; it is sent on every change.

| Status | Meaning |
|---|---|
| `IDLE` | Nothing has been tried since the device started. |
| `CONNECTING` | Trying the wifi network, then checking the token. |
| `CONNECTED` | Joined the network and reached www.simpleaq.org.  The settings are saved. |
| `NO_INTERNET` | Joined the network but could not reach www.simpleaq.org.  The settings are saved; data is kept and sent once the internet works. |
| `WIFI_FAILED` | Could not join the network: wrong name or password, out of range, or a 5 GHz network.  Nothing was saved. |
| `LOCKED` | The device already reports as a SimpleAQ device and the token sent does not prove ownership of it.  Nothing was saved. |
| `INVALID` | Raspberry Pi only: a value was refused (a line break or other control character, or a password of the wrong length).  Nothing was saved. |
| `FAILED` | Raspberry Pi only: something unexpected went wrong.  Nothing was saved. |

After `CONNECTED` or `NO_INTERNET`, an ESP32 device restarts after six seconds,
so the Bluetooth connection drops.  A Raspberry Pi stays connected and keeps
advertising; it applies the new settings within about a minute.

## Ownership

A device that already reports as a SimpleAQ device only accepts new settings
from its owner.  The token sent with them must be:

- the token the device already has, for the same device ID (or with no
  Device ID written); or
- a token SimpleAQ accepts for the device's current ID (the owner made a new
  token); or
- anything, if SimpleAQ says the device's current ID no longer exists (it was
  deleted).

The device checks with SimpleAQ by uploading an empty file.  A Raspberry Pi
that is online checks over the network it has, before it tries the new one, so
nobody nearby can take it offline by sending it networks to try; otherwise the
check goes over the network just joined.  If the device cannot check, it
refuses (`LOCKED`).

## Security

Bluetooth writes are not encrypted, so the wifi password can be overheard by a
nearby listener while it is sent, as with the setup wifi.  Ownership is
enforced as above.
