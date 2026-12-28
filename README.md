# dbus-ble-solarcharger

Shows Victron solar chargers and battery monitors on a Venus OS GX device over Bluetooth, without a
VE.Direct cable. The service reads the encrypted Instant Readout data that the devices broadcast, and
publishes each device on D-Bus as a solar charger or a battery. The device then shows in the device
list, in the overview and on VRM, as if it had a cable.

Venus OS reads Instant Readout from some Victron products (Lynx Smart BMS, SolarSense), but not from
solar chargers, SmartShunts or BMVs.

## Features

- Solar chargers (SmartSolar, and BlueSolar with a VE.Direct Smart dongle): charge state, error,
  battery voltage and current, PV power, yield today and load current
- Total yield, so VRM counts the solar energy
- 31 days of solar charger history in the GUI: yield, max power, battery voltage and current, time
  in bulk, absorption and float, and errors
- Battery monitors (SmartShunt, BMV-71x Smart, BMV-800): voltage, current, power, state of charge,
  consumed Ah, time to go, starter or mid voltage or temperature, and alarms
- Device instance and custom name in the Venus OS settings, as for other devices
- Commands to find devices nearby, watch their values and add them, with a check of the key
- Works alongside Bluetooth sensors: it uses the scan that Venus OS already runs
- More than one device can be added

## Tested with

On a Raspberry Pi with Venus OS v3.87:

- SmartSolar MPPT 100/15: published
- SmartSolar MPPT 100/30 and SmartShunt 500A/50mV: values checked with `watch` against the same
  devices on VE.Direct, but not published

## Install

1. In VictronConnect, open the device, then Settings > ⋮ > Product info. Enable Instant readout via
   Bluetooth, and show the encryption data. Keep the key at hand.
2. Copy this folder to `/data/dbus-ble-solarcharger` on the GX device.
3. Start the service:

   ```
   ln -sfn /data/dbus-ble-solarcharger/service /service/dbus-ble-solarcharger
   ```

   `/service` is cleared at each boot, so put the same line in `/data/rc.local`.
4. Find the device, and add it:

   ```
   cd /data/dbus-ble-solarcharger
   ./dbus_ble_solarcharger.py scan
   ./dbus_ble_solarcharger.py add <address>
   ```

   `add` asks for the key, checks it against a broadcast from the device, and restarts the service.

A device that has a VE.Direct cable to the GX also shows in the scan. Do not add it, or it shows
twice. Use `watch` to see its values over Bluetooth without publishing them.

To update, copy the new files over the old ones and restart the service with
`svc -t /service/dbus-ble-solarcharger`. The logs are in `/var/log/dbus-ble-solarcharger/current`.

## Commands

| Command | What it does |
| --- | --- |
| `scan [--seconds N]` | Shows the Victron devices that the GX hears: signal, product, and if they can be added, are configured, have a wrong key or have Instant Readout off. |
| `list` | Shows the configured devices and their live values. |
| `watch <address> [key] [--seconds N]` | Shows the decoded values of a device as they come in. Nothing is published or saved. Without a key, it uses the key in the config, or asks for it. |
| `add <address> [key]` | Adds a device, or gives it a new key. Without a key on the command line, it asks for it, so the key does not go into the shell history. |
| `remove <address> [--purge]` | Removes a device. Its device instance, name and history are kept for when it is added again. `--purge` deletes them. |

The devices and keys are in `config.json`, which only root can read. You can also edit it by hand
(see `config.example.json`) and restart the service.

## Limits

- Read-only. DVCC and Shared Voltage Sense cannot control a charger that is connected this way, and
  a battery monitor's voltage is not used for Shared Voltage Sense.
- The broadcast of a battery monitor has no capacity and no history.
- No PV voltage: the broadcast does not have it.
- The total yield and the history start at zero, and are counted by this service. Data from times
  when the service does not run is lost.
- After 60 seconds without data the device shows as disconnected. A device sends about one record
  every 2 seconds.

## How it works

- The service opens a raw Bluetooth socket that only receives, and reads the scan of
  dbus-ble-sensors. A second scan would halve the data that dbus-ble-sensors gets from other
  sensors. If nothing is received for 30 seconds, the service scans by itself for 5 minutes and then
  looks again.
- The charger starts a new day some hours after dark, and its yield today then drops. That starts a
  new day here too. A day without yield does not drop, so it ends 24 hours after it started. The
  total and the history are kept in `state.json`.
- The settings are in `/Settings/Devices/victron_<address>`, where Venus OS keeps them for its own
  Victron Bluetooth devices. If Venus OS starts to publish a device itself, this service stops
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
