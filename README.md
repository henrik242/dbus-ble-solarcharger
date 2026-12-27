# dbus-ble-solarcharger

Shows Victron solar chargers (SmartSolar, or BlueSolar with a VE.Direct Smart dongle) on a Venus OS
GX device without a VE.Direct cable. It reads the encrypted Bluetooth Instant Readout data that the
chargers send, and publishes each charger as a solar charger on D-Bus. It then shows in the device list, in the system overview and on VRM.

Venus OS reads Instant Readout for only a few Victron products (Lynx Smart BMS, SolarSense), not
solar chargers. That is why this service exists.

## Limits

- Read-only. DVCC and Shared Voltage Sense cannot control a charger connected this way.
- Values: charge state, error, battery voltage and current, PV power, yield today and load current.
  No PV voltage.
- The total yield (`/Yield/User`, which VRM uses for solar energy) and 31 days of history (yield,
  max power, battery voltage and current, time in bulk, absorption and float, errors) are counted
  by this service from the records. They start when the service starts, and data from times when
  the service does not run is lost. They are kept in `state.json`.
- A day starts when the yield today of the charger drops. A day without yield ends at midnight.
- The charger sends about one record every 2 seconds. After 60 seconds without data the charger
  shows as disconnected.
- The service reads the Bluetooth scan that dbus-ble-sensors runs, and does not scan itself. A second
  scan halves the data that dbus-ble-sensors gets from other Bluetooth sensors. If there is no data
  for 30 seconds, the service scans for 5 minutes and then looks again.
- The settings are in `/Settings/Devices/victron_<address>`, where Venus OS keeps them for other
  Victron Bluetooth devices. If Venus OS publishes a charger itself, this service stops publishing it.

## Install

1. In VictronConnect, open the charger, then Settings > ⋮ > Product info. Enable Instant readout via
   Bluetooth, and show the encryption data. Note the MAC address and the key.
2. Copy this folder to `/data/dbus-ble-solarcharger` on the GX device.
3. Copy `config.example.json` to `config.json`, add each charger's address and key, and make it
   readable by root only: `chmod 600 config.json`.
4. Start the service, and start it at boot from `/data/rc.local`:

   ```
   ln -sfn /data/dbus-ble-solarcharger/service /service/dbus-ble-solarcharger
   ```

Logs are in `/var/log/dbus-ble-solarcharger/current`.

## Tests

The Python on Venus OS has no `unittest`, so run the tests on a computer:

```
python3 -m venv .venv
.venv/bin/pip install cryptography
.venv/bin/python -m unittest discover -s tests
```

The test records come from [keshavdv/victron-ble](https://github.com/keshavdv/victron-ble), as does
the product table.

## License

GPL-2.0-or-later. See `LICENSE`.
