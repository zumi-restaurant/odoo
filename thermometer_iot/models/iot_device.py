from odoo import fields, models


class IotBox(models.Model):
    _inherit = "iot.box"

    def unlink(self):
        # Deleting the box must remove its devices. The restore below is only
        # for a device deleted on its own.
        return super(IotBox, self.with_context(zumi_skip_recreate=True)).unlink()


class IotDevice(models.Model):
    _inherit = "iot.device"

    type = fields.Selection(
        selection_add=[("thermometer", "Thermometer")],
        ondelete={"thermometer": "set null"},
    )

    def _zumi_keep_after_delete(self):
        self.ensure_one()
        identifier = self.identifier or ""
        return self.type == "thermometer" or identifier.startswith("kern-ixc-")

    def unlink(self):
        if self.env.context.get("zumi_skip_recreate"):
            return super().unlink()
        keep = []
        for device in self:
            if not device._zumi_keep_after_delete() or not device.iot_id:
                continue
            keep.append({
                "name": device.name,
                "identifier": device.identifier,
                "type": device.type,
                "connection": device.connection,
                "iot_id": device.iot_id.id,
            })
        result = super().unlink()
        if not keep:
            return result
        alive = set(self.env["iot.box"].browse({row["iot_id"] for row in keep}).exists().ids)
        rows = [row for row in keep if row["iot_id"] in alive]
        if rows:
            # The person deleting the device may not have create access.
            # The record is restored by the system, not by that user.
            self.sudo().with_context(zumi_skip_recreate=True).create(rows)
        return result
