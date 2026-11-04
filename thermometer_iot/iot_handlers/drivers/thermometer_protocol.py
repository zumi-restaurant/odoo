"""Line protocol for a DS18B20 host.

The parser has no Odoo imports so it can be tested on the server and loaded
on the IoT Box. The host is not contacted from here.

A request is ``T`` or ``T <serial>`` and a reading is ``<serial> <celsius>``.
Both lines end with CRLF. ``ERR`` means the host has no valid sample.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_MIN_C = Decimal("-55")
_MAX_C = Decimal("125")
_HEX = set("0123456789abcdef")


@dataclass(frozen=True)
class TemperatureReading:
    """One complete response line."""

    temperature_status: str
    sensor_serial: str = ""
    temperature: Decimal | None = None
    raw: str = ""

    @property
    def measured(self) -> bool:
        return self.temperature is not None and self.temperature_status == "ok"


class LineBuffer:
    """Collect TCP bytes until CRLF. One recv is not one response."""

    def __init__(self, limit: int = 256):
        self._buffer = bytearray()
        self.limit = limit

    def clear(self) -> None:
        self._buffer.clear()

    def feed(self, chunk: bytes) -> tuple[list[str], bool]:
        """Append chunk. Return complete lines and whether an unterminated overflow was discarded."""
        self._buffer.extend(chunk)
        lines: list[str] = []
        while True:
            newline = self._buffer.find(b"\n")
            if newline < 0:
                break
            raw = self._buffer[:newline]
            del self._buffer[: newline + 1]
            if raw.endswith(b"\r"):
                raw = raw[:-1]
            lines.append(raw.decode("ascii", errors="replace"))
        overflow = len(self._buffer) > self.limit
        if overflow:
            self._buffer.clear()
        return lines, overflow


def parse_line(line: str) -> TemperatureReading:
    """Parse one response line without its CRLF terminator."""
    raw = line.strip()
    if not raw or raw == "ERR":
        return TemperatureReading("invalid", raw=raw)

    serial, separator, number = raw.partition(" ")
    serial = serial.lower()
    if not separator or not _is_serial(serial):
        return TemperatureReading("invalid", raw=raw)
    try:
        temperature = Decimal(number)
    except InvalidOperation:
        return TemperatureReading("invalid", sensor_serial=serial, raw=raw)
    if not temperature.is_finite() or temperature < _MIN_C or temperature > _MAX_C:
        return TemperatureReading("invalid", sensor_serial=serial, raw=raw)
    return TemperatureReading("ok", sensor_serial=serial, temperature=temperature, raw=raw)


def reading_payload(reading: TemperatureReading) -> dict:
    """Device data dict. ``result`` is degrees Celsius when the line is valid."""
    if reading.measured:
        result = celsius_to_result(reading.temperature)
        return {
            "status": "success",
            "result": result,
            "value": result,
            "unit": "C",
            "sensor_serial": reading.sensor_serial,
            "temperature_status": "ok",
            "error_code": "",
        }
    return {
        "status": "error",
        "result": 0,
        "value": 0,
        "unit": "",
        "sensor_serial": reading.sensor_serial,
        "temperature_status": reading.temperature_status,
        "error_code": "",
    }


def no_connection_payload() -> dict:
    return {
        "status": "error",
        "result": 0,
        "value": 0,
        "unit": "",
        "sensor_serial": "",
        "temperature_status": "no_connection",
        "error_code": "",
    }


def celsius_to_result(temperature: Decimal) -> int | float:
    """JSON number. Whole degrees stay integers."""
    integral = temperature.to_integral_value()
    if temperature == integral:
        return int(integral)
    return float(temperature)


def _is_serial(serial: str) -> bool:
    return len(serial) == 15 and serial.startswith("28-") and all(character in _HEX for character in serial[3:])
