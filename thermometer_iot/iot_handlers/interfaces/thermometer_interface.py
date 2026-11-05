"""Report a configured DS18B20 host only while its TCP port accepts a connection.

A probe that stops answering is left out of the box report. Odoo keeps the
record and marks it disconnected. It is reported again when the port answers.
"""

import logging
import socket
import time

from odoo.addons.iot_drivers.interface import Interface

_logger = logging.getLogger(__name__)

# Addresses live only here. Add one dict per probe. The identifier is stored
# on the Odoo IoT device, so it must stay stable across restarts.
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

PROBE_TIMEOUT = 1.0
PROBE_AGAIN_AFTER = 15.0


def connected_driver(identifier):
    """The live driver, if this probe is already registered on the box."""
    try:
        from odoo.addons.iot_drivers.main import iot_devices
    except Exception:
        return None
    return iot_devices.get(identifier)


def port_accepts_connection(host, port, timeout=PROBE_TIMEOUT):
    """Open and close one TCP connection. The thermometer driver is not running yet."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


class ThermometerInterface(Interface):
    _loop_delay = 3

    def __init__(self):
        super().__init__()
        self._quiet_until = {}

    def get_devices(self):
        devices = {}
        now = time.monotonic()
        for probe in THERMOMETERS:
            identifier = probe.get("identifier")
            if not identifier or identifier in devices:
                _logger.error("Thermometer identifier missing or duplicated: %s", identifier)
                continue
            if self._reportable(identifier, probe, now):
                devices[identifier] = dict(probe)
        return devices

    def _reportable(self, identifier, probe, now):
        # A connected driver already holds the socket. A second probe would
        # race that connection.
        current = connected_driver(identifier)
        if current is not None and getattr(current, "reachable", False):
            self._quiet_until.pop(identifier, None)
            return True
        if self._quiet_until.get(identifier, 0) > now:
            return False
        if port_accepts_connection(probe["host"], probe["port"]):
            self._quiet_until.pop(identifier, None)
            return True
        self._quiet_until[identifier] = now + PROBE_AGAIN_AFTER
        _logger.info(
            "Thermometer %s at %s:%s is not answering",
            identifier, probe.get("host"), probe.get("port"),
        )
        return False
