# SimpleAQ-Device

Generic firmware for a Raspberry Pi based SimpleAQ device.

If you want a more detailed overview of the design, see our [design document](docs/how_it_works.md) here.

# I Just Want to Image My Device

## Downloading an Image

Download the newest image from [Releases](https://github.com/simpleairquality/SimpleAQ-Device/releases/latest): the file named like `SimpleAQ-v2026.12.24.img.xz`.
Releases are named for the day they were made.
Each one says what changed, and gives the file's SHA-256 if you want to check your download (`sha256sum -c SimpleAQ-v2026.12.24.img.xz.sha256`).

For an image of code that isn't released yet, select [Actions](/actions) in this repository, then a successful Build Image run.
At the bottom of its page are Artifacts: the one without INSECURE-DEBUG in its name is the image, zipped (`unzip` it to get the `.img` file).

## Writing the Image

The easiest way is [Raspberry Pi Imager](https://www.raspberrypi.com/software/): choose your Raspberry Pi model, then Choose OS, Use Custom, and the `.img.xz` file you downloaded, then your MicroSD card.
When it asks whether to apply OS customisation settings, answer **No**: the device is set up on the SimpleAQ website after it starts.
[balenaEtcher](https://etcher.balena.io/) works too.
Neither needs the file unpacked.

To write it from a Linux command line instead, first find the device corresponding to your MicroSD card.
```bash
sudo fdisk -l | grep MicroSD -B 1 -A 5
```

Now you will have a list of all MicroSD cards attached to your system, whether mounted or not.
The device name will look like `/dev/sdx`, where x is some letter.
It is **critical** that you select the correct device name, or you **will** cause unwanted data loss on your host system.

Next, we must ensure that the device is not mounted.
```bash
df -h | grep /dev/sdx
```
where `/dev/sdx/` is the device name for your MicroSD card will show whether your device is mounted.

For each mounted partition listed, unmount it with
```bash
sudo umount /dev/sdxy
```
where `x` is your device's letter that you found with `fdisk` and `y` may be a number.

It may be the case that your drive wasn't mounted at all.
In any event, if your device is mounted, the following step will not work.

Now we will write your image with
```bash
xzcat SimpleAQ-v2026.12.24.img.xz | sudo dd bs=4M of=/dev/sdx conv=fsync status=progress
```
where `x` is your device's letter that you found with `fdisk` above.
(For an unzipped `.img` from Actions: `sudo dd bs=4M of=/dev/sdx if=your_image_file.img conv=fsync status=progress`.)
This step may take a while.

You should now be able to mount the `ext4` Linux partition of your written image to inspect the written files.

## Making a release

For maintainers.
Tag the commit on `main` with the day's date, with a message saying what changed for people installing it, and push the tag:
```bash
git tag -a v2026.12.24 -m "What changed since the last release." origin/main
git push origin v2026.12.24
```
A second release on the same day is `v2026.12.24.1`.
The tag starts the Build Image workflow, which builds the image (about 45 minutes), compresses it, and publishes a release with the tag's message, the image and its SHA-256.
A tag that isn't a date fails at once.
If the release fails part way, run Build Image again from [Actions](/actions) with the tag as `release_tag`: it builds that tag's code and replaces the release's files.

# Dev Quickstart

## First Time

You can install needed dependencies in `virtualenv` with:
```bash
virtualenv venv -p python3
source venv/bin/activate
pip install -r requirements.txt
```

When you return to your work later, you can simply use:
```bash
source venv/bin/activate
```

## The Flask HostAP Configuration Tool

You can run this locally to test it out.
```bash
cp example.env .env
source .env
flask run
```

## Manually Configuring Your Device To Connect to Wifi

You can configure Wifi on your device without using `ssh`.
First, insert the imaged MicroSD card into a standard card reader, then edit `/etc/wpa_supplicant/wpa_supplicant-wlan0.conf` in the root filesystem "rootfs".
At the end of the file, add:

```
network={
    ssid="Your Wireless Network ID Here!"
    psk="Your Wireless Network Password Here!"
}
```

Note that if you are concerned about the security of storing your key in plain-text, you can run:
```bash
wpa_passphrase YourWirelessNetworkID YourWirelessNetworkPassword
```
and get a hash that you can use in the PSK field instead.

## SSH Into your SimpleAQ Device For Testing

Our build process automatically creates Raspbian images appropriate for both a production environment and for development.
In order to SSH into your SimpleAQ device, you will need to select a development image labeled INSECURE-DEBUG.
These devices use the default username `pi` and the default password `simpleaq` and would be compromised immediately if placed on the public internet.

Note that since our transition to `systemd-networkd` based networking, **link-local connections through your device's data/peripherals USB port are no longer supported.**
You have two options to connect to your device.

1.  If you have configured wifi in the step above, you may use your router to find the `simpleaq` device's IP address on your network, then connect with e.g., `ssh pi@192.168.1.xxx`.
2.  If your device's wifi is not configured, you can connect through the device's `hostap` network by connecting to wireless at `SimpleAQ-xxxx`.   Then, connect with `ssh pi@192.168.4.1`.
3.  You can connect a keyboard to the device's data/peripheral port and a monitor to the device's HDMI pirt.

Our devices automatically switch between `hostap` and `wlan` modes based on whether `wlan` is working.  
Therefore, if you have a correctly configured and working `wlan` connection, `ssh` into your `hostap` connection will not work.
A service will periodically retry the `wlan` connection, but in doing so it will briefly take down the `hostap`.

## Manually Configuring Your Device To Write Data to InfluxDB

### Create a Temporary InfluxDB Instance For Testing

First, you'll need an instance of [InfluxDB](https://github.com/influxdata/influxdb) to write into!
If you already have one, you can skip this step.

If you need a temporary instance for testing purposes, you can create one using:
```bash
docker run -p 8086:8086 \
           -e DOCKER_INFLUXDB_INIT_USERNAME=influx_dev_user \
           -e DOCKER_INFLUXDB_INIT_PASSWORD=influx_not_secure \
           -e DOCKER_INFLUXDB_INIT_ORG=my_org \
           -e DOCKER_INFLUXDB_INIT_BUCKET=my_bucket \
           -e DOCKER_INFLUXDB_INIT_MODE=setup \
           -e DOCKER_INFLUXDB_INIT_ADMIN_TOKEN=not_secure_admin_token \
           --network host \
           influxdb:latest
```

The InfluxDB instance will now be running on port 8086 on the host machine.
You will also need to find the IP address of the host machine so that the device can write into it.
One way to find the local IP address is using `ifconfig`.
It may be helpful to confirm that you can connect to http://HOST.IP.ADDRESS.HERE:8086 from a web browser on a machine on the same network as your device.
If InfluxDB is set up properly and accessible, you will see a login page for InfluxDB.

### Configuring Your Device

#### Using the HostAP network

When you boot your SimpleAQ image, it should start a HostAP network with a name like SimpleAQ-xxxx, and a default password of SimpleAQ.
If you connect to the HostAP network with any device, navigate to [http://192.168.4.1](http://192.168.4.1) or [http://simpleaq.setup](http://simpleaq.setup) in a web browser.
On this page, you will be able to change relevant settings.
The HostAP network stays on after the device has joined your wifi, so anyone nearby who knows its password can open this page: it does not show the saved wifi password or access token (they appear as `••••••••`; leave them as they are to keep them), and its logs leave out what was sent.

#### Using Bluetooth

The device also offers its settings over Bluetooth Low Energy, as SimpleAQ's ESP32 devices do, under the name of its HostAP network.
The guided setup at [https://www.simpleaq.org/setup](https://www.simpleaq.org/setup) uses it from Chrome or Edge (on Android, Windows, macOS or ChromeOS), with no wifi switching.
The phone or computer pairs with the device when it first sends a setting, so the settings travel encrypted.
The device tries the new wifi network before it keeps it, and a device that already reports to SimpleAQ only takes new settings from its owner.
The protocol is in [docs/ble_setup.md](docs/ble_setup.md); the service is `ble_setup.py` (`simpleaq_ble.service`).
To try it from a computer, see `tools` in SimpleAQ-Device-ESP, which speaks the same protocol, or run the tests: `python3 -m unittest test_ble_setup_session test_pi_setup_system test_settings_safety test_hostap_config`.

#### Manually

In order to connect the device to the backend, you will need a valid org, bucket and token.
If you used the example above, you can use "my\_org", "my\_bucket" and "not\_secure\_admin\_token".

You do not need `ssh` to configure your device.
First, put your imaged MicroSD card into a card reader.
Edit `/etc/environment` in the root filesystem "rootfs".
If you're following the example above, the relevant fields would then be:
```
influx_org=my_org
influx_bucket=my_bucket
influx_token=not_secure_admin_token
influx_server=http://HOST.IP.ADDRESS.HERE:8086
```

If everything is configured correctly and the device has network connectivity, your device should be auto-configured on boot and automatically start sending readings to InfluxDB.

## Reporting to Home Assistant

A device can also send its readings to [Home Assistant](https://www.home-assistant.io/), over MQTT. This is in addition to SimpleAQ or InfluxDB, not instead of it. Home Assistant needs an MQTT broker, for example its Mosquitto add-on, and its MQTT integration.

To set it up:
- **Settings page:** join the device's setup wifi and fill in the Home Assistant (MQTT) rows of the settings page.
- **Card:** alternatively, set these in `/etc/environment` on the card:
  ```
  mqtt_host=homeassistant.local
  mqtt_port=1883
  mqtt_username=simpleaq
  mqtt_password=the broker user's password
  mqtt_tls=0
  homeassistant_discovery_prefix=homeassistant
  ```
  Only `mqtt_host` is required, and leaving it empty turns this off. The port defaults to 1883, or 8883 with `mqtt_tls=1`. The page never shows a saved password; leave its field empty to keep it.

**TLS** (`mqtt_tls=1`) checks the broker's certificate against the certificate authorities the device trusts, as a browser does. So the broker needs a certificate from a public authority, such as Let's Encrypt, issued for the name in `mqtt_host`. A self-signed certificate won't work; on your own network, use plain MQTT instead. If the certificate is refused, the device's log says so (settings page, `/debug/simpleaq/`).

Within a minute of the next start, the device appears in Home Assistant (Settings, Devices & services, MQTT) under its setup wifi's name, with a sensor for each reading. This uses Home Assistant's [MQTT discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery), so nothing has to be configured on the Home Assistant side.

**Topics:**
- **Discovery:** `homeassistant/sensor/<node>/<reading>/config` (retained).
- **Each reading:** `simpleaq/<node>/<reading>`.
- **Availability:** `simpleaq/<node>/availability`, `online` or `offline`, retained and set as the last will.
- **Example:** `simpleaq/simpleaq_1a2b3c4d5e6f/sen5x_pm2_5_ug_m3` carries `4.2`.

`<node>` is derived from the card's machine id, so it changes only when the card is reflashed.

**Limits:**
- Home Assistant gets readings as they are taken. Readings held back during an outage go to the SimpleAQ or InfluxDB server as usual, but are not replayed to Home Assistant.
- A sensor Home Assistant hasn't heard from in five collection intervals (at least five minutes) shows as unavailable.
- Position and the clock are not sent.
- The broker's user name and password can't contain `'`, `\` or `${`.

# Troubleshooting

## Boot

`bootlogd` is installed in our images.
Therefore, if booting fails for any reason, you can insert the MicroSD card into a standard reader, then check the root file system "rootfs" for boot errors using

```bash
sed 's/\^\[/\o33/g;s/\[1G\[/\[27G\[/' var/log/boot
```

## Service

If there is an issue with the service, you can `ssh` into the device using the instructions above, then run

```bash
sudo service simpleaq status
```

to explore the issue.
