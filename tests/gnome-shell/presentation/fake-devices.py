#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# Rig devices for captures: python-dbusmock UPower (a battery), NetworkManager
# (connected Wi-Fi) and ModemManager (a modem) on the rig's private system
# bus, so the status bar draws its indicators. run.sh starts the templates
# and runs this before the Shell.
import time

import dbus

bus = dbus.SystemBus()


def mock(name, path, iface):
    for _ in range(100):
        try:
            return dbus.Interface(bus.get_object(name, path), iface)
        except dbus.exceptions.DBusException:
            time.sleep(0.1)
    raise SystemExit(f"fake-devices: {name} never appeared")


upower = mock("org.freedesktop.UPower", "/org/freedesktop/UPower", "org.freedesktop.DBus.Mock")
upower.AddDischargingBattery("mock_BAT", "Battery", 76.0, 13680)
# SetupDisplayDevice(type battery, state discharging, percentage, energy,
# energy_full, energy_rate, time_to_empty, time_to_full, is_present, icon, warning)
upower.SetupDisplayDevice(dbus.UInt32(2), dbus.UInt32(2), 76.0, 38.0, 50.0, 10.0,
                          dbus.Int64(13680), dbus.Int64(0), True, "battery-good-symbolic", dbus.UInt32(1))

nm = mock("org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager", "org.freedesktop.DBus.Mock")
device = nm.AddWiFiDevice("mock_WiFi", "wlan0", dbus.UInt32(100))
ap = nm.AddAccessPoint(device, "Mock_AP", "Luma", "00:23:F8:7E:12:BB", dbus.UInt32(2), dbus.UInt32(2437),
                       dbus.UInt32(5400), dbus.Byte(82), dbus.UInt32(0x100))  # KEY_MGMT_PSK, the template's only secured flag
connection = nm.AddWiFiConnection(device, "Mock_Con", "Luma", "wpa-psk")
# The template never sets the device's ActiveAccessPoint; without it GNOME
# draws an activated Wi-Fi connection as offline.
wifi = mock("org.freedesktop.NetworkManager", device, "org.freedesktop.DBus.Mock")
wifi.AddProperty("org.freedesktop.NetworkManager.Device.Wireless", "ActiveAccessPoint", dbus.ObjectPath(ap))
active = nm.AddActiveConnection([device], connection, ap, "Mock_Active", dbus.UInt32(2))
# The template has no PrimaryConnection; libnm (GNOME's network indicator)
# picks the connection to draw from it.
nm.AddProperty("org.freedesktop.NetworkManager", "PrimaryConnection", dbus.ObjectPath(active))
nm.AddProperty("org.freedesktop.NetworkManager", "PrimaryConnectionType", "802-11-wireless")
nm.SetGlobalConnectionState(dbus.UInt32(70))
nm.SetConnectivity(dbus.UInt32(4))

mm = mock("org.freedesktop.ModemManager1", "/org/freedesktop/ModemManager1", "org.freedesktop.DBus.Mock")
mm.AddSimpleModem()
modem = mock("org.freedesktop.ModemManager1", "/org/freedesktop/ModemManager1/Modems/8", "org.freedesktop.DBus.Mock")
# The template's modem is enabled but not on a network (no RegistrationState),
# which Luma's cellular indicator draws as no service: register it at home.
# run.sh runs this before the Shell starts, so plain properties are read.
modem.AddProperty("org.freedesktop.ModemManager1.Modem.Modem3gpp", "RegistrationState", dbus.UInt32(1))
modem.UpdateProperties("org.freedesktop.ModemManager1.Modem", {"State": dbus.Int32(8)})
print("fake-devices: battery, Wi-Fi, modem", flush=True)
