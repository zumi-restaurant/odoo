{
    "name": "Thermometer IoT",
    "summary": "IoT Box driver for a DS18B20 on the local network",
    "version": "20.0.1.0.5",
    "author": "Zumi Restaurant",
    "category": "Internet of Things",
    "license": "LGPL-3",
    "depends": ["iot"],
    "data": [
        "security/ir.access.csv",
        "views/thermometer_reading_views.xml",
    ],
    "installable": True,
    "application": False,
    "description": """
DS18B20 probes on the local network, exposed to Odoo as IoT devices.

The driver runs on the IoT Box. It asks the thermometer host for one reading
and publishes the temperature in degrees Celsius. The host also stores a
journal entry when Odoo API credentials are configured.
""",
}
