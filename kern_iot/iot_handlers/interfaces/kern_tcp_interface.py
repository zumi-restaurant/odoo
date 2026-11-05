"""Report a configured KERN scale only while its TCP port accepts a connection.

A scale that stops answering is left out of the box report. Odoo keeps the
record and marks it disconnected. It is reported again when the port answers.
"""

import logging
import socket
import time

from odoo.addons.iot_drivers.interface import Interface

_logger = logging.getLogger(__name__)

# Addresses live only here. Add one dict per scale. The identifier is stored
# on the Odoo IoT device, so it must stay stable across restarts.
SCALES = (
    {
        "identifier": "kern-ixc-192-168-178-150",
        "name": "KERN IXC 30K-3",
        "host": "192.168.178.150",
        "port": 23,
        "protocol": "kcp",
    },
)

PROBE_TIMEOUT = 1.0
PROBE_AGAIN_AFTER = 15.0


def connected_driver(identifier):
    """The live driver, if this scale is already registered on the box."""
    try:
        from odoo.addons.iot_drivers.main import iot_devices
    except Exception:
        return None
    return iot_devices.get(identifier)


def port_accepts_connection(host, port, timeout=PROBE_TIMEOUT):
    """Open and close one TCP connection. The scale driver is not running yet."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


class KernTcpInterface(Interface):
    _loop_delay = 3

    def __init__(self):
        super().__init__()
        self._quiet_until = {}

    def get_devices(self):
        devices = {}
        now = time.monotonic()
        for scale in SCALES:
            identifier = scale.get("identifier")
            if not identifier or identifier in devices:
                _logger.error("KERN scale identifier missing or duplicated: %s", identifier)
                continue
            if self._reportable(identifier, scale, now):
                devices[identifier] = dict(scale)
        return devices

    def _reportable(self, identifier, scale, now):
        # A connected driver already holds the only socket this scale accepts.
        current = connected_driver(identifier)
        if current is not None and getattr(current, "reachable", False):
            self._quiet_until.pop(identifier, None)
            return True
        if self._quiet_until.get(identifier, 0) > now:
            return False
        if port_accepts_connection(scale["host"], scale["port"]):
            self._quiet_until.pop(identifier, None)
            return True
        self._quiet_until[identifier] = now + PROBE_AGAIN_AFTER
        _logger.info(
            "KERN scale %s at %s:%s is not answering",
            identifier, scale.get("host"), scale.get("port"),
        )
        return False
