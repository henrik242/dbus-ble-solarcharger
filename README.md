# dbus-ble-solarcharger

Shows Victron solar chargers on a Venus OS GX device over Bluetooth, without a VE.Direct cable. The
service reads the encrypted Instant Readout data that the chargers broadcast, and publishes each
charger on D-Bus as a solar charger. The charger then shows in the device list, in the overview and
on VRM, as if it had a cable.

Venus OS reads Instant Readout from some Victron products (Lynx Smart BMS, SolarSense), but not from
solar chargers.

## Features

- Charge state, error, battery voltage and current, PV power, yield today and load current
- Total yield, so VRM counts the solar energy
- 31 days of history in the GUI: yield, max power, battery voltage and current, time in bulk,
  absorption and float, and errors
- Device instance and custom name in the Venus OS settings, as for other devices
- Commands to find chargers nearby and add them, with a check of the key
- Works alongside Bluetooth sensors: it uses the scan that Venus OS already runs
- SmartSolar chargers, and BlueSolar chargers with a VE.Direct Smart dongle. More than one charger
  can be added.

## Tested with

- SmartSolar MPPT 100/15 on a Raspberry Pi with Venus OS v3.87

## Install

1. In VictronConnect, open the charger, then Settings > ⋮ > Product info. Enable Instant readout via
   Bluetooth, and show the encryption data. Keep the key at hand.
2. Copy this folder to `/data/dbus-ble-solarcharger` on the GX device.
3. Start the service:

   ```
   ln -sfn /data/dbus-ble-solarcharger/service /service/dbus-ble-solarcharger
   ```

   `/service` is cleared at each boot, so put the same line in `/data/rc.local`.
4. Find the charger, and add it:

   ```
   cd /data/dbus-ble-solarcharger
   ./dbus_ble_solarcharger.py scan
   ./dbus_ble_solarcharger.py add <address>
   ```

   `add` asks for the key, checks it against a broadcast from the charger, and restarts the service.

A charger that has a VE.Direct cable to the GX also shows in the scan. Do not add it, or it shows
twice.

To update, copy the new files over the old ones and restart the service with
`svc -t /service/dbus-ble-solarcharger`. The logs are in `/var/log/dbus-ble-solarcharger/current`.

## Commands

| Command | What it does |
| --- | --- |
| `scan [--seconds N]` | Shows the Victron devices that the GX hears: signal, product, and if they can be added, are configured, have a wrong key or have Instant Readout off. |
| `list` | Shows the configured chargers and their live values. |
| `add <address> [key]` | Adds a charger, or gives it a new key. Without a key on the command line, it asks for it, so the key does not go into the shell history. |
| `remove <address> [--purge]` | Removes a charger. Its device instance, name and history are kept for when it is added again. `--purge` deletes them. |

The chargers and keys are in `config.json`, which only root can read. You can also edit it by hand
(see `config.example.json`) and restart the service.

## Limits

- Read-only. DVCC and Shared Voltage Sense cannot control a charger that is connected this way.
- No PV voltage: the broadcast does not have it.
- The total yield and the history start at zero, and are counted by this service. Data from times
  when the service does not run is lost.
- After 60 seconds without data the charger shows as disconnected. A charger sends about one record
  every 2 seconds.

## How it works

- The service opens a raw Bluetooth socket that only receives, and reads the scan of
  dbus-ble-sensors. A second scan would halve the data that dbus-ble-sensors gets from other
  sensors. If nothing is received for 30 seconds, the service scans by itself for 5 minutes and then
  looks again.
- A day starts when the yield today of the charger drops. A day without yield ends at midnight. The
  total and the history are kept in `state.json`.
- The settings are in `/Settings/Devices/victron_<address>`, where Venus OS keeps them for its own
  Victron Bluetooth devices. If Venus OS starts to publish a charger itself, this service stops
  publishing it.

## Tests

The Python on Venus OS has no `unittest`, so run the tests on a computer:

```
python3 -m venv .venv
.venv/bin/pip install -r tests/requirements.txt
.venv/bin/pyflakes *.py tests/*.py
.venv/bin/python -m unittest discover -s tests
```

`tests/requirements.txt` pins the versions in Venus OS. GitHub Actions runs the same checks on each
push.

The test records and the product table come from
[keshavdv/victron-ble](https://github.com/keshavdv/victron-ble).

## Privacy

The service does not use the network. The keys stay in `config.json` on the GX device, which only
root can read. They are not put on D-Bus or MQTT.

## License

GPL-2.0-or-later. See `LICENSE`.
