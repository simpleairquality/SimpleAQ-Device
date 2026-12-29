#!/bin/bash -e

cp -R /simpleaq "${ROOTFS_DIR}"

# Install SimpleAQ requirements.
# We force the upgrade to break system packages if needed.
on_chroot << EOF
    export PIP_BREAK_SYSTEM_PACKAGES=1

    python3 -m pip install --upgrade pip
    python3 -m pip install -r /simpleaq/requirements.txt
EOF

# Load i2c module at runtime.
echo i2c-dev >> "${ROOTFS_DIR}/etc/modules"

# Set up a system-scoped systemd service.
# This is actually necessary because user-scoped services will not actually
# run until the user first logs in, and by default will terminate when the
# user logs out.  We obviously cannot rely on FIRST_USER_NAME ever logging
# in for most users.
# https://github.com/torfsen/python-systemd-tutorial is awesome.
cp files/simpleaq.service "${ROOTFS_DIR}/etc/systemd/system"
cp files/hostap_config.service "${ROOTFS_DIR}/etc/systemd/system"
cp files/simpleaq_ble.service "${ROOTFS_DIR}/etc/systemd/system"
cp files/wifi.nmconnection "${ROOTFS_DIR}/etc/NetworkManager/system-connections/"
cp files/NetworkManager.conf "${ROOTFS_DIR}/etc/NetworkManager/NetworkManager.conf"
cp files/chrony.conf "${ROOTFS_DIR}/etc/chrony/chrony.conf"
# The setup wifi: hostapd on ap0, with dnsmasq for addresses and the
# simpleaq.setup name.  NetworkManager keeps wlan0 and leaves ap0 alone
# (NetworkManager.conf).  See setup_wifi.py and issue #121.
mkdir -p "${ROOTFS_DIR}/etc/hostapd" "${ROOTFS_DIR}/etc/simpleaq-ap"
cp files/simpleaq-ap.conf "${ROOTFS_DIR}/etc/hostapd/simpleaq.conf"
cp files/simpleaq-ap-dnsmasq.conf "${ROOTFS_DIR}/etc/simpleaq-ap/dnsmasq.conf"
cp files/simpleaq-ap-interface "${ROOTFS_DIR}/usr/local/bin/simpleaq-ap-interface"
cp files/simpleaq-ap.service "${ROOTFS_DIR}/etc/systemd/system"
cp files/simpleaq-ap-dhcp.service "${ROOTFS_DIR}/etc/systemd/system"
cp files/wifi-watchdog.sh "${ROOTFS_DIR}/usr/local/bin/wifi-watchdog.sh"
cp files/wifi-watchdog.service "${ROOTFS_DIR}/etc/systemd/system"
cp files/wifi-watchdog.timer "${ROOTFS_DIR}/etc/systemd/system"
mkdir -p "${ROOTFS_DIR}/etc/NetworkManager/dispatcher.d"
cp files/90-simpleaq-ap-channel "${ROOTFS_DIR}/etc/NetworkManager/dispatcher.d/90-simpleaq-ap-channel"

# SimpleAQ uses python-dotenv.
# We will set the environment variables for SimpleAQ at the system level.
on_chroot << EOF
        cat /simpleaq/example.env | grep -v "image_name=" >> /etc/environment
        echo image_name=${IMG_NAME} >> /etc/environment
EOF

