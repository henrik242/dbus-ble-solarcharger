#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Show Victron solar chargers on a Venus OS GX from their Bluetooth Instant Readout data.

Venus OS reads Instant Readout only for a few device types, not solar chargers. This service
reads the encrypted broadcasts from the scan that dbus-ble-sensors already runs, decrypts them
with the key from VictronConnect and publishes each charger as
com.victronenergy.solarcharger.ble_<address>. The data is read-only: DVCC cannot control these
chargers.
"""
import argparse
import ctypes
import getpass
import json
import logging
import os
import select
import signal
import struct
import subprocess
import sys
import time

sys.path.insert(1, "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python")

import dbus  # noqa: E402
import dbus.mainloop.glib  # noqa: E402
from gi.repository import GLib  # noqa: E402
from settingsdevice import SettingsDevice  # noqa: E402
from vedbus import VeDbusService  # noqa: E402

from victron_ble import (BATTERY_ALARMS, EVT_LE_META, HCI_EVENT_PKT, PRODUCTS, Yield, ad_name,  # noqa: E402
                         adv_reports, config_add, config_remove, decrypt, describe, normalize_address,
                         parse_key, parse_record, record, summary, victron_data)

VERSION = "1.6"
STALE_S = 60
# A BlueZ discovery scan halves the reports that dbus-ble-sensors gets, so scan only when no one does.
QUIET_S = 30
OWN_SCAN_S = 300
# Saves to the SD card. The yield total comes back from the yield today of the charger after a
# power cut; only the day statistics since the last save are lost.
SAVE_S = 3600
SERVICE = "/service/dbus-ble-solarcharger"
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
STATE = os.path.join(HERE, "state.json")

AF_BLUETOOTH = 31
SOCK_RAW_NONBLOCK = 3 | os.O_NONBLOCK
BTPROTO_HCI = 1
SOL_HCI = 0
HCI_FILTER = 2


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


def write_json(path, data, mode=0o644):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), mode)
        json.dump(data, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def save_state(chargers):
    # Keep the state of chargers that are no longer configured, so it comes back if they are added again.
    state = load_state()
    state.update({c.id: c.yields.state() for c in chargers.values()})
    write_json(STATE, state)
    for c in chargers.values():
        c.dirty = False


def system_bus():
    return dbus.bus.BusConnection(dbus.bus.BUS_SYSTEM)


# Values that are cleared when a device is not heard.
LIVE = {"solarcharger": ("/State", "/Dc/0/Voltage", "/Dc/0/Current", "/Yield/Power", "/Load/I"),
        "battery": ("/Dc/0/Voltage", "/Dc/0/Current", "/Dc/0/Power", "/Soc", "/ConsumedAmphours",
                    "/TimeToGo", "/Dc/1/Voltage", "/Dc/0/MidVoltage", "/Dc/0/Temperature")}
DEFAULT_NAMES = {"solarcharger": "Solar Charger", "battery": "Battery Monitor"}


class Device:
    """A solar charger or a battery monitor. The kind comes from the first record."""

    def __init__(self, address, key, state):
        self.address = address.upper()
        self.key = key
        self.id = self.address.replace(":", "").lower()
        self.kind = None
        self.service = None
        self.native = False
        self.last_seen = 0.0
        self.last_nonce = None
        self.warned_key = False
        self.failing = False
        self.yields = Yield(state)
        self.dirty = False

    def handle(self, data):
        """Handles Victron manufacturer data. Returns True when a new day started."""
        rec = None if self.native else record(data)
        if rec is None or rec[2] == self.last_nonce or self.kind not in (None, rec[1]):
            return False
        if data[7] != self.key[0]:
            if not self.warned_key:
                logging.error("%s: key does not match the device (%02x != %02x)", self.address,
                              self.key[0], data[7])
                self.warned_key = True
            return False
        self.last_nonce = rec[2]
        values = parse_record(rec[1], decrypt(self.key, data))
        self.last_seen = time.monotonic()
        rolled = False
        if rec[1] == "solarcharger":
            rolled = self.yields.update(values, self.last_seen, time.time())
            self.dirty = True
            if rolled:
                d = self.yields.days[1]
                logging.info("%s: new day; the last day had %.2f kWh, max %s W", self.address, d["Yield"],
                             d["MaxPower"])
        if self.service is None:
            self.register(rec[0], rec[1])
            rolled = True
        if rec[1] == "solarcharger":
            values.update(self.yields.paths(None if rolled else [0]))
        with self.service as s:
            s["/Connected"] = 1
            for path, value in values.items():
                s[path] = value
        return rolled

    def register(self, product_id, kind):
        self.kind = kind
        # The path dbus-ble-sensors uses for Victron devices, so the settings carry over if it ever reads these.
        base = "/Settings/Devices/victron_%s" % self.id
        self.settings = SettingsDevice(system_bus(), {
            "instance": [base + "/ClassAndVrmInstance", "%s:290" % kind, 0, 0],
            "customname": [base + "/CustomName", "", 0, 0],
        }, None)
        instance = int(self.settings["instance"].split(":")[1])
        name = PRODUCTS.get(product_id, DEFAULT_NAMES[kind])
        s = VeDbusService("com.victronenergy.%s.ble_%s" % (kind, self.id), bus=system_bus(), register=False)
        s.add_mandatory_paths(__file__, VERSION, "Bluetooth", instance, product_id, name, None, None, 1)
        # Tells systemcalc not to use the voltage of this device for Shared Voltage Sense.
        s.add_path("/Mgmt/InsecureConnection", 1)
        s.add_path("/Serial", self.address)
        s.add_path("/CustomName", self.settings["customname"], writeable=True,
                   onchangecallback=self.on_custom_name)
        if kind == "solarcharger":
            s.add_path("/Mode", 1)
            s.add_path("/NrOfTrackers", 1)
            paths = ("/ErrorCode",) + LIVE[kind] + tuple(self.yields.paths())
        else:
            paths = LIVE[kind] + tuple("/Alarms/" + a for a in BATTERY_ALARMS.values())
        for path in paths:
            s.add_path(path, None)
        s.register()
        self.service = s
        history = ", %d day(s) of history" % len(self.yields.days) if kind == "solarcharger" else ""
        logging.info("%s: %s (0x%04X), %s instance %d%s", self.address, name, product_id, kind, instance, history)

    def on_custom_name(self, path, value):
        self.settings["customname"] = value
        return True

    def step_aside(self):
        """Venus OS publishes this device itself, so stop publishing it here."""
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
                for path in LIVE[self.kind]:
                    s[path] = None


def read_config():
    try:
        with open(CONFIG) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"devices": {}}


def load_config():
    conf = read_config()
    state = load_state()
    chargers = {}
    for address, dev in conf.get("devices", {}).items():
        address = normalize_address(address)
        c = Device(address, parse_key(dev["key"]), state.get(address.replace(":", "").lower(), {}))
        chargers[c.address] = c
    return chargers


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    chargers = load_config()
    logging.info("dbus-ble-solarcharger %s, %d device(s)", VERSION, len(chargers))
    bus = dbus.SystemBus()
    loop = GLib.MainLoop()
    hci = {"fd": None, "last_report": time.monotonic(), "own_scan": None, "stopped": None, "alone": False,
           "last_save": time.monotonic()}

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
        for address, ad, _ in adv_reports(packet):
            hci["last_report"] = time.monotonic()
            charger = chargers.get(address)
            data = charger and victron_data(ad)
            if data:
                try:
                    if charger.handle(bytes(data)):
                        save()
                    charger.failing = False
                except Exception:
                    # Once until a record works again: the log is on the SD card.
                    if not charger.failing:
                        logging.exception("%s: bad record", charger.address)
                        charger.failing = True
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
        # stop, and the next quiet period starts the scan again. Log only when the mode changes:
        # the log is on the SD card.
        if hci["own_scan"] is not None:
            if now - hci["own_scan"] >= OWN_SCAN_S:
                scan(False)  # to see if another service scans
                hci["own_scan"] = None
                hci["stopped"] = hci["last_report"] = now
        elif now - hci["last_report"] >= QUIET_S:
            if not hci["alone"]:
                logging.info("no advertising reports for %d s, scanning without dbus-ble-sensors", QUIET_S)
                hci["alone"] = True
            scan(True)
            hci["own_scan"] = now
        elif hci["alone"] and hci["stopped"] is not None and now - hci["stopped"] >= QUIET_S:
            logging.info("another service scans again, stopped own scan")
            hci["alone"] = False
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


def listen(seconds, address=None):
    """Collects Victron broadcasts for some seconds: {address: {"rssi", "name", "data"}}.

    With an address, it stops at the first Instant Readout record from that device.
    """
    fd = open_hci()
    seen = {}
    end = time.monotonic() + seconds
    try:
        while time.monotonic() < end:
            if not select.select([fd], [], [], max(0, end - time.monotonic()))[0]:
                continue
            try:
                packet = os.read(fd, 512)
            except BlockingIOError:
                continue
            for a, ad, rssi in adv_reports(packet):
                d = seen.setdefault(a, {"rssi": rssi, "name": None, "data": None, "victron": False})
                d["rssi"] = rssi if rssi is not None else d["rssi"]
                d["name"] = ad_name(ad) or d["name"]
                data = victron_data(ad)
                if data is not None:
                    d["victron"] = True
                    if describe(data) is not None:
                        d["data"] = bytes(data)
                        if a == address:
                            return seen
    finally:
        os.close(fd)
    return seen


def service_running():
    return subprocess.run(["svstat", SERVICE], capture_output=True, text=True).stdout.find(": up ") >= 0


def change_config(change):
    """Runs change(conf) with the service stopped, saves the config and starts the service again."""
    running = os.path.exists(SERVICE) and service_running()
    if running:
        subprocess.run(["svc", "-d", SERVICE], check=True)
        for _ in range(50):
            if not service_running():
                break
            time.sleep(0.1)
    try:
        conf = read_config()
        result = change(conf)
        write_json(CONFIG, conf, 0o600)
        return result
    finally:
        if running:
            subprocess.run(["svc", "-u", SERVICE], check=True)
            print("restarted the service")
        elif os.path.exists(SERVICE):
            print("the service does not run; start it with: svc -u %s" % SERVICE)


def cmd_scan(args):
    conf = read_config()
    keys = {normalize_address(a): parse_key(d["key"]) for a, d in conf.get("devices", {}).items()}
    print("listening for %d s ..." % args.seconds)
    seen = listen(args.seconds)
    rows = []
    for a, d in seen.items():
        if not d["victron"]:
            continue
        info = describe(d["data"]) if d["data"] else None
        if info is None:
            product, status = "", "Instant Readout off"
        else:
            product, kind, key_byte = info
            if a in keys:
                status = "configured, key ok" if keys[a][0] == key_byte else "configured, WRONG KEY"
            else:
                status = "can be added" if kind else "not supported"
        rows.append((d["rssi"] if d["rssi"] is not None else -999, a, d["name"] or "", product, status))
    if not seen:
        print("no Bluetooth data at all: is Bluetooth on, and do Bluetooth sensors run?")
        return 1
    if not rows:
        print("no Victron devices found")
        return 0
    print("%-17s  %4s  %-20s  %-34s  %s" % ("ADDRESS", "RSSI", "NAME", "PRODUCT", "STATUS"))
    for rssi, a, name, product, status in sorted(rows, reverse=True):
        print("%-17s  %4s  %-20s  %-34s  %s" % (a, "" if rssi == -999 else rssi, name[:20], product, status))
    for a in sorted(set(keys) - set(seen)):
        print("%-17s  %4s  %-20s  %-34s  %s" % (a, "", "", "", "configured, not heard"))
    print("A device on VE.Direct can show here too. Add it only if it has no cable.")
    return 0


def published(bus, address):
    """Returns (kind, values) of the D-Bus service for a device, or None."""
    cid = address.replace(":", "").lower()
    for kind in ("solarcharger", "battery"):
        try:
            obj = bus.get_object("com.victronenergy.%s.ble_%s" % (kind, cid), "/")
            return kind, obj.GetValue(dbus_interface="com.victronenergy.BusItem")
        except dbus.DBusException:
            pass
    return None


def cmd_list(args):
    devices = read_config().get("devices", {})
    if not devices:
        print("no devices configured; add one with: %s add <address>" % sys.argv[0])
        return 0
    bus = dbus.SystemBus()
    for a in devices:
        a = normalize_address(a)
        found = published(bus, a)
        if found is None:
            print("%s  not published (no data yet, or the service does not run)" % a)
            continue
        kind, v = found

        def get(p, unit=""):
            x = v.get(p)
            return "-" if x is None or (isinstance(x, dbus.Array) and not x) else "%s%s" % (x, unit)
        head = "%s  %s, %s, instance %s, %s" % (
            a, get("ProductName"), "connected" if v.get("Connected") == 1 else "disconnected",
            get("DeviceInstance"), get("Dc/0/Voltage", " V"))
        if kind == "solarcharger":
            print("%s, %s, %s today, total %s, %s day(s) of history" % (
                head, get("Yield/Power", " W"), get("History/Daily/0/Yield", " kWh"),
                get("Yield/User", " kWh"), get("History/Overall/DaysAvailable")))
        else:
            print("%s, %s, SOC %s" % (head, get("Dc/0/Current", " A"), get("Soc", " %")))
    return 0


def ask_key(args, address):
    if args.key:
        return parse_key(args.key)
    for a, d in read_config().get("devices", {}).items():
        if normalize_address(a) == address:
            return parse_key(d["key"])
    return parse_key(getpass.getpass("key from VictronConnect: "))


def cmd_watch(args):
    """Prints the decoded records of one device. Nothing is published or saved."""
    address = normalize_address(args.address)
    key = ask_key(args, address)
    print("watching %s for %d s; nothing is published" % (address, args.seconds))
    fd = open_hci()
    last_nonce, heard = None, False
    end = time.monotonic() + args.seconds
    try:
        while time.monotonic() < end:
            if not select.select([fd], [], [], max(0, end - time.monotonic()))[0]:
                continue
            try:
                packet = os.read(fd, 512)
            except BlockingIOError:
                continue
            for a, ad, rssi in adv_reports(packet):
                data = victron_data(ad) if a == address else None
                rec = data and record(data)
                if not rec or rec[2] == last_nonce:
                    continue
                last_nonce, heard = rec[2], True
                if data[7] != key[0]:
                    print("the key does not match %s; copy it again from VictronConnect" % address)
                    return 1
                print("%s  %s  %s" % (time.strftime("%H:%M:%S"), PRODUCTS.get(rec[0], rec[1]),
                                      summary(rec[1], parse_record(rec[1], decrypt(key, data)))))
                sys.stdout.flush()
    finally:
        os.close(fd)
    if not heard:
        print("no Instant Readout record heard from %s" % address)
        return 1
    return 0


def cmd_add(args):
    address = normalize_address(args.address)
    key = parse_key(args.key or getpass.getpass("key from VictronConnect: "))
    print("waiting up to %d s for a broadcast from %s ..." % (args.wait, address))
    seen = listen(args.wait, address).get(address)
    if seen is None or seen["data"] is None:
        print("warning: no Instant Readout record heard. Check the address, and that Instant Readout is on.")
    else:
        product, kind, key_byte = describe(seen["data"])
        if not kind:
            print("%s is a %s, which this service does not read" % (address, product))
            return 1
        if key_byte != key[0]:
            print("the key does not match %s (%s); copy it again from VictronConnect" % (address, product))
            return 1
        print("%s: %s, %s" % (address, product, summary(kind, parse_record(kind, decrypt(key, seen["data"])))))
    replaced = change_config(lambda conf: config_add(conf, address, key))
    print("%s %s" % ("replaced" if replaced else "added", address))
    return 0


def cmd_remove(args):
    address = normalize_address(args.address)
    cid = address.replace(":", "").lower()
    if not config_remove(read_config(), address):
        print("%s is not configured" % address)
        return 1

    def change(conf):
        found = config_remove(conf, address)
        if found and args.purge:
            state = load_state()
            if state.pop(cid, None) is not None:
                write_json(STATE, state)
            base = "Devices/victron_%s/" % cid
            dbus.SystemBus().get_object("com.victronenergy.settings", "/Settings").RemoveSettings(
                [base + "ClassAndVrmInstance", base + "CustomName"], dbus_interface="com.victronenergy.Settings")
        return found
    change_config(change)
    print("removed %s%s" % (address, ", with its settings and history" if args.purge else
                            "; its settings and history are kept (use --purge to delete them)"))
    return 0


def cli(argv):
    p = argparse.ArgumentParser(prog=os.path.basename(sys.argv[0]),
                                description="Without a command, runs the service.")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("scan", help="show Victron devices near the GX")
    s.add_argument("--seconds", type=int, default=10)
    s.set_defaults(func=cmd_scan)
    s = sub.add_parser("list", help="show the configured devices")
    s.set_defaults(func=cmd_list)
    s = sub.add_parser("watch", help="show the live values of a device, without publishing them")
    s.add_argument("address")
    s.add_argument("key", nargs="?", help="as for add; by default the key in the config, or asked for")
    s.add_argument("--seconds", type=int, default=30)
    s.set_defaults(func=cmd_watch)
    s = sub.add_parser("add", help="add a device, or replace its key")
    s.add_argument("address")
    s.add_argument("key", nargs="?", help="the encryption key from VictronConnect, 32 hex characters. "
                   "Without it, the key is asked for, and does not go into the shell history.")
    s.add_argument("--wait", type=int, default=15, help="seconds to wait for a broadcast that checks the key")
    s.set_defaults(func=cmd_add)
    s = sub.add_parser("remove", help="remove a device")
    s.add_argument("address")
    s.add_argument("--purge", action="store_true", help="also delete its settings and history")
    s.set_defaults(func=cmd_remove)
    args = p.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, OSError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(cli(sys.argv[1:]))
    main()
