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
| `b4250401-…` | SSID | write | ESP32 only: the wifi network to join, UTF-8. |
| `b4250402-…` | Password | write | ESP32 only: its password, UTF-8.  Not written, or empty, for an open network. |
| `b4250403-…` | Token | write | ESP32 only: the SimpleAQ device's access token. |
| `b4250404-…` | Device ID | read (ESP32: also write) | Read: the SimpleAQ device ID the device reports as now (an ESP32 that was never set up reads as its hardware ID; a Raspberry Pi that was never set up reads as empty).  Write (ESP32): the SimpleAQ device ID to report as. |
| `b4250405-…` | Status | read (Raspberry Pi: also notify) | Where the last attempt got to, see below. |
| `b4250406-…` | Provisioned | read | `1` if the device already reports as a SimpleAQ device, else `0`. |
| `b4250407-…` | Info | read | Raspberry Pi only: JSON such as `{"kind": "raspberry-pi", "model": "Raspberry Pi Zero W Rev 1.1", "firmware": "…", "setupWifi": "SimpleAQ-1a2b"}`.  A device without this characteristic is an ESP32. |
| `b4250409-…` | Key | read | Raspberry Pi only: the device's public key for sealing settings, 65 bytes (an uncompressed P-256 point).  A new one after every sealed message and every disconnection. |
| `b425040a-…` | Sealed | write | Raspberry Pi only: all the settings in one sealed message; see *Sealed settings*. |

All UUIDs end in `-fb4b-4746-b2b0-93f0e61122c6`.  A Raspberry Pi takes writes with or
without a response.

Raspberry Pi firmware before 2026-12-15 took the settings in SSID, Password,
Token, Device ID and a Server characteristic (`b4250408-…`) instead of Key and
Sealed, over a paired, encrypted link.  A client can tell which it is talking
to by whether the service has the Key characteristic.

## An attempt

1. **Raspberry Pi:** read Key, then write the settings to Sealed (see *Sealed
   settings*).  The attempt starts as soon as all of the message has arrived.
   **ESP32:** write Device ID (optional), SSID, Password (optional), then Token.
   The attempt starts once both SSID and Token have been written; values
   written within the next 0.75 seconds are still taken.
2. Read Status every second or two until it is one of the final values.  On a
   Raspberry Pi you can subscribe to Status instead; it is sent on every change.

| Status | Meaning |
|---|---|
| `IDLE` | Nothing has been tried since the device started. |
| `CONNECTING` | Trying the wifi network, then checking the token. |
| `CONNECTED` | Joined the network and reached the server the device uploads to (www.simpleaq.org on ESP32 devices; on a Raspberry Pi, the one it was given, or the one it had).  The settings are saved. |
| `NO_INTERNET` | Joined the network but could not reach that server.  The settings are saved; data is kept and sent once the server can be reached. |
| `WIFI_NOT_FOUND` | Could not join the network, and it was not in the device's scans: out of range, on 5 GHz only (SimpleAQ devices join on 2.4 GHz), or not the name typed.  Nothing was saved. |
| `WIFI_FAILED` | Could not join a network the device did see, most often because of a wrong password.  Nothing was saved. |
| `LOCKED` | The device already reports as a SimpleAQ device and the token sent does not prove ownership of it.  Nothing was saved. |
| `INVALID` | Raspberry Pi only: a value was refused (a line break or other control character, or a password of the wrong length), or the sealed message did not open (made for an older key, changed on the way, or without a wifi network or token).  Nothing was saved. |
| `FAILED` | Raspberry Pi only: something unexpected went wrong.  Nothing was saved. |

After `CONNECTED` or `NO_INTERNET`, an ESP32 device restarts after six seconds,
so the Bluetooth connection drops.  A Raspberry Pi stays connected and keeps
advertising; it applies the new settings within about a minute.

## Sealed settings

The Raspberry Pi's Key characteristic holds a P-256 public key.  To send
settings, the phone or computer:

1. makes a P-256 key pair of its own;
2. derives a shared secret by ECDH with the device's key (the 32-byte x
   coordinate), and from it a 32-byte AES key with HKDF-SHA256, with salt the
   device's public key followed by its own (65 bytes each, uncompressed) and
   info `SimpleAQ setup v1`;
3. encrypts the settings with AES-256-GCM under a random 12-byte nonce, with
   no associated data.  The settings are a UTF-8 JSON object of strings:
   - `ssid` (needed): the wifi network to join;
   - `password`: its password; left out or empty for an open network;
   - `token` (needed): the SimpleAQ device's access token;
   - `device_id`: the SimpleAQ device ID to report as; left out, the device
     keeps the one it has;
   - `server`: the address to upload to, such as
     `https://www.simpleaq.org/api/dataupload`; left out, the device keeps the
     one it has;
4. writes one message to Sealed:

| Bytes | Value |
|---|---|
| 1 | Version, `1` |
| 2 | Length of the whole message, big-endian |
| 65 | Its own public key, uncompressed |
| 12 | The nonce |
| the rest | The ciphertext, with the 16-byte tag at its end |

A message longer than the link's MTU arrives in parts; the length tells the
device when it has all of it.  At most 512 bytes.  Each device key opens one
message, so read Key again before each one.  `ble_seal.py` is the device's
side; `test_ble_seal_vector.json` is a worked example, shared with the
website's tests.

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

**Raspberry Pi:** the settings arrive sealed, encrypted by the phone or
computer with a key agreed with the device for that one message, so a listener
can't read the wifi password or token.  There is no Bluetooth pairing, and the
device forgets any pairing older firmware made and doesn't let new ones be
stored: a pairing is kept on both sides, and once one side loses its key (a
phone told to forget the device, a card rewritten) phones ask to pair again on
every connection, or stall while pairing.  Like "just works" pairing, sealing
can't prove to the phone that it is talking to the right device, as the device
has no screen to show a code on.  It does better than the legacy pairing
phones were seen to use with the Pi, which a listener present while they pair
can break.

A phone that paired with older firmware still holds that pairing, under the
device's fixed Bluetooth address.  Connecting there, it asks to encrypt with
the old key, and when the device has none, Android 17 tries to pair again by
itself and drops the connection once that is refused.  So the device advertises
under a private address instead (`Privacy = device` in
`/etc/bluetooth/main.conf`), which no phone can match to an old pairing: the
device never gave out the key that would.  The address is new at every start;
the kernel renews it after 15 minutes, and the new one is used once the current
connection ends (seen on the test Pi: unchanged through 17 minutes of
advertising, new the moment a connection ended).  A phone or computer can't
connect again to the old address after that; the website then asks for the
device to be chosen again.  Enhanced ATT is off (`Channels = 1`) because its extra channels need an
encrypted link: bluetoothd opens them towards the phone and, refused, asks the
phone to pair, which Android shows as a pairing request.  Both were found with
a Pixel 7a holding a pairing from the firmware of December 13, 2026.

**ESP32:** writes are not encrypted yet, so the wifi password can be overheard
by a nearby listener while it is sent.

On both, ownership is enforced as above.
