{
    "name": "Thermometer IoT",
    "summary": "IoT Box driver for a DS18B20 on the local network",
    "version": "20.0.1.0.13",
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

The driver runs on the IoT Box. It asks the thermometer host which DS18B20
probes are on the bus and publishes each one. Every five minutes it stores
a reading in Odoo. A probe that is plugged in later appears on its own.
""",
}
