# SPDX-License-Identifier: GPL-2.0-or-later
"""Victron Instant Readout: HCI reports, decryption, solar charger records and daily history.

Plain Python with no D-Bus, so the tests run on any computer.
"""
import re

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

VICTRON = 0x02E1
PREFIX_INSTANT_READOUT = 0x10
RECORD_SOLAR_CHARGER = 0x01
HCI_EVENT_PKT = 0x04
EVT_LE_META = 0x3E
LE_ADV_REPORT = 0x02
LE_EXT_ADV_REPORT = 0x0D
DAYS = 31
ERRORS = 4
# Charge states that the history counts: bulk, absorption and float.
STATE_TIMES = {3: "TimeInBulk", 4: "TimeInAbsorption", 5: "TimeInFloat"}
# A longer gap between two records is not counted as time in a state.
MAX_GAP_S = 30

# Solar chargers from keshavdv/victron-ble (The Unlicense). The names are those Venus OS uses.
PRODUCTS = {
    0x0108: "BlueSolar Charger MPPT 150/70",
    0x0300: "BlueSolar Charger MPPT 70/15",
    0xA040: "BlueSolar Charger MPPT 75/50",
    0xA041: "BlueSolar Charger MPPT 150/35 rev1",
    0xA042: "BlueSolar Charger MPPT 75/15",
    0xA043: "BlueSolar Charger MPPT 100/15",
    0xA044: "BlueSolar Charger MPPT 100/30 rev1",
    0xA045: "BlueSolar Charger MPPT 100/50 rev1",
    0xA046: "BlueSolar Charger MPPT 150/70",
    0xA047: "BlueSolar Charger MPPT 150/100",
    0xA048: "BlueSolar Charger MPPT 75/50 rev2",
    0xA049: "BlueSolar Charger MPPT 100/50 rev2",
    0xA04A: "BlueSolar Charger MPPT 100/30 rev2",
    0xA04B: "BlueSolar Charger MPPT 150/35 rev2",
    0xA04C: "BlueSolar Charger MPPT 75/10",
    0xA04D: "BlueSolar Charger MPPT 150/45",
    0xA04E: "BlueSolar Charger MPPT 150/60",
    0xA04F: "BlueSolar Charger MPPT 150/85",
    0xA050: "SmartSolar Charger MPPT 250/100",
    0xA051: "SmartSolar Charger MPPT 150/100",
    0xA052: "SmartSolar Charger MPPT 150/85",
    0xA053: "SmartSolar Charger MPPT 75/15",
    0xA054: "SmartSolar Charger MPPT 75/10",
    0xA055: "SmartSolar Charger MPPT 100/15",
    0xA056: "SmartSolar Charger MPPT 100/30",
    0xA057: "SmartSolar Charger MPPT 100/50",
    0xA058: "SmartSolar Charger MPPT 150/35",
    0xA059: "SmartSolar Charger MPPT 150/100 rev2",
    0xA05A: "SmartSolar Charger MPPT 150/85 rev2",
    0xA05B: "SmartSolar Charger MPPT 250/70",
    0xA05C: "SmartSolar Charger MPPT 250/85",
    0xA05D: "SmartSolar Charger MPPT 250/60",
    0xA05E: "SmartSolar Charger MPPT 250/60",
    0xA05F: "SmartSolar Charger MPPT 100/20",
    0xA060: "SmartSolar Charger MPPT 100/20 48V",
    0xA061: "SmartSolar Charger MPPT 150/45",
    0xA062: "SmartSolar Charger MPPT 150/60",
    0xA063: "SmartSolar Charger MPPT 150/70",
    0xA064: "SmartSolar Charger MPPT 250/85 rev2",
    0xA065: "SmartSolar Charger MPPT 250/100 rev2",
    0xA066: "BlueSolar Charger MPPT 100/20",
    0xA067: "BlueSolar Charger MPPT 100/20 48V",
    0xA068: "SmartSolar Charger MPPT 250/60 rev2",
    0xA069: "SmartSolar Charger MPPT 250/70 rev2",
    0xA06A: "SmartSolar Charger MPPT 150/45 rev2",
    0xA06B: "SmartSolar Charger MPPT 150/60 rev2",
    0xA06C: "SmartSolar Charger MPPT 150/70 rev2",
    0xA06D: "SmartSolar Charger MPPT 150/85 rev3",
    0xA06E: "SmartSolar Charger MPPT 150/100 rev3",
    0xA06F: "BlueSolar Charger MPPT 150/45 rev2",
    0xA070: "BlueSolar Charger MPPT 150/60 rev2",
    0xA071: "BlueSolar Charger MPPT 150/70 rev2",
    0xA072: "BlueSolar Charger MPPT 150/45 rev3",
    0xA073: "SmartSolar Charger MPPT 150/45 rev3",
    0xA074: "SmartSolar Charger MPPT 75/10 rev2",
    0xA075: "SmartSolar Charger MPPT 75/15 rev2",
    0xA076: "BlueSolar Charger MPPT 100/30 rev3",
    0xA077: "BlueSolar Charger MPPT 100/50 rev3",
    0xA078: "BlueSolar Charger MPPT 150/35 rev3",
    0xA079: "BlueSolar Charger MPPT 75/10 rev2",
    0xA07A: "BlueSolar Charger MPPT 75/15 rev2",
    0xA07B: "BlueSolar Charger MPPT 100/15 rev2",
    0xA07C: "BlueSolar Charger MPPT 75/10 rev3",
    0xA07D: "BlueSolar Charger MPPT 75/15 rev3",
    0xA07E: "SmartSolar Charger MPPT 100/30 12V",
    0xA101: "BlueSolar Charger MPPT 150/85",
    0xA102: "SmartSolar MPPT VE.Can 150/70",
    0xA103: "SmartSolar MPPT VE.Can 150/45",
    0xA104: "SmartSolar MPPT VE.Can 150/60",
    0xA105: "SmartSolar MPPT VE.Can 150/85",
    0xA106: "SmartSolar MPPT VE.Can 150/100",
    0xA107: "SmartSolar MPPT VE.Can 250/45",
    0xA108: "SmartSolar MPPT VE.Can 250/60",
    0xA109: "SmartSolar MPPT VE.Can 250/70",
    0xA10A: "SmartSolar MPPT VE.Can 250/85",
    0xA10B: "SmartSolar MPPT VE.Can 250/100",
    0xA10C: "SmartSolar MPPT VE.Can 150/70 rev2",
    0xA10D: "SmartSolar MPPT VE.Can 150/85 rev2",
    0xA10E: "SmartSolar MPPT VE.Can 150/100 rev2",
    0xA10F: "BlueSolar MPPT VE.Can 150/100",
    0xA110: "SmartSolar MPPT RS 450/100",
    0xA111: "SmartSolar MPPT RS 450/200",
    0xA112: "BlueSolar MPPT VE.Can 250/70",
    0xA113: "BlueSolar MPPT VE.Can 250/100",
    0xA114: "SmartSolar MPPT VE.Can 250/70 rev2",
    0xA115: "SmartSolar MPPT VE.Can 250/100 rev2",
    0xA116: "SmartSolar MPPT VE.Can 250/85 rev2",
    0xA117: "BlueSolar MPPT VE.Can 150/100 rev2",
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


def ad_name(ad):
    """Returns the device name in advertising data, or None."""
    i = 0
    while i + 1 < len(ad):
        n = ad[i]
        if n == 0 or i + 1 + n > len(ad):
            return None
        if ad[i + 1] in (0x08, 0x09):
            return ad[i + 2:i + 1 + n].decode("utf-8", "replace")
        i += 1 + n
    return None


def adv_reports(packet):
    """Yields (address, advertising data, RSSI) for each report in an HCI LE advertising report event."""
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
        if sub == LE_ADV_REPORT:  # the legacy report ends with RSSI
            rssi = packet[i + head + n] if i + head + n < len(packet) else None
        else:
            rssi = packet[i + 13]
        yield address, packet[i + head:i + head + n], None if rssi is None else rssi - 256 * (rssi > 127)
        i += head + n + (1 if sub == LE_ADV_REPORT else 0)


def solar_record(data):
    """Returns (product id, nonce) if data is a solar charger record, else None."""
    if len(data) < 9 or data[0] != PREFIX_INSTANT_READOUT or data[4] != RECORD_SOLAR_CHARGER:
        return None
    return data[2] | data[3] << 8, data[5] | data[6] << 8


def normalize_address(text):
    """Returns a Bluetooth address as AA:BB:CC:DD:EE:FF. Takes colons, dashes or no separators."""
    h = re.sub(r"[:\-\s]", "", text)
    if not re.fullmatch(r"[0-9a-fA-F]{12}", h):
        raise ValueError("not a Bluetooth address: %s" % text)
    return ":".join(h[i:i + 2] for i in range(0, 12, 2)).upper()


def parse_key(text):
    """Returns the 16 bytes of an encryption key given as 32 hex characters."""
    h = re.sub(r"\s", "", text)
    if not re.fullmatch(r"[0-9a-fA-F]{32}", h):
        raise ValueError("the key must be 32 hex characters")
    return bytes.fromhex(h)


def config_add(conf, address, key):
    """Adds or replaces a charger in the config. Returns True if it replaced one."""
    devices = conf.setdefault("devices", {})
    old = [a for a in devices if normalize_address(a) == address]
    for a in old:
        del devices[a]
    devices[address] = {"key": key.hex()}
    return bool(old)


def config_remove(conf, address):
    """Removes a charger from the config. Returns False if it was not there."""
    devices = conf.get("devices", {})
    old = [a for a in devices if normalize_address(a) == address]
    for a in old:
        del devices[a]
    return bool(old)


def describe(data):
    """Describes Victron manufacturer data for a scan: (product name, is solar charger, key byte).

    Returns None when the device sends no Instant Readout record.
    """
    if len(data) < 8 or data[0] != PREFIX_INSTANT_READOUT:
        return None
    product = data[2] | data[3] << 8
    return PRODUCTS.get(product, "product 0x%04X" % product), data[4] == RECORD_SOLAR_CHARGER, data[7]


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


def new_day():
    return {"Yield": 0.0, "MaxPower": None, "MinBatteryVoltage": None, "MaxBatteryVoltage": None,
            "MaxBatteryCurrent": None, "TimeInBulk": 0.0, "TimeInAbsorption": 0.0, "TimeInFloat": 0.0,
            "Errors": []}


def _max(a, b):
    return b if a is None or (b is not None and b > a) else a


def _min(a, b):
    return b if a is None or (b is not None and b < a) else a


class Yield:
    """The total yield and 31 days of history, counted from the records of one charger.

    The charger starts a new day when its yield today drops. A day without yield does not drop,
    so a day that still has no yield also ends at local midnight.
    """

    def __init__(self, state):
        self.total = state.get("total", 0.0)
        self.last_today = state.get("today")
        self.date = state.get("date")
        self.days = state.get("days") or [new_day()]
        self.last_t = None
        self.last_state = None

    def state(self):
        return {"total": self.total, "today": self.last_today, "date": self.date, "days": self.days}

    def update(self, values, date, t):
        """Adds one record. date is the local date, t a monotonic time in seconds.

        Returns True when a new day started.
        """
        today = values["/History/Daily/0/Yield"]
        if today is None:
            return False
        rolled = False
        if self.last_today is not None:
            if today < self.last_today:
                rolled = True
            elif today == 0 and self.last_today == 0 and self.date not in (None, date):
                rolled = True
            self.total = round(self.total + (today if rolled else today - self.last_today), 2)
        if rolled or self.date is None:
            self.date = date
        if rolled:
            self.days = [new_day()] + self.days[:DAYS - 1]
        self.last_today = today

        d = self.days[0]
        d["Yield"] = today
        d["MaxPower"] = _max(d["MaxPower"], values["/Yield/Power"])
        v = values["/Dc/0/Voltage"]
        d["MinBatteryVoltage"] = _min(d["MinBatteryVoltage"], v)
        d["MaxBatteryVoltage"] = _max(d["MaxBatteryVoltage"], v)
        d["MaxBatteryCurrent"] = _max(d["MaxBatteryCurrent"], values["/Dc/0/Current"])
        name = STATE_TIMES.get(self.last_state)
        if name and t - self.last_t <= MAX_GAP_S:
            d[name] += (t - self.last_t) / 60
        self.last_t, self.last_state = t, values["/State"]
        error = values["/ErrorCode"]
        if error and (not d["Errors"] or d["Errors"][0] != error):
            d["Errors"] = [error] + d["Errors"][:ERRORS - 1]
        return rolled

    def paths(self, days=None):
        """Returns the D-Bus values of the given days (all by default) and of the overall history."""
        out = {}
        for i in range(DAYS) if days is None else days:
            d = self.days[i] if i < len(self.days) else None
            p = "/History/Daily/%d/" % i
            for k in ("Yield", "MaxPower", "MinBatteryVoltage", "MaxBatteryVoltage", "MaxBatteryCurrent"):
                out[p + k] = None if d is None else d[k]
            for k in STATE_TIMES.values():
                out[p + k] = None if d is None else int(d[k])
            for n in range(ERRORS):
                out[p + "LastError%d" % (n + 1)] = None if d is None else (d["Errors"] + [0] * ERRORS)[n]
        errors = [e for d in self.days for e in d["Errors"]][:ERRORS]
        out["/History/Overall/DaysAvailable"] = len(self.days)
        out["/History/Overall/MinBatteryVoltage"] = min(
            (d["MinBatteryVoltage"] for d in self.days if d["MinBatteryVoltage"] is not None), default=None)
        out["/History/Overall/MaxBatteryVoltage"] = max(
            (d["MaxBatteryVoltage"] for d in self.days if d["MaxBatteryVoltage"] is not None), default=None)
        for n in range(ERRORS):
            out["/History/Overall/LastError%d" % (n + 1)] = (errors + [0] * ERRORS)[n]
        out["/Yield/User"] = out["/Yield/System"] = self.total
        return out
