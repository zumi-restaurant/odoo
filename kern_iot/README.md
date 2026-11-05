# KERN IoT Scale

Odoo 20 IoT Box driver for a KERN IXC scale on the local network. The scale is an electronic scale (`device_type` `scale`). The driver talks KCP over TCP and publishes the weight in grams.

It does not know about recipes, manufacturing, or the production screen.

## Weight

The driver sends `SI` and waits for one CRLF-terminated response. A verified reading looks like:

```text
S S      0.382 kg
```

`result` is grams. `0.382 kg` is published as `382`. The original text is kept in `source_weight` and `source_unit`.

| `scale_status` | Meaning | `status` | `result` |
| --- | --- | --- | --- |
| `stable` | `S S <weight> <unit>` | `success` | grams |
| `unstable` | `S D <weight> <unit>` | `success` | grams |
| `invalid` | `S I`, `ES`, a bad line, or a unit other than `kg` or `g` | `error` | `0` |
| `logical_error` | `S L` | `error` | `0` |
| `overload` | `S +` | `error` | `0` |
| `underload` | `S -` | `error` | `0` |
| `no_connection` | TCP connect, read, or timeout failed | `error` | `0` |

`kg` and `g` are converted with `decimal.Decimal`. Whole grams are sent as integers.

A background poll keeps the weight on the IoT Box and does not post it to Odoo. Odoo 20 rejects that post when it has no browser session. The standard action is `read_once`. With `detailed_response`, that action also returns `stable`, `scale_status`, and the source weight.

## Connection

Each scale has one driver thread and one socket. The thread sends `SI`, keeps bytes until CRLF, and sends the next command only after the current response. The stored weight changes when the weight or status changes, not on every identical poll.

The interface puts a scale in the box report only when its TCP port accepts a connection, or while that scale's driver is already connected. It does not open a second socket during a live session. When the scale stops answering, it leaves the report. Odoo keeps the device record and marks it disconnected. The next check is local, about 15 seconds later. When the scale answers again, one report marks it connected, or creates the record if it was deleted.

## Configuration

Edit `SCALES` in `iot_handlers/interfaces/kern_tcp_interface.py`. The IP address is not written anywhere else.

```python
SCALES = (
    {
        "identifier": "kern-ixc-192-168-178-150",
        "name": "KERN IXC 30K-3",
        "host": "192.168.178.150",
        "port": 23,
        "protocol": "kcp",
    },
)
```

`identifier` is what Odoo stores. Keep it stable when the address changes, or Odoo will treat the scale as a new device. A second scale is a second entry with its own identifier, host, and port.

Timeouts, unless a scale dict overrides them: connect 5 seconds, read 3 seconds, poll every 0.5 seconds, reconnect backoff from 1 second up to 10 seconds.

## Commands that are not sent

`I0` on this scale lists `SI`, `SIR`, `S`, `T`, `Z`, `SIU`, and `SIRU`. Only `SI` has been captured from the device (`S S      0.382 kg`). `T`, `Z`, and `SIR` are methods on the driver and are not actions, so Odoo cannot invoke them yet.

## Deploy

1. Install **KERN IoT Scale** on the Odoo.sh database. The IoT app must already be installed.
2. Enable custom handlers on the IoT Box.
3. Restart the IoT Box, or use its load-handlers action, so it downloads `/iot/get_handlers` and restarts.
4. The scale appears as **KERN IXC 30K-3**, type scale, connection network.

After a later change to these handler files, upgrade the module and restart the IoT Box again. The server does not run the socket code. The box copies `iot_handlers/` into its own `iot_drivers` addon.

## Tests

Parser and fake-socket tests live in `tests/test_kcp.py`. From the repository root, without a scale:

```bash
python3 -m unittest kern_iot.tests.test_kcp
```

A reading from the physical scale, device registration, and an event inside Odoo still have to be checked on the IoT Box.
