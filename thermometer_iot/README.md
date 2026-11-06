# Thermometer IoT

Odoo 20 IoT driver for a DS18B20 probe on the local network. The probe stays on its own Raspberry Pi. The IoT Box polls that Pi, keeps the current value, and stores one row every five minutes under IoT → Temperature.

It does not replace the KERN scale driver.

## Reading

The probe is wired to GPIO4 on `thermometer` (`192.168.178.38`). Linux 1-Wire exposes it at:

```text
/sys/bus/w1/devices/28-0b2574ff5d82/w1_slave
```

`t=23000` with `YES` is 23.000 °C. A line whose CRC is `NO` is not published and is not stored.

`thermometer_server.py` listens on port 8071. `L` returns every serial the Pi sees, without a temperature conversion:

```text
L
```

```text
28-0b2574ff5d82 28-0b257506f9cb
```

`NONE` means the bus is empty. The IoT Box then reads one probe with:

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

A background poll keeps the current value on the IoT Box. It does not push that value through the browser channel. `read_once` still returns the value to the session that asked for it.

## Journal

Every five minutes, after a successful poll, the IoT Box posts the reading to `/iot/thermometer_reading`. Odoo stores one row per sensor per five-minute block under IoT → Temperature. The same block is not stored twice. A block with no successful reading has no row. The thermometer Pi does not need an API key for this.

## Connection

Each probe has one driver thread and one socket on the IoT Box. The thread sends `T` and the serial, keeps bytes until CRLF, and sends the next command only after the current response.

The interface asks the host for `L` and puts every returned serial in the box report. A serial that is missing from a successful answer is left out. Odoo keeps that device record and marks it disconnected. A failed or timed-out list keeps the previous probes; they are dropped only after three failures in a row. When the host lists a probe again, one report marks it connected, or creates the record if it was deleted. A single unread does not remove the probe. Plugging in another DS18B20 does not require a new entry in the module.

## Configuration

Edit `HOSTS` in `iot_handlers/interfaces/thermometer_interface.py`. The IP address is not written anywhere else. Probes are not listed there.

```python
HOSTS = (
    {
        "host": "192.168.178.38",
        "port": 8071,
        "protocol": "ds18b20",
    },
)
```

`identifier` is `thermometer-` plus the serial the host reported. It stays the same for that chip. The device name is `DS18B20` plus the last four characters of the serial. When more than one probe is connected, a request without a serial is `ERR`.

Timeouts, unless a probe dict overrides them: connect 5 seconds, read 3 seconds, poll every 5 seconds, reconnect backoff from 1 second up to 10 seconds.

## Deploy

1. Copy `pi/thermometer_server.py` to `/opt/thermometer/thermometer_server.py` on the thermometer Pi.
2. Copy `pi/thermometer.service` to `/etc/systemd/system/thermometer.service`. The service user is `icestudio`.
3. `sudo systemctl daemon-reload && sudo systemctl enable --now thermometer`
4. Install **Thermometer IoT** on the Odoo.sh database. The IoT app must already be installed.
5. Enable custom handlers on the IoT Box.
6. Restart the IoT Box, or use its load-handlers action, so it downloads `/iot/get_handlers` and restarts.
7. Each probe on the bus appears as its own thermometer device. On the next five-minute mark a row appears under IoT → Temperature. Update the Pi server before the IoT Box, so `L` is already available when the box asks.

Port 8071 is for the local network. Do not publish it on the router.

After a later change to the handler files, upgrade the module and restart the IoT Box again. The server does not run the socket code. The box copies `iot_handlers/` into its own `iot_drivers` addon.

## Tests

Parser and fake-socket tests live in `tests/test_thermometer.py`. From the `odoo` directory, without a probe:

```bash
python3 -m unittest thermometer_iot.tests.test_thermometer
```

A reading from the physical probe, device registration, and an event inside Odoo still have to be checked on the IoT Box.
