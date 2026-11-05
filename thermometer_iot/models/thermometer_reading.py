from datetime import timedelta
from decimal import Decimal, InvalidOperation

from odoo import api, fields, models
from odoo.exceptions import ValidationError

_MIN_C = Decimal("-55")
_MAX_C = Decimal("125")


class ThermometerReading(models.Model):
    _name = "thermometer.reading"
    _description = "Thermometer Reading"
    _order = "measured_at desc, id desc"

    sensor_serial = fields.Char(required=True, index=True)
    temperature = fields.Float(digits=(6, 3), required=True)
    measured_at = fields.Datetime(required=True, default=fields.Datetime.now, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("sensor_serial"):
                vals["sensor_serial"] = str(vals["sensor_serial"]).strip().lower()
        return super().create(vals_list)

    @api.model
    def log_reading(self, sensor_serial, temperature):
        """Store one Celsius reading for this five-minute block.

        A second call for the same sensor in the same block returns the row
        that is already there. Blocks start at :00, :05, :10 and so on.
        """
        serial = str(sensor_serial).strip().lower()
        value = self._celsius(temperature)
        now = fields.Datetime.now()
        if isinstance(now, str):
            now = fields.Datetime.to_datetime(now)
        block_start = now.replace(
            minute=(now.minute // 5) * 5,
            second=0,
            microsecond=0,
        )
        existing = self.search([
            ("sensor_serial", "=", serial),
            ("measured_at", ">=", block_start),
            ("measured_at", "<", block_start + timedelta(minutes=5)),
        ], limit=1)
        if existing:
            return existing.id
        reading = self.create({
            "sensor_serial": serial,
            "temperature": value,
            "measured_at": now,
        })
        return reading.id

    @api.constrains("sensor_serial", "temperature")
    def _check_reading(self):
        for reading in self:
            serial = reading.sensor_serial or ""
            if len(serial) != 15 or not serial.startswith("28-") or any(
                character not in "0123456789abcdef" for character in serial[3:]
            ):
                raise ValidationError("The sensor serial is not a DS18B20 id.")
            value = Decimal(str(reading.temperature))
            if value < _MIN_C or value > _MAX_C:
                raise ValidationError("The temperature is outside the DS18B20 range.")

    @staticmethod
    def _celsius(temperature):
        if isinstance(temperature, bool) or temperature in (None, ""):
            raise ValidationError("The temperature is not a number.")
        try:
            value = Decimal(str(temperature))
        except InvalidOperation:
            raise ValidationError("The temperature is not a number.") from None
        if not value.is_finite() or value < _MIN_C or value > _MAX_C:
            raise ValidationError("The temperature is outside the DS18B20 range.")
        return value