# Make sure our service has the right permissions and that it starts on boot.
on_chroot << EOF
        chown root:root /etc/systemd/system/simpleaq.service
        chmod 644 /etc/systemd/system/simpleaq.service
        systemctl enable simpleaq

        chown root:root /etc/hostapd/simpleaq.conf
        chmod 600 /etc/hostapd/simpleaq.conf
        chown root:root /etc/simpleaq-ap/dnsmasq.conf
        chmod 644 /etc/simpleaq-ap/dnsmasq.conf
        chown root:root /usr/local/bin/simpleaq-ap-interface
        chmod 755 /usr/local/bin/simpleaq-ap-interface
        chown root:root /etc/systemd/system/simpleaq-ap.service /etc/systemd/system/simpleaq-ap-dhcp.service
        chmod 644 /etc/systemd/system/simpleaq-ap.service /etc/systemd/system/simpleaq-ap-dhcp.service
        systemctl enable simpleaq-ap simpleaq-ap-dhcp
        # Debian's own hostapd service stays off: simpleaq-ap runs the setup wifi.
        systemctl mask hostapd.service

        chown root:root /etc/systemd/system/hostap_config.service
        chmod 644 /etc/systemd/system/hostap_config.service
        systemctl enable hostap_config
        chown root:root /etc/systemd/system/simpleaq_ble.service
        chmod 644 /etc/systemd/system/simpleaq_ble.service
        systemctl enable simpleaq_ble

        chown root:root /usr/local/bin/wifi-watchdog.sh
        chmod 755 /usr/local/bin/wifi-watchdog.sh
        chown root:root /etc/systemd/system/wifi-watchdog.service
        chmod 644 /etc/systemd/system/wifi-watchdog.service
        chown root:root /etc/systemd/system/wifi-watchdog.timer
        chmod 644 /etc/systemd/system/wifi-watchdog.timer
        systemctl enable wifi-watchdog.timer

        chown root:root /etc/NetworkManager/dispatcher.d/90-simpleaq-ap-channel
        chmod 755 /etc/NetworkManager/dispatcher.d/90-simpleaq-ap-channel

        chown root:root /etc/NetworkManager/system-connections/wifi.nmconnection
        chmod 600 /etc/NetworkManager/system-connections/wifi.nmconnection
EOF

# Delete now-unnecessary custom pigen stuff.
on_chroot << EOF
        rm -rf /simpleaq/custom_pigen
EOF


# Bluetooth is used only for setup, which is Bluetooth Low Energy.  Without
# classic Bluetooth a phone cannot pick the wrong transport when it connects.
#
# Privacy: the device advertises under a private address instead of its fixed
# one, new at every start (the kernel renews it after 15 minutes, and the new
# one is used once the current connection ends).  A phone that paired with
# this device under older firmware keeps keys for the fixed address, and when
# it connects there it asks to encrypt with them; the device has no keys, so
# Android then tries to pair again by itself and drops the connection when
# that is refused.  No phone can match the private address to the old pairing
# (this device never gave out the key that would allow it).
#
# Channels = 1 turns off Enhanced ATT, whose extra channels need an encrypted
# link: bluetoothd opens them towards the phone and, refused, asks the phone
# to pair, which Android shows as a pairing request.
on_chroot << EOF
        sed -i 's/^#*ControllerMode *=.*/ControllerMode = le/' /etc/bluetooth/main.conf
        sed -i 's/^#*Privacy *=.*/Privacy = device/' /etc/bluetooth/main.conf
        sed -i 's/^#*Channels *=.*/Channels = 1/' /etc/bluetooth/main.conf
        grep -q '^ControllerMode = le' /etc/bluetooth/main.conf
        grep -q '^Privacy = device' /etc/bluetooth/main.conf
        grep -q '^Channels = 1' /etc/bluetooth/main.conf
EOF

# The Bluetooth setup opens the sealed settings with Debian's
# python3-cryptography (00-packages), as pip can't build that package on a
# Raspberry Pi.  Fail the build here rather than at setup time.
on_chroot << EOF
        python3 -c 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM'
EOF

cp files/gpsd "${ROOTFS_DIR}/etc/default/gpsd"

# Also enable gpsd
on_chroot << EOF
        systemctl enable gpsd
        adduser gpsd dialout
        adduser gpsd tty
EOF

# Don't let logs get too big.
on_chroot << EOF
        sed -i '/SystemMaxUse/c\SystemMaxUse=10M' /etc/systemd/journald.conf
EOF

# Choose a better HostAP name than just "SimpleAQ" if nothing else is provided. 
# This file also has firewall safeguards.
cp files/rc.local "${ROOTFS_DIR}/etc/rc.local"

# Disable firewall safeguards for debug builds: the same rc.local without its
# firewall lines, so the two cannot drift apart.
if [ ${ENABLE_SSH} -eq 1 ]
then
        sed '/^# Don.t allow any connections/,/-j DROP$/d' files/rc.local > "${ROOTFS_DIR}/etc/rc.local"
        if grep -q iptables "${ROOTFS_DIR}/etc/rc.local"; then
                echo "rc.local for the debug build still has firewall rules"
                exit 1
        fi
fi

on_chroot << EOF
        chown root:root /etc/rc.local
        chmod a+x /etc/rc.local
EOF


