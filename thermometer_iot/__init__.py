# The IoT Box loads iot_handlers itself. The Odoo server must not import them.

try:
    from . import models
except ModuleNotFoundError:
    # The parser tests import this package on a machine without Odoo.
    pass
