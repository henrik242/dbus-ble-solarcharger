#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Show Victron solar chargers on a Venus OS GX from their Bluetooth Instant Readout data.

Venus OS reads Instant Readout only for a few device types, not solar chargers. This service
reads the encrypted broadcasts from the scan that dbus-ble-sensors already runs, decrypts them
with the key from VictronConnect and publishes each charger as
com.victronenergy.solarcharger.ble_<address>. The data is read-only: DVCC cannot control these
chargers.
"""
import ctypes
import json
import logging
import os
import signal
import struct
import sys
import time

sys.path.insert(1, "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python")

import dbus  # noqa: E402
import dbus.mainloop.glib  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402
from gi.repository import GLib  # noqa: E402
from settingsdevice import SettingsDevice  # noqa: E402
from vedbus import VeDbusService  # noqa: E402

VERSION = "1.1"
VICTRON = 0x02E1
PREFIX_INSTANT_READOUT = 0x10
RECORD_SOLAR_CHARGER = 0x01
STALE_S = 60
# A BlueZ discovery scan halves the reports that dbus-ble-sensors gets, so scan only when no one does.
QUIET_S = 30
OWN_SCAN_S = 300
SAVE_S = 900
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
STATE = os.path.join(HERE, "state.json")

AF_BLUETOOTH = 31
SOCK_RAW_NONBLOCK = 3 | os.O_NONBLOCK
BTPROTO_HCI = 1
SOL_HCI = 0
HCI_FILTER = 2
HCI_EVENT_PKT = 0x04
EVT_LE_META = 0x3E
LE_ADV_REPORT = 0x02
LE_EXT_ADV_REPORT = 0x0D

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


def victron_data(ad):
    """Returns the Victron manufacturer data (without company id) in advertising data, or None."""
    i = 0
    while i + 1 < len(ad):
        n = ad[i]
        if n == 0 or i + 1 + n > len(ad):
            return None
        if ad[i + 1] == 0xFF and n >= 3 and ad[i + 2] | ad[i + 3] << 8 == VICTRON:
            return ad[i + 4:i + 1 + n]
        i += 1 + n
    return None


def adv_reports(packet):
    """Yields (address, advertising data) for each report in an HCI LE advertising report event."""
    if len(packet) < 5 or packet[0] != HCI_EVENT_PKT or packet[1] != EVT_LE_META:
        return
    sub, count, i = packet[3], packet[4], 5
    if sub == LE_ADV_REPORT:
        head, addr_at = 9, 2  # event type, address type, address, data length
    elif sub == LE_EXT_ADV_REPORT:
        head, addr_at = 24, 3
    else:
        return
    for _ in range(count):
        if i + head > len(packet):
            return
        n = packet[i + head - 1]
        if i + head + n > len(packet):
            return
        address = ":".join("%02X" % b for b in reversed(packet[i + addr_at:i + addr_at + 6]))
        yield address, packet[i + head:i + head + n]
        i += head + n + (1 if sub == LE_ADV_REPORT else 0)  # the legacy report ends with RSSI


def open_hci(dev=0):
    """Opens a raw HCI socket that receives LE meta events. It reads only and does not scan.

    The Python on Venus OS has no Bluetooth sockets, so this goes through libc.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.socket(AF_BLUETOOTH, SOCK_RAW_NONBLOCK, BTPROTO_HCI)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "hci socket")
    addr = struct.pack("<HHH", AF_BLUETOOTH, dev, 0)
    flt = struct.pack("<IIIHxx", 1 << HCI_EVENT_PKT, 0, 1 << (EVT_LE_META - 32), 0)
    if libc.bind(fd, addr, len(addr)) or libc.setsockopt(fd, SOL_HCI, HCI_FILTER, flt, len(flt)):
        err = ctypes.get_errno()
        os.close(fd)
        raise OSError(err, "hci%d" % dev)
    return fd


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError:
        logging.exception("%s is not valid, starting from zero", STATE)
        return {}


def save_state(chargers):
    state = {c.id: {"total": c.total, "today": c.last_today} for c in chargers.values()}
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)
    for c in chargers.values():
        c.dirty = False


def add_yield(total, last_today, today):
    """Adds the increase of today's yield to the total. A drop means that a new day started."""
    if last_today is None:
        return total
    return round(total + (today if today < last_today else today - last_today), 2)


def system_bus():
    return dbus.bus.BusConnection(dbus.bus.BUS_SYSTEM)


