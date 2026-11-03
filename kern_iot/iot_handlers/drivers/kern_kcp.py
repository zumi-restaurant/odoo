"""KERN Communication Protocol (KCP) framing and SI response parsing.

The parser has no Odoo imports so it can be tested on the server and loaded
on the IoT Box. Command bytes are not sent from here.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from threading import Lock

# Host units this driver converts. Anything else is kept as source data and
# is not turned into a gram value.
_GRAMS_PER_UNIT = {
    "kg": Decimal(1000),
    "g": Decimal(1),
}

# SI answers with response id "S" on the IXC. The KCP overview also shows an
# echoed "SI" id, so both are accepted. The second token is the status.
_RESPONSE_IDS = {"S", "SI"}
_STATUS_ONLY = {
    "I": "invalid",
    "L": "logical_error",
    "+": "overload",
    "-": "underload",
}
_WEIGHT_STATUS = {
    "S": "stable",
    "D": "unstable",
}


@dataclass(frozen=True)
class KcpReading:
    """One complete KCP line."""

    scale_status: str
    source_weight: str | None = None
    source_unit: str | None = None
    weight_g: Decimal | None = None
    error_code: str | None = None
    raw: str = ""

    @property
    def measured(self) -> bool:
        return self.weight_g is not None and self.scale_status in _WEIGHT_STATUS.values()


class FrameBuffer:
    """Collect TCP bytes until CRLF. One recv is not one response."""

    def __init__(self, limit: int = 4096):
        self._buffer = bytearray()
        self._lock = Lock()
        self.limit = limit

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()

    def feed(self, chunk: bytes) -> tuple[list[str], bool]:
        """Append chunk. Return complete lines and whether an unterminated overflow was discarded."""
        with self._lock:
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


def parse_line(line: str) -> KcpReading:
    """Parse one KCP line without its CRLF terminator."""
    raw = line.strip()
    if not raw or raw == "ES":
        code = "ES" if raw == "ES" else None
        return KcpReading("invalid", error_code=code, raw=raw)

    tokens = raw.split()
    if len(tokens) < 2 or tokens[0] not in _RESPONSE_IDS:
        return KcpReading("invalid", raw=raw)

    status = tokens[1]
    body = tokens[2:]
    if status in _STATUS_ONLY and not body:
        return KcpReading(_STATUS_ONLY[status], raw=raw)
    if status in _WEIGHT_STATUS:
        return _parse_weight(status, body, raw)
    return KcpReading("invalid", raw=raw)


def reading_payload(reading: KcpReading) -> dict:
    """Device data dict. ``result`` is grams when the line contains a weight."""
    if reading.measured:
        result = grams_to_result(reading.weight_g)
        return {
            "status": "success",
            "result": result,
            "value": result,
            "unit": "g",
            "stable": reading.scale_status == "stable",
            "scale_status": reading.scale_status,
            "source_weight": reading.source_weight or "",
            "source_unit": reading.source_unit or "",
            "error_code": "",
        }
    return {
        "status": "error",
        "result": 0,
        "value": 0,
        "unit": "",
        "stable": False,
        "scale_status": reading.scale_status,
        "source_weight": reading.source_weight or "",
        "source_unit": reading.source_unit or "",
        "error_code": reading.error_code or "",
    }


def no_connection_payload() -> dict:
    return {
        "status": "error",
        "result": 0,
        "value": 0,
        "unit": "",
        "stable": False,
        "scale_status": "no_connection",
        "source_weight": "",
        "source_unit": "",
        "error_code": "",
    }


def grams_to_result(weight_g: Decimal) -> int | float:
    """JSON number. Whole grams stay integers so 0.382 kg does not become a binary float."""
    integral = weight_g.to_integral_value()
    if weight_g == integral:
        return int(integral)
    return float(weight_g)


def _parse_weight(status: str, body: list[str], raw: str) -> KcpReading:
    scale_status = _WEIGHT_STATUS[status]
    if len(body) == 1 and not _is_weight(body[0]):
        return KcpReading("invalid", error_code=body[0], raw=raw)
    if len(body) < 2:
        return KcpReading("invalid", raw=raw)

    unit = body[-1]
    number = "".join(body[:-1])
    if not _is_weight(number):
        return KcpReading("invalid", raw=raw)

    factor = _GRAMS_PER_UNIT.get(unit)
    if factor is None:
        return KcpReading("invalid", source_weight=number, source_unit=unit, raw=raw)
    try:
        weight_g = Decimal(number) * factor
    except InvalidOperation:
        return KcpReading("invalid", source_weight=number, source_unit=unit, raw=raw)
    return KcpReading(
        scale_status,
        source_weight=number,
        source_unit=unit,
        weight_g=weight_g,
        raw=raw,
    )


def _is_weight(token: str) -> bool:
    if not token or token in {"-", ".", "-."}:
        return False
    body = token[1:] if token[0] == "-" else token
    if body.count(".") > 1 or not body.replace(".", "").isdigit():
        return False
    return any(character.isdigit() for character in body)
