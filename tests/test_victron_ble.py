# SPDX-License-Identifier: GPL-2.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from victron_ble import (DAYS, PRODUCTS, Yield, ad_name, adv_reports, config_add,  # noqa: E402
                         config_remove, decrypt, describe, normalize_address, parse_battery, parse_key,
                         parse_solar, record, summary, victron_data)

# Test vectors from keshavdv/victron-ble (The Unlicense).
KEY = bytes.fromhex("adeccb947395801a4dd45a2eaa44bf17")
RECORD = bytes.fromhex("100242a0016207adceb37b605d7e0ee21b24df5c")
BATTERY_KEY = bytes.fromhex("aff4d0995b7d1e176c0c33ecb9e70dcd")
BATTERY_RECORD = bytes.fromhex("100289a302b040af925d09a4d89aa0128bdef48c6298a9")
ADDRESS = bytes.fromhex("D3E7EE785F82")
AD = bytes([2, 1, 6, 3 + len(RECORD), 0xFF, 0xE1, 0x02]) + RECORD


def legacy_report(address, ad):
    return bytes([0, 1]) + bytes(reversed(address)) + bytes([len(ad)]) + ad + bytes([0xC4])


def event(sub, count, body):
    return bytes([0x04, 0x3E, 2 + len(body), sub, count]) + body


def values(state=3, error=0, voltage=13.5, current=1.0, today=0.0, power=10):
    return {"/State": state, "/ErrorCode": error, "/Dc/0/Voltage": voltage, "/Dc/0/Current": current,
            "/History/Daily/0/Yield": today, "/Yield/Power": power, "/Load/I": 0.0}


class TestRecords(unittest.TestCase):
    def test_end_to_end(self):
        product, kind, nonce = record(RECORD)
        self.assertEqual(PRODUCTS[product], "BlueSolar Charger MPPT 75/15")
        self.assertEqual(kind, "solarcharger")
        self.assertEqual(nonce, 0x0762)
        self.assertEqual(RECORD[7], KEY[0])
        self.assertEqual(parse_solar(decrypt(KEY, RECORD)), {
            "/State": 4, "/ErrorCode": 0, "/Dc/0/Voltage": 13.88, "/Dc/0/Current": 1.4,
            "/History/Daily/0/Yield": 0.03, "/Yield/Power": 19, "/Load/I": 0.0})

    def test_bulk(self):
        self.assertEqual(parse_solar(bytes.fromhex("0300f80402000200030000fe8c9a5572"))["/State"], 3)

    def test_no_load_output(self):
        v = parse_solar(bytes.fromhex("0300fb09650032000901ffff31bc45ad"))
        self.assertEqual((v["/Dc/0/Current"], v["/Dc/0/Voltage"], v["/State"], v["/Yield/Power"]),
                         (10.1, 25.55, 3, 265))
        self.assertEqual(v["/History/Daily/0/Yield"], 0.5)  # 500 Wh
        self.assertIsNone(v["/Load/I"])

    def test_not_read(self):
        self.assertIsNone(record(RECORD[:8]))
        self.assertIsNone(record(bytes([0x10, 0, 0x42, 0xA0, 0x03]) + RECORD[5:]))
        self.assertIsNone(record(bytes([0x11]) + RECORD[1:]))

    def test_summary(self):
        self.assertEqual(summary("solarcharger", parse_solar(decrypt(KEY, RECORD))),
                         "absorption, 13.88 V, 1.4 A, 19 W, 0.03 kWh today, error 0, load 0.0 A")
        self.assertEqual(summary("battery", parse_battery(decrypt(BATTERY_KEY, BATTERY_RECORD))),
                         "12.53 V, 0.000 A, 0.0 W, SOC 50.0 %, -50.0 Ah, time to go -, alarms none")