class Charger:
    def __init__(self, address, key, state):
        self.address = address.upper()
        self.key = key
        self.id = self.address.replace(":", "").lower()
        self.service = None
        self.native = False
        self.last_seen = 0.0
        self.last_nonce = None
        self.warned_key = False
        self.total = state.get("total", 0.0)
        self.last_today = state.get("today")
        self.dirty = False

    def handle(self, data):
        if self.native or len(data) < 9 or data[0] != PREFIX_INSTANT_READOUT or data[4] != RECORD_SOLAR_CHARGER:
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
        today = values["/History/Daily/0/Yield"]
        if today is not None:
            total = add_yield(self.total, self.last_today, today)
            if total != self.total or today != self.last_today:
                self.dirty = True
            self.total, self.last_today = total, today
        values["/Yield/User"] = values["/Yield/System"] = self.total
        if self.service is None:
            self.register(data[2] | data[3] << 8)
        self.last_seen = time.monotonic()
        with self.service as s:
            s["/Connected"] = 1
            for path, value in values.items():
                s[path] = value

    def register(self, product_id):
        # The path dbus-ble-sensors uses for Victron devices, so the settings carry over if it ever reads these.
        base = "/Settings/Devices/victron_%s" % self.id
        self.settings = SettingsDevice(system_bus(), {
            "instance": [base + "/ClassAndVrmInstance", "solarcharger:290", 0, 0],
            "customname": [base + "/CustomName", "", 0, 0],
        }, None)
        instance = int(self.settings["instance"].split(":")[1])
        name = PRODUCTS.get(product_id, "SmartSolar Charger")
        s = VeDbusService("com.victronenergy.solarcharger.ble_%s" % self.id, bus=system_bus(), register=False)
        s.add_mandatory_paths(__file__, VERSION, "Bluetooth", instance, product_id, name, None, None, 1)
        s.add_path("/Mgmt/InsecureConnection", 1)
        s.add_path("/Serial", self.address)
        s.add_path("/CustomName", self.settings["customname"], writeable=True,
                   onchangecallback=self.on_custom_name)
        s.add_path("/Mode", 1)
        s.add_path("/NrOfTrackers", 1)
        for path in ("/State", "/ErrorCode", "/Dc/0/Voltage", "/Dc/0/Current",
                     "/History/Daily/0/Yield", "/Yield/Power", "/Yield/User", "/Yield/System", "/Load/I"):
            s.add_path(path, None)
        s.register()
        self.service = s
        logging.info("%s: %s (0x%04X), device instance %d", self.address, name, product_id, instance)

    def on_custom_name(self, path, value):
        self.settings["customname"] = value
        return True

    def step_aside(self):
        """Venus OS publishes this charger itself, so stop publishing it here."""
        if self.native:
            return
        logging.info("%s: published by Venus OS, stepping aside", self.address)
        self.native = True
        if self.service is not None:
            self.service.__del__()
            self.service = None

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
    state = load_state()
    chargers = {}
    for address, dev in conf["devices"].items():
        key = bytes.fromhex(dev["key"])
        if len(key) != 16:
            raise ValueError("%s: the key must be 32 hex characters" % address)
        c = Charger(address, key, state.get(address.replace(":", "").lower(), {}))
        chargers[c.address] = c
    return chargers


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    chargers = load_config()
    logging.info("dbus-ble-solarcharger %s, %d charger(s)", VERSION, len(chargers))
    bus = dbus.SystemBus()
    loop = GLib.MainLoop()
    hci = {"fd": None, "last_report": time.monotonic(), "own_scan": None, "last_save": time.monotonic()}

    def on_packet(fd, condition):
        if condition & (GLib.IO_ERR | GLib.IO_HUP):
            logging.warning("hci0 closed")
            os.close(fd)
            hci["fd"] = None
            return False
        try:
            packet = os.read(fd, 512)
        except BlockingIOError:
            return True
        except OSError as e:
            logging.warning("hci0: %s", e)
            os.close(fd)
            hci["fd"] = None
            return False
        for address, ad in adv_reports(packet):
            hci["last_report"] = time.monotonic()
            charger = chargers.get(address)
            data = charger and victron_data(ad)
            if data:
                try:
                    charger.handle(bytes(data))
                except Exception:
                    logging.exception("%s: bad record", charger.address)
        return True

    def adapter():
        return dbus.Interface(bus.get_object("org.bluez", "/org/bluez/hci0"), "org.bluez.Adapter1")

    def scan(start):
        try:
            if start:
                adapter().SetDiscoveryFilter({"Transport": "le", "DuplicateData": True})
                adapter().StartDiscovery()
            else:
                adapter().StopDiscovery()
        except dbus.DBusException as e:
            if e.get_dbus_name() not in ("org.bluez.Error.InProgress", "org.bluez.Error.Failed"):
                logging.warning("cannot %s the scan: %s", "start" if start else "stop", e.get_dbus_message())

    def tick():
        now = time.monotonic()
        if hci["fd"] is None:
            try:
                hci["fd"] = open_hci()
                GLib.io_add_watch(hci["fd"], GLib.IO_IN | GLib.IO_ERR | GLib.IO_HUP, on_packet)
                logging.info("listening on hci0")
            except OSError as e:
                logging.warning("cannot open hci0: %s", e)
        # BlueZ keeps one scan per client and drops it when bluetoothd restarts. Then the reports
        # stop, and the next quiet period starts the scan again.
        if hci["own_scan"] is not None:
            if now - hci["own_scan"] >= OWN_SCAN_S:
                logging.info("stopping own scan, to see if another service scans")
                scan(False)
                hci["own_scan"] = None
                hci["last_report"] = now
        elif now - hci["last_report"] >= QUIET_S:
            logging.info("no advertising reports for %d s, scanning", QUIET_S)
            scan(True)
            hci["own_scan"] = now
        names = bus.list_names()
        for c in chargers.values():
            if any(n.endswith(".victron_" + c.id) for n in names):
                c.step_aside()
            c.check_stale()
        if now - hci["last_save"] >= SAVE_S:
            save()
        return True

    def save():
        hci["last_save"] = time.monotonic()
        if any(c.dirty for c in chargers.values()):
            try:
                save_state(chargers)
            except OSError as e:
                logging.warning("cannot save %s: %s", STATE, e)

    def stop():
        save()
        loop.quit()
        return False

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, stop)
    tick()
    GLib.timeout_add_seconds(10, tick)
    loop.run()


if __name__ == "__main__":
    main()
