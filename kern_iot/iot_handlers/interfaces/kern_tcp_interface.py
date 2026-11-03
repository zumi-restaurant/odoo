"""Declare configured KERN scales. This interface does not open TCP connections."""

import logging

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


class KernTcpInterface(Interface):
    _loop_delay = 3

    def get_devices(self):
        devices = {}
        for scale in SCALES:
            identifier = scale.get("identifier")
            if not identifier or identifier in devices:
                _logger.error("KERN scale identifier missing or duplicated: %s", identifier)
                continue
            devices[identifier] = dict(scale)
        return devices
