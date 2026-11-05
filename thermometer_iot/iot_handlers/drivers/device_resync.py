"""Report the connected drivers to Odoo again after a device record is deleted.

The IoT Box normally sends its device list once, when that list changes.
Deleting the record in Odoo does not change the list on the box, so the
record stays gone. This thread sends the current drivers on a short interval.

Odoo 20 finds the box by token, then by the ``mac`` value, which it compares
to the box serial number. The token saved on this box does not match, and the
Ethernet address is not the serial, so the stock report never lands. The
report below uses the serial number for that lookup.
"""

import logging
import threading
import time

_logger = logging.getLogger(__name__)

_RESEND_SECONDS = 15

try:
    from odoo.addons.iot_drivers.main import Manager, iot_devices, manager
    from odoo.addons.iot_drivers.tools import helpers, system
except ImportError:
    Manager = None

# Replayed websocket history arrives in the first seconds after every start.
# "server_clear" wipes the database link. "toggle_custom_handlers" with
# enable=False runs git clean and deletes these drivers. Ignore both only
# during that window; a later action from the homepage still works.
_STARTED = time.monotonic()
_IGNORE_CLEAR_SECONDS = 90


def _ignore_startup_disconnect():
    if getattr(helpers, "_zumi_ignore_startup_clear", False):
        return
    helpers._zumi_ignore_startup_clear = True
    real_disconnect = helpers.disconnect_from_server

    def _disconnect(*args, **kwargs):
        if time.monotonic() - _STARTED < _IGNORE_CLEAR_SECONDS:
            _logger.warning("Ignoring database disconnect during startup")
            return None
        return real_disconnect(*args, **kwargs)

    helpers.disconnect_from_server = _disconnect
    real_toggle = helpers.toggle_custom_handlers

    def _toggle(*args, **kwargs):
        enable = kwargs.get("enable", args[0] if args else True)
        if not enable and time.monotonic() - _STARTED < _IGNORE_CLEAR_SECONDS:
            _logger.warning("Ignoring custom-handler reset during startup")
            return None
        return real_toggle(*args, **kwargs)

    helpers.toggle_custom_handlers = _toggle
    # communication.py may have bound the function at import time.
    try:
        from odoo.addons.iot_drivers.tools import communication
    except ImportError:
        communication = None
    if communication is not None and getattr(communication, "helpers", None) is helpers:
        return
    for module in (communication,):
        if module is None:
            continue
        if getattr(module, "disconnect_from_server", None) is real_disconnect:
            module.disconnect_from_server = _disconnect


def _keep_readings_on_the_box():
    """Odoo 20 rejects /iot/box/send_websocket when session_id is missing.

    device_changed posts every reading. A poll has no browser session, so
    each temperature or weight change became a traceback. An action result
    includes the session and is still delivered. Re-apply the guard after a
    reload: the server recreates this module's globals and drops an earlier
    assignment.
    """
    from odoo.addons.iot_drivers import event_manager as event_manager_module
    from odoo.addons.iot_drivers import websocket_client as websocket_module

    current = event_manager_module.EventManager.device_changed.__globals__.get("send_to_controller")
    if getattr(current, "_zumi_skip_unsolicited", False):
        return
    real_send = websocket_module.send_to_controller

    def send_to_controller(params, method="send_websocket", server_url=None):
        if method == "send_websocket" and not params.get("session_id"):
            return None
        return real_send(params, method=method, server_url=server_url)

    send_to_controller._zumi_skip_unsolicited = True
    websocket_module.send_to_controller = send_to_controller
    event_manager_module.send_to_controller = send_to_controller
    event_manager_module.EventManager.device_changed.__globals__["send_to_controller"] = send_to_controller


def _install():
    if Manager is None:
        return
    _ignore_startup_disconnect()
    _keep_readings_on_the_box()
    if getattr(Manager, "_zumi_device_resync", False):
        return
    Manager._zumi_device_resync = True
    original = Manager._send_all_devices

    def _send_all_devices(self, server_url=None):
        real_mac = system.get_mac_address
        # Odoo compares this field with the box serial, not the Ethernet address.
        system.get_mac_address = lambda: self.identifier
        try:
            if not iot_devices:
                return None
            self.previous_iot_devices = iot_devices.copy()
            return original(self, server_url=server_url)
        finally:
            system.get_mac_address = real_mac

    Manager._send_all_devices = _send_all_devices

    def _loop():
        time.sleep(5)
        while True:
            try:
                if iot_devices:
                    manager._send_all_devices()
            except Exception:
                _logger.exception("Could not report IoT devices to Odoo")
            time.sleep(_RESEND_SECONDS)

    threading.Thread(target=_loop, name="zumi-device-resync", daemon=True).start()
    _logger.info("IoT device resync started, every %s s", _RESEND_SECONDS)


_install()
