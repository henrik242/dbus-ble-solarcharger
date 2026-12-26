#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Show Victron solar chargers on a Venus OS GX from their Bluetooth Instant Readout data.

Venus OS reads Instant Readout only for a few device types, not solar chargers. This service
listens for the encrypted broadcasts through BlueZ, decrypts them with the key from
VictronConnect and publishes each charger as com.victronenergy.solarcharger.ble_<address>.
The data is read-only: DVCC cannot control these chargers.
"""
import json
import logging
import os
import sys
import time

sys.path.insert(1, "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python")

import dbus  # noqa: E402
import dbus.mainloop.glib  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402
from gi.repository import GLib  # noqa: E402
from settingsdevice import SettingsDevice  # noqa: E402
from vedbus import VeDbusService  # noqa: E402

VERSION = "1.0"
VICTRON = 0x02E1
PREFIX_INSTANT_READOUT = 0x10
RECORD_SOLAR_CHARGER = 0x01
STALE_S = 60
CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

PRODUCTS = {
    0xA053: "SmartSolar MPPT 75/15",
    0xA054: "SmartSolar MPPT 75/10",
    0xA055: "SmartSolar MPPT 100/15",
    0xA056: "SmartSolar MPPT 100/30",
    0xA057: "SmartSolar MPPT 100/50",
    0xA058: "SmartSolar MPPT 150/35",
    0xA05A: "SmartSolar MPPT 150/45",
    0xA05B: "SmartSolar MPPT 150/60",
    0xA05C: "SmartSolar MPPT 150/70",
    0xA05D: "SmartSolar MPPT 150/85",
    0xA05E: "SmartSolar MPPT 150/100",
}


def decrypt(key, data):
    """Decrypts the payload of an Instant Readout record (manufacturer data without company id)."""
    iv = bytes(data[5:7]) + bytes(14)
    d = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
    return d.update(bytes(data[8:])) + d.finalize()


def parse_solar(payload):
    """Parses a decrypted solar charger record. Values the charger does not have are None."""
    bits = int.from_bytes(payload, "little")

    def take(n, signed=False, na=None):
        nonlocal bits
        v = bits & ((1 << n) - 1)
        bits >>= n
        if v == na:
            return None
        if signed and v >= 1 << (n - 1):
            v -= 1 << n
        return v

    state = take(8, na=0xFF)
    error = take(8, na=0xFF)
    voltage = take(16, signed=True, na=0x7FFF)
    current = take(16, signed=True, na=0x7FFF)
    yield_today = take(16, na=0xFFFF)
    pv_power = take(16, na=0xFFFF)
    load = take(9, na=0x1FF)
    return {
        "/State": state,
        "/ErrorCode": error,
        "/Dc/0/Voltage": None if voltage is None else round(voltage * 0.01, 2),
        "/Dc/0/Current": None if current is None else round(current * 0.1, 1),
        "/History/Daily/0/Yield": None if yield_today is None else round(yield_today * 0.01, 2),
        "/Yield/Power": pv_power,
        "/Load/I": None if load is None else round(load * 0.1, 1),
    }


def system_bus():
    return dbus.bus.BusConnection(dbus.bus.BUS_SYSTEM)


class Charger:
    def __init__(self, address, key):
        self.address = address.upper()
        self.key = key
        self.id = self.address.replace(":", "").lower()
        self.service = None
        self.last_seen = 0.0
        self.last_nonce = None
        self.warned_key = False

    def handle(self, data):
        if len(data) < 9 or data[0] != PREFIX_INSTANT_READOUT or data[4] != RECORD_SOLAR_CHARGER:
            return
        nonce = data[5] | data[6] << 8
        if nonce == self.last_nonce:
            return
        if data[7] != self.key[0]:
            if not self.warned_key:
                logging.error("%s: key does not match the device (%02x != %02x)", self.address,
                              self.key[0], data[7])
                self.warned_key = True
            return
        self.last_nonce = nonce
        values = parse_solar(decrypt(self.key, data))
        if self.service is None:
            self.register(data[2] | data[3] << 8)
        self.last_seen = time.monotonic()
        with self.service as s:
            s["/Connected"] = 1
            for path, value in values.items():
                s[path] = value

    def register(self, product_id):
        base = "/Settings/Devices/ble_%s" % self.id
        self.settings = SettingsDevice(system_bus(), {
            "instance": [base + "/ClassAndVrmInstance", "solarcharger:290", 0, 0],
            "customname": [base + "/CustomName", "", 0, 0],
        }, None)
        instance = int(self.settings["instance"].split(":")[1])
        name = PRODUCTS.get(product_id, "SmartSolar Charger")
        s = VeDbusService("com.victronenergy.solarcharger.ble_%s" % self.id, bus=system_bus(), register=False)
        s.add_mandatory_paths(__file__, VERSION, "Bluetooth", instance, product_id, name, None, None, 1)
        s.add_path("/Serial", self.address)
        s.add_path("/CustomName", self.settings["customname"], writeable=True,
                   onchangecallback=self.on_custom_name)
        s.add_path("/Mode", 1)
        s.add_path("/NrOfTrackers", 1)
        for path in ("/State", "/ErrorCode", "/Dc/0/Voltage", "/Dc/0/Current",
                     "/History/Daily/0/Yield", "/Yield/Power", "/Load/I"):
            s.add_path(path, None)
        s.register()
        self.service = s
        logging.info("%s: %s (0x%04X), device instance %d", self.address, name, product_id, instance)

    def on_custom_name(self, path, value):
        self.settings["customname"] = value
        return True

    def check_stale(self):
        if self.service is None or time.monotonic() - self.last_seen < STALE_S:
            return
        if self.service["/Connected"] == 1:
            logging.warning("%s: no data for %d s", self.address, STALE_S)
            with self.service as s:
                s["/Connected"] = 0
                for path in ("/State", "/Dc/0/Voltage", "/Dc/0/Current", "/Yield/Power", "/Load/I"):
                    s[path] = None


def load_config():
    with open(CONFIG) as f:
        conf = json.load(f)
    chargers = {}
    for address, dev in conf["devices"].items():
        key = bytes.fromhex(dev["key"])
        if len(key) != 16:
            raise ValueError("%s: the key must be 32 hex characters" % address)
        chargers[address.upper()] = Charger(address, key)
    return chargers


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    chargers = load_config()
    logging.info("dbus-ble-solarcharger %s, %d charger(s)", VERSION, len(chargers))
    bus = dbus.SystemBus()
    paths = {"/org/bluez/hci0/dev_" + a.replace(":", "_"): c for a, c in chargers.items()}

    def on_changed(iface, changed, invalidated, path=None):
        charger = paths.get(path)
        if charger is None or iface != "org.bluez.Device1":
            return
        md = changed.get("ManufacturerData")
        if md and VICTRON in md:
            try:
                charger.handle(bytes(md[VICTRON]))
            except Exception:
                logging.exception("%s: bad record", charger.address)

    bus.add_signal_receiver(on_changed, "PropertiesChanged", "org.freedesktop.DBus.Properties",
                            "org.bluez", path_keyword="path")

    def keep_scanning():
        # BlueZ keeps one scan per client. Ask again so the scan comes back after a bluetoothd restart.
        try:
            adapter = dbus.Interface(bus.get_object("org.bluez", "/org/bluez/hci0"), "org.bluez.Adapter1")
            adapter.SetDiscoveryFilter({"Transport": "le", "DuplicateData": True})
            adapter.StartDiscovery()
            logging.info("scanning")
        except dbus.DBusException as e:
            if e.get_dbus_name() != "org.bluez.Error.InProgress":
                logging.warning("cannot scan: %s", e.get_dbus_message())
        for c in chargers.values():
            c.check_stale()
        return True

    keep_scanning()
    GLib.timeout_add_seconds(10, keep_scanning)
    GLib.MainLoop().run()


if __name__ == "__main__":
    main()
