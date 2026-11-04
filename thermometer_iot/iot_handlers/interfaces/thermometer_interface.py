"""Declare configured DS18B20 hosts. This interface does not open connections."""

import logging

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


class ThermometerInterface(Interface):
    _loop_delay = 3

    def get_devices(self):
        devices = {}
        for probe in THERMOMETERS:
            identifier = probe.get("identifier")
            if not identifier or identifier in devices:
                _logger.error("Thermometer identifier missing or duplicated: %s", identifier)
                continue
            devices[identifier] = dict(probe)
        return devices
