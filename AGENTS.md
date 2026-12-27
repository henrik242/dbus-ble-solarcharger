# AGENTS.md

A Venus OS service in Python. It is not an Android app: of `../AGENTS.md`, only the rules (commits,
no push, no AI attribution) apply here.

## Build & Test

```
python3 -m venv .venv
.venv/bin/pip install -r tests/requirements.txt
.venv/bin/pyflakes *.py tests/*.py
.venv/bin/python -m unittest discover -s tests
```

`tests/requirements.txt` pins the versions in Venus OS (Python 3.12, cryptography 42.0.5). Update
them when the GX device gets a new Venus OS. CI (`.github/workflows/test.yml`) runs the same checks.

## Layout

- `victron_ble.py`: pure code with no D-Bus: HCI advertising reports, Instant Readout decryption,
  the solar charger and battery monitor records, the product table, config helpers, and the total
  yield and daily history of a solar charger (`Yield`). All tests are for this file.
- `dbus_ble_solarcharger.py`: the service (raw HCI socket, BlueZ fallback scan, a D-Bus service per
  device, `state.json`) and the CLI (`scan`, `list`, `watch`, `add`, `remove`). Without arguments it runs
  the service.
- `service/run`, `service/log/run`: daemontools scripts. `/service/dbus-ble-solarcharger` links to
  `service/`.
- `config.json` (keys, root only, not in git) and `state.json` (yield and history, not in git) live
  next to the script on the GX device.

## Code Guidelines

- Keep new logic in `victron_ble.py` when it does not need D-Bus, and test it there.
- Venus OS Python has no Bluetooth sockets and no `unittest`. The HCI socket goes through `ctypes`.
- Never scan when another service scans: a BlueZ discovery scan halves the data dbus-ble-sensors
  gets. Read the reports from the raw socket.
- Keep D-Bus paths and units the same as `vedirect-interface` (for example times in minutes), so
  the GUI and VRM show the values. Compare with a VE.Direct charger:
  `dbus -y com.victronenergy.solarcharger.ttyUSB1 / GetValue`.
- Write few times to the SD card. `/data` and `/var/log` (a link to `/data/log`) are on the card.
  Do not log for each record.
- Never print, log or commit a key.

## Testing on the GX device

The owner gives the address of the test GX device (a Raspberry Pi with Venus OS). Log in as `root`.

- Deploy: `scp victron_ble.py dbus_ble_solarcharger.py root@<gx>:/data/dbus-ble-solarcharger/`,
  then `svc -t /service/dbus-ble-solarcharger`.
- Logs: `tail -n 20 /var/log/dbus-ble-solarcharger/current | tai64nlocal`.
- Values: `dbus -y com.victronenergy.solarcharger.ble_<address> / GetValue` (or `battery.ble_...`),
  or `./dbus_ble_solarcharger.py list`.
- A device that is also on VE.Direct: check it with `watch`, not by adding it. Published twice, it
  counts PV power twice, and a second battery service can take over as the battery monitor.
  `watch` reads the key from stdin when there is no terminal: `printf '%s\n' <key> | ssh ...`.
- Scan traffic: `btmon -T > /tmp/btmon.txt & ...; kill %1`. A `LE Set Scan Enable` that fails with
  `Command Disallowed` every 10 s is dbus-ble-sensors; that is normal. There is no `timeout`
  command: use `cmd & P=$!; sleep N; kill $P`.
- Back up `config.json`, `state.json` and `/data/conf/settings.xml` before a test that changes them.

## Writing Style

Commit messages: terse, subject line only when possible, ASD-STE100 Simplified Technical English.
No emojis, no long dashes. The README uses the same plain style.