class TestBattery(unittest.TestCase):
    def test_end_to_end(self):
        product, kind, _ = record(BATTERY_RECORD)
        self.assertEqual((PRODUCTS[product], kind), ("SmartShunt 500A/50mV", "battery"))
        self.assertEqual(BATTERY_RECORD[7], BATTERY_KEY[0])
        v = parse_battery(decrypt(BATTERY_KEY, BATTERY_RECORD))
        self.assertEqual(v, parse_battery(bytes.fromhex("ffffe50400000000030000f40140df03")))
        self.assertEqual((v["/Dc/0/Voltage"], v["/Dc/0/Current"], v["/Dc/0/Power"]), (12.53, 0.0, 0.0))
        self.assertEqual((v["/Soc"], v["/ConsumedAmphours"], v["/TimeToGo"]), (50.0, -50.0, None))
        self.assertEqual((v["/Dc/1/Voltage"], v["/Dc/0/MidVoltage"], v["/Dc/0/Temperature"]), (None, None, None))
        self.assertEqual({k: x for k, x in v.items() if k.startswith("/Alarms/") and x}, {})

    def test_aux(self):
        self.assertEqual(parse_battery(bytes.fromhex("ffffe6040000feff000000000080feac"))["/Dc/1/Voltage"], -0.02)
        self.assertEqual(parse_battery(bytes.fromhex("ffffe6040000feff010000000080fe0c"))["/Dc/0/MidVoltage"],
                         655.34)
        self.assertEqual(parse_battery(bytes.fromhex("ffffe6040000ffff020000000080fede"))["/Dc/0/Temperature"],
                         382.2)

    def test_fields(self):
        # time to go 90 min, 12.80 V, low SOC alarm, current -2.5 A, 12.3 Ah consumed, 85.5 % SOC
        bits = 90 | 1280 << 16 | 4 << 32 | 0 << 48 | 3 << 64 | (-2500 & 0x3FFFFF) << 66 | 123 << 88 | 855 << 108
        v = parse_battery(bits.to_bytes(15, "little"))
        self.assertEqual((v["/TimeToGo"], v["/Dc/0/Voltage"], v["/Dc/0/Current"]), (5400, 12.8, -2.5))
        self.assertEqual((v["/ConsumedAmphours"], v["/Soc"], v["/Dc/0/Power"]), (-12.3, 85.5, -32.0))
        self.assertEqual((v["/Alarms/LowSoc"], v["/Alarms/LowVoltage"]), (2, 0))
        none = parse_battery((0xFFFF | 0x7FFF << 16 | 3 << 64 | 0x1FFFFF << 66 | 0xFFFFF << 88
                              | 0x3FF << 108).to_bytes(15, "little"))
        self.assertEqual({k: x for k, x in none.items() if x}, {})
        self.assertEqual(parse_battery(bytes(15))["/ConsumedAmphours"], 0.0)


class TestReports(unittest.TestCase):
    def test_victron_data(self):
        self.assertEqual(victron_data(AD), RECORD)
        self.assertIsNone(victron_data(bytes([2, 1, 6, 5, 0xFF, 0x4C, 0x00, 1, 2])))
        self.assertIsNone(victron_data(bytes([2, 1, 6, 9, 0xFF, 0xE1])))
        self.assertIsNone(victron_data(b""))

    def test_legacy(self):
        body = legacy_report(ADDRESS, AD) + legacy_report(bytes(6), b"")
        self.assertEqual(list(adv_reports(event(0x02, 2, body))),
                         [("D3:E7:EE:78:5F:82", AD, -60), ("00:00:00:00:00:00", b"", -60)])

    def test_extended(self):
        body = (bytes([0x10, 0, 1]) + bytes(reversed(ADDRESS)) + bytes([1, 0, 0xFF, 0x7F, 0xB5])
                + bytes(9) + bytes([len(AD)]) + AD)
        self.assertEqual(list(adv_reports(event(0x0D, 1, body))), [("D3:E7:EE:78:5F:82", AD, -75)])

    def test_name(self):
        self.assertEqual(ad_name(bytes([2, 1, 6, 6, 0x09]) + b"Solar"), "Solar")
        self.assertIsNone(ad_name(AD))

    def test_truncated_and_other(self):
        packet = event(0x02, 1, legacy_report(ADDRESS, AD))
        self.assertEqual(list(adv_reports(packet[:20])), [])
        self.assertEqual(list(adv_reports(bytes([0x04, 0x3E, 3, 0x01, 0]))), [])
        self.assertEqual(list(adv_reports(bytes([0x04, 0x0E, 4, 1, 0]))), [])


