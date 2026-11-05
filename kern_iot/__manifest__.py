{
    "name": "KERN IoT Scale",
    "summary": "IoT Box driver for KERN IXC scales using KCP over TCP",
    "version": "20.0.1.0.1",
    "author": "Zumi Restaurant",
    "category": "Internet of Things",
    "license": "LGPL-3",
    "depends": ["iot"],
    "installable": True,
    "application": False,
    "description": """
KERN IXC scales on the local network, exposed to Odoo as IoT electronic scales.

The driver runs on the IoT Box. It sends KCP command SI and publishes the weight
in grams through the standard IoT device event.
""",
}
