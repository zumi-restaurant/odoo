# Thermometer IoT

Odoo 20 IoT driver for a DS18B20 probe on the local network. The probe stays on its own Raspberry Pi. The IoT Box polls that Pi and publishes degrees Celsius. A separate journal stores one row per minute when API credentials are set.

It does not replace the KERN scale driver.

## Reading

The probe is wired to GPIO4 on `thermometer` (`192.168.178.38`). Linux 1-Wire exposes it at:

```text
/sys/bus/w1/devices/28-0b2574ff5d82/w1_slave
```

`t=23000` with `YES` is 23.000 °C. A line whose CRC is `NO` is not published and is not stored.

`thermometer_server.py` listens on port 8071. The IoT Box sends:

```text
T 28-0b2574ff5d82
```

and waits for one CRLF line:

```text
28-0b2574ff5d82 23.000
```

`ERR` means there is no valid sample. `result` in the IoT event is degrees Celsius. Whole degrees are integers. The standard action is `read_once`. With `detailed_response` it also returns `sensor_serial` and `temperature_status`.

| `temperature_status` | Meaning | `status` | `result` |
| --- | --- | --- | --- |
| `ok` | CRC YES and a temperature from -55 to 125 | `success` | °C |
| `invalid` | `ERR`, a bad line, or the wrong serial | `error` | `0` |
| `no_connection` | TCP connect, read, or timeout failed | `error` | `0` |

A background poll keeps the value on the IoT Box and does not post it to Odoo. Odoo 20 rejects that post when it has no browser session. `read_once` still returns the value to the session that asked for it. The same value is not stored again until it changes.

## Journal

The IoT event is the current value. It is not a history. Odoo.sh cannot poll the office network, so the thermometer Pi writes the history itself.

`POST /json/2/thermometer.reading/log_reading` with the API key of an internal user. The body is `sensor_serial` and `temperature`. Rows appear under IoT → Temperature. The default interval is 60 seconds.

## Connection

Each probe has one driver thread and one socket on the IoT Box. The thread sends `T`, keeps bytes until CRLF, and sends the next command only after the current response.

The interface puts a probe in the box report only when its TCP port accepts a connection, or while that probe's driver is already connected. It does not open a second socket during a live session. When the host stops answering, it leaves the report. Odoo keeps the device record and marks it disconnected. The next check is local, about 15 seconds later. When the probe answers again, one report marks it connected, or creates the record if it was deleted.

## Configuration

Edit `THERMOMETERS` in `iot_handlers/interfaces/thermometer_interface.py`. The IP address is not written anywhere else.

```python
THERMOMETERS = (
    {
        "identifier": "thermometer-28-0b2574ff5d82",
        "name": "DS18B20",
        "host": "192.168.178.38",
        "port": 8071,
        "protocol": "ds18b20",
        "sensor_serial": "28-0b2574ff5d82",
    },
)
```

`identifier` is what Odoo stores. Keep it stable, or Odoo will treat the probe as a new device. A second probe is a second entry with its own identifier, host, port, and serial. The host process can serve every `28-*` directory it finds. When more than one probe is connected, a request without a serial is `ERR`.

Timeouts, unless a probe dict overrides them: connect 5 seconds, read 3 seconds, poll every 5 seconds, reconnect backoff from 1 second up to 10 seconds.

## Deploy

1. Copy `pi/thermometer_server.py` to `/opt/thermometer/thermometer_server.py` on the thermometer Pi.
2. Copy `pi/thermometer.service` to `/etc/systemd/system/thermometer.service`. The service user is `icestudio`.
3. `sudo systemctl daemon-reload && sudo systemctl enable --now thermometer`
4. Install **Thermometer IoT** on the Odoo.sh database. The IoT app must already be installed.
5. Enable custom handlers on the IoT Box.
6. Restart the IoT Box, or use its load-handlers action, so it downloads `/iot/get_handlers` and restarts.
7. The probe appears as **DS18B20**, type thermometer, connection network.

To store the journal, create an API key for an internal user and put this in `/etc/thermometer.env` on the Pi. That file is not part of this module.

```text
ODOO_URL=https://example.odoo.com
ODOO_DB=example
ODOO_API_KEY=
THERMOMETER_LOG_INTERVAL=60
```

Then `sudo systemctl restart thermometer`. Without those two Odoo variables the TCP service still answers the IoT Box.

Port 8071 is for the local network. Do not publish it on the router.

After a later change to the handler files, upgrade the module and restart the IoT Box again. The server does not run the socket code. The box copies `iot_handlers/` into its own `iot_drivers` addon.

## Tests

Parser and fake-socket tests live in `tests/test_thermometer.py`. From the `odoo` directory, without a probe:

```bash
python3 -m unittest thermometer_iot.tests.test_thermometer
```

A reading from the physical probe, device registration, and an event inside Odoo still have to be checked on the IoT Box.