class TestConfig(unittest.TestCase):
    def test_address(self):
        for text in ("d3:e7:ee:78:5f:82", "D3-E7-EE-78-5F-82", "d3e7ee785f82", " D3:E7:EE:78:5F:82 "):
            self.assertEqual(normalize_address(text), "D3:E7:EE:78:5F:82")
        for text in ("D3:E7:EE:78:5F", "D3:E7:EE:78:5F:8G", ""):
            self.assertRaises(ValueError, normalize_address, text)

    def test_key(self):
        self.assertEqual(parse_key("ADECCB947395801A4DD45A2EAA44BF17"), KEY)
        self.assertEqual(parse_key("adec cb94 7395 801a 4dd4 5a2e aa44 bf17"), KEY)
        self.assertRaises(ValueError, parse_key, "adeccb94")
        self.assertRaises(ValueError, parse_key, "x" * 32)

    def test_add_remove(self):
        conf = {}
        self.assertFalse(config_add(conf, "D3:E7:EE:78:5F:82", KEY))
        self.assertEqual(conf, {"devices": {"D3:E7:EE:78:5F:82": {"key": KEY.hex()}}})
        conf = {"devices": {"d3:e7:ee:78:5f:82": {"key": "00" * 16}}}
        self.assertTrue(config_add(conf, "D3:E7:EE:78:5F:82", KEY))
        self.assertEqual(conf, {"devices": {"D3:E7:EE:78:5F:82": {"key": KEY.hex()}}})
        self.assertTrue(config_remove(conf, "D3:E7:EE:78:5F:82"))
        self.assertFalse(config_remove(conf, "D3:E7:EE:78:5F:82"))
        self.assertEqual(conf, {"devices": {}})

    def test_describe(self):
        self.assertEqual(describe(RECORD), ("BlueSolar Charger MPPT 75/15", "solarcharger", 0xAD))
        self.assertEqual(describe(bytes([0x10, 0, 0x89, 0xA3, 0x02, 0, 0, 0x11])),
                         ("SmartShunt 500A/50mV", "battery", 0x11))
        self.assertEqual(describe(bytes([0x10, 0, 0x34, 0x12, 0x03, 0, 0, 0x11])),
                         ("product 0x1234", None, 0x11))
        self.assertIsNone(describe(bytes([0x02, 0xE1, 0xFD, 0x42, 0, 0, 0, 0])))


