"""Store reachability on the IoT device without creating or deleting records.

The box report contains only devices that answered. A device of this box that
is absent from the report stays in Odoo and is marked disconnected. A device
in the report is marked connected. Creation of a newly reachable device, and
deletion from the IoT box card, stay with the standard setup and the delete
button.
"""

import logging

from odoo import http
from odoo.exceptions import ValidationError
from odoo.http import request
from odoo.addons.iot.controllers.main import IoTController

_logger = logging.getLogger(__name__)


class ZumiIotController(IoTController):
    @http.route(
        "/iot/thermometer_reading",
        type="jsonrpc",
        auth="public",
        cors="*",
        csrf=False,
        save_session=False,
    )
    def iot_thermometer_reading(self, iot_box, sensor_serial, temperature):
        """One journal row for a probe this box is allowed to report."""
        box = self._zumi_find_box(iot_box or {})
        if not box or not self._zumi_has_sensor(box, sensor_serial):
            return False
        try:
            reading_id = request.env["thermometer.reading"].sudo().log_reading(
                sensor_serial,
                temperature,
            )
        except ValidationError:
            _logger.warning("Rejected thermometer reading %s", sensor_serial)
            return False
        return bool(reading_id)

    @staticmethod
    def _zumi_has_sensor(box, sensor_serial):
        serial = str(sensor_serial or "").strip().lower()
        if not serial:
            return False
        marker = "thermometer-" + serial
        for device in box.device_ids:
            if device.type == "thermometer" and (device.identifier or "").lower() == marker:
                return True
        return False

    @http.route()
    def iot_box_setup(self, iot_box, devices=None):
        result = super().iot_box_setup(iot_box, devices)
        self._zumi_apply_connection_status(iot_box, devices or {})
        return result

    def _zumi_apply_connection_status(self, iot_box, devices):
        box = self._zumi_find_box(iot_box)
        if not box:
            return
        reported = set(devices)
        managed = box.device_ids.filtered(self._zumi_managed)
        if not managed:
            return
        status_field = managed._fields.get("connected_status")
        if status_field:
            self._zumi_write_selection(managed, status_field, reported)
            return
        if "connected" in managed._fields:
            self._zumi_write_boolean(managed, reported)

    def _zumi_find_box(self, iot_box):
        Box = request.env["iot.box"].sudo()
        token = iot_box.get("token")
        if token and token != "False" and "token" in Box._fields:
            box = Box.search([("token", "=", token)], limit=1)
            if box:
                return box
        identifier = iot_box.get("identifier") or iot_box.get("mac")
        if identifier and "identifier" in Box._fields:
            return Box.search([("identifier", "=", identifier)], limit=1)
        return Box.browse()

    @staticmethod
    def _zumi_managed(device):
        identifier = device.identifier or ""
        return device.type == "thermometer" or identifier.startswith("kern-ixc-")

    def _zumi_write_selection(self, devices, field, reported):
        allowed = {key for key, _label in field._description_selection(devices.env)}
        if "connected" not in allowed or "disconnected" not in allowed:
            _logger.warning(
                "IoT connection status values are %s",
                ", ".join(sorted(allowed)),
            )
            return
        connected = devices.browse()
        disconnected = devices.browse()
        for device in devices:
            target = "connected" if device.identifier in reported else "disconnected"
            if device.connected_status == target:
                continue
            if target == "connected":
                connected |= device
            else:
                disconnected |= device
        if connected:
            connected.sudo().write({"connected_status": "connected"})
            _logger.info(
                "IoT devices connected: %s",
                ", ".join(connected.mapped("identifier")),
            )
        if disconnected:
            disconnected.sudo().write({"connected_status": "disconnected"})
            _logger.info(
                "IoT devices disconnected: %s",
                ", ".join(disconnected.mapped("identifier")),
            )

    @staticmethod
    def _zumi_write_boolean(devices, reported):
        for device in devices:
            connected = device.identifier in reported
            if device.connected != connected:
                device.sudo().write({"connected": connected})