class TestYield(unittest.TestCase):
    def test_total(self):
        y = Yield({})
        y.update(values(today=0.5), 0, 0)
        self.assertEqual(y.total, 0.0)
        y.update(values(today=0.75), 2, 2)
        self.assertEqual(y.total, 0.25)
        self.assertTrue(y.update(values(today=0.05), 4, 4))
        self.assertEqual(y.total, 0.3)
        self.assertEqual([d["Yield"] for d in y.days], [0.05, 0.75])

    def test_no_yield(self):
        h = 3600
        y = Yield({})
        y.update(values(today=0.4), 0, 0)
        # The charger keeps the yield of the day until its new day starts.
        self.assertFalse(y.update(values(today=0.4), 2, 30 * h))
        # A day without yield ends 24 h after it started.
        y = Yield({})
        y.update(values(today=0.0), 0, 0)
        self.assertFalse(y.update(values(today=0.0), 2, 23 * h))
        self.assertTrue(y.update(values(today=0.0), 4, 24 * h))
        self.assertFalse(y.update(values(today=0.0), 6, 30 * h))
        self.assertEqual(len(y.days), 2)

    def test_evening_reset(self):
        # As on 27 December: the charger starts a new day in the evening. That day goes on through
        # midnight and the next morning.
        h = 3600
        y = Yield({})
        y.update(values(today=0.0), 0, 8 * h)
        y.update(values(today=0.01), 2, 13 * h)
        self.assertTrue(y.update(values(today=0.0), 4, 20 * h))
        for t in (24 * h + 60, 30 * h, 34 * h, 43 * h):
            self.assertFalse(y.update(values(today=0.0), t, t))
        self.assertEqual([d["Yield"] for d in y.days], [0.0, 0.01])
        # With no yield on that day, the next day starts 24 h after the reset.
        self.assertTrue(y.update(values(today=0.0), 44 * h, 44 * h))
        self.assertEqual(len(y.days), 3)
        self.assertEqual(Yield(y.state()).started, 44 * h)

    def test_day_stats(self):
        y = Yield({})
        # The time from one record to the next counts for the state of the first record.
        y.update(values(state=3, voltage=12.8, current=2.0, power=30), 0, 0)
        y.update(values(state=3, voltage=13.2, current=4.5, power=60, error=17), 30, 30)
        y.update(values(state=4, voltage=14.4, current=1.0, power=None), 60, 60)
        y.update(values(state=5, voltage=13.5, current=None, power=5, error=17), 90, 90)
        y.update(values(state=5, voltage=13.5), 120, 120)
        y.update(values(state=5, voltage=13.5, error=2), 600, 600)  # a gap: not counted
        d = y.days[0]
        self.assertEqual((d["MinBatteryVoltage"], d["MaxBatteryVoltage"]), (12.8, 14.4))
        self.assertEqual((d["MaxBatteryCurrent"], d["MaxPower"]), (4.5, 60))
        self.assertEqual((d["TimeInBulk"], d["TimeInAbsorption"], d["TimeInFloat"]), (1.0, 0.5, 0.5))
        self.assertEqual(d["Errors"], [2, 17])

    def test_days_kept(self):
        y = Yield({})
        for i in range(40):
            y.update(values(today=0.5), 4 * i, 4 * i)
            y.update(values(today=0.1), 4 * i + 2, 4 * i + 2)
        self.assertEqual(len(y.days), DAYS)

    def test_paths(self):
        y = Yield({})
        y.update(values(today=0.2, voltage=12.0, error=3), 0, 0)
        y.update(values(today=0.1, voltage=14.0), 2, 2)
        p = y.paths()
        self.assertEqual(p["/History/Daily/0/Yield"], 0.1)
        self.assertEqual(p["/History/Daily/1/Yield"], 0.2)
        self.assertEqual(p["/History/Daily/1/LastError1"], 3)
        self.assertEqual(p["/History/Daily/0/LastError1"], 0)
        self.assertIsNone(p["/History/Daily/2/Yield"])
        self.assertEqual(p["/History/Daily/0/TimeInBulk"], 0)
        self.assertEqual(p["/History/Overall/DaysAvailable"], 2)
        self.assertEqual((p["/History/Overall/MinBatteryVoltage"], p["/History/Overall/MaxBatteryVoltage"]),
                         (12.0, 14.0))
        self.assertEqual(p["/History/Overall/LastError1"], 3)
        self.assertEqual(p["/Yield/User"], 0.1)
        self.assertEqual(len([k for k in p if k.startswith("/History/Daily/")]), DAYS * 12)
        self.assertEqual(set(y.paths([0])) - set(p), set())

    def test_state(self):
        y = Yield({})
        y.update(values(today=0.2), 0, 0)
        y.update(values(today=0.3), 2, 2)
        z = Yield(y.state())
        z.update(values(today=0.4), 100, 100)
        self.assertEqual(z.total, 0.2)
        self.assertEqual(Yield({"total": 1.5, "today": 0.4}).days[0]["Yield"], 0.0)
        # A state without a date does not start a new day.
        self.assertFalse(Yield({"total": 0.0, "today": 0.0}).update(values(today=0.0), 0, 0))


if __name__ == "__main__":
    unittest.main()
