"""Serve DS18B20 readings to the Odoo IoT Box.

Run this on the Raspberry Pi that has the probe wired to GPIO4, not on the
IoT Box. ``L`` answers with every ``28-*`` serial on the bus, without starting
a conversion. ``T <serial>`` answers with one line, ``<serial> <celsius>``,
and only after the kernel reports CRC YES.

When ODOO_URL and ODOO_API_KEY are set, a valid reading is also stored through
JSON-2 as thermometer.reading. The port stays on the local network.
"""

from __future__ import annotations

import json
import logging
import os
import socketserver
import threading
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path

_MIN_C = Decimal("-55")
_MAX_C = Decimal("125")
_LOG = logging.getLogger("thermometer")
# Reading w1_slave starts a conversion and holds the bus. Two clients at once
# make one of them time out, so every bus access shares this lock.
_BUS = threading.Lock()


def reading_from_w1_text(text: str) -> Decimal | None:
    """Return Celsius from a w1_slave file, or None when the CRC did not pass."""
    lines = text.splitlines()
    if len(lines) < 2 or not lines[0].rstrip().endswith("YES"):
        return None
    position = lines[1].rfind("t=")
    if position < 0:
        return None
    try:
        millis = Decimal(lines[1][position + 2:].strip())
    except InvalidOperation:
        return None
    if not millis.is_finite():
        return None
    temperature = (millis / Decimal(1000)).quantize(Decimal("0.001"))
    if temperature < _MIN_C or temperature > _MAX_C:
        return None
    return temperature


def format_line(serial: str, temperature: Decimal) -> str:
    quantized = temperature.quantize(Decimal("0.001"))
    return f"{serial.lower()} {quantized}\r\n"


def list_serials(root: Path) -> list[str]:
    """Directory names only. Reading w1_slave would start a conversion."""
    with _BUS:
        if not root.is_dir():
            return []
        return sorted(
            path.name.lower()
            for path in root.glob("28-*")
            if path.is_dir()
        )


def response_for(command: str, readings: dict[str, Decimal], serials: list[str] | None = None) -> str:
    parts = command.strip().split()
    if len(parts) == 1 and parts[0] == "L":
        names = serials if serials is not None else sorted(readings)
        names = sorted(name.lower() for name in names)
        if not names:
            return "NONE\r\n"
        return " ".join(names) + "\r\n"
    if len(parts) == 1 and parts[0] == "T":
        if len(readings) != 1:
            return "ERR\r\n"
        serial, temperature = next(iter(readings.items()))
        return format_line(serial, temperature)
    if len(parts) == 2 and parts[0] == "T":
        temperature = readings.get(parts[1].lower())
        if temperature is None:
            return "ERR\r\n"
        return format_line(parts[1], temperature)
    return "ERR\r\n"


def read_devices(root: Path) -> dict[str, Decimal]:
    with _BUS:
        return _read_devices(root)


def _read_devices(root: Path) -> dict[str, Decimal]:
    found = {}
    if not root.is_dir():
        return found
    for path in sorted(root.glob("28-*")):
        slave = path / "w1_slave"
        if not slave.is_file():
            continue
        try:
            text = slave.read_text(encoding="ascii", errors="replace")
        except OSError:
            _LOG.warning("Could not read %s", slave)
            continue
        temperature = reading_from_w1_text(text)
        if temperature is not None:
            found[path.name.lower()] = temperature
    return found


def journal_body(serial: str, temperature: Decimal) -> dict:
    quantized = temperature.quantize(Decimal("0.001"))
    return {
        "sensor_serial": serial.lower(),
        "temperature": format(quantized, "f"),
    }


def post_reading(base_url: str, database: str, api_key: str, serial: str, temperature: Decimal) -> None:
    url = base_url.rstrip("/") + "/json/2/thermometer.reading/log_reading"
    body = json.dumps(journal_body(serial, temperature)).encode("utf-8")
    headers = {
        "Authorization": f"bearer {api_key}",
        "Content-Type": "application/json",
    }
    if database:
        headers["X-Odoo-Database"] = database
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:
        response.read()


class ProbeCache:
    """Last bus sample. Clients never start a conversion themselves.

    Two drivers asking at once used to queue behind the same conversion and
    the second one exceeded the box timeout. The box then stopped that driver
    and never started it again. The first ``L`` after this process starts is
    ``NONE``, so the box forgets those dead drivers and starts them on the
    next list.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._serials: list[str] = []
        self._temps: dict[str, Decimal] = {}
        self._ready = threading.Event()
        self._announced = False

    def sample(self, root: Path) -> None:
        serials = list_serials(root)
        temps = read_devices(root)
        with self._lock:
            self._serials = serials
            self._temps = temps
        self._ready.set()

    def reply(self, command: str, wait: float = 2.5) -> str:
        parts = command.strip().split()
        if parts == ["L"]:
            with self._lock:
                if not self._announced:
                    self._announced = True
                    return "NONE\r\n"
                serials = list(self._serials)
            return response_for("L", {}, serials)
        if not parts or parts[0] != "T":
            return "ERR\r\n"
        self._ready.wait(wait)
        with self._lock:
            temps = dict(self._temps)
        if len(parts) == 1:
            return response_for("T", temps)
        temperature = temps.get(parts[1].lower())
        if temperature is None:
            return "ERR\r\n"
        return format_line(parts[1], temperature)


class ThermometerHandler(socketserver.StreamRequestHandler):
    def handle(self):
        while True:
            line = self.rfile.readline()
            if not line:
                return
            command = line.decode("ascii", errors="replace")
            payload = self.server.cache.reply(command)
            self.wfile.write(payload.encode("ascii"))
            self.wfile.flush()


class ThermometerServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, w1_root: Path, cache: ProbeCache):
        self.w1_root = w1_root
        self.cache = cache
        super().__init__(address, ThermometerHandler)


def journal_loop(root: Path, stop: threading.Event, interval: float, post) -> None:
    while not stop.is_set():
        for serial, temperature in read_devices(root).items():
            if stop.is_set():
                return
            try:
                post(serial, temperature)
            except (OSError, urllib.error.URLError):
                _LOG.warning("Could not store a reading for %s", serial, exc_info=True)
            except Exception:
                _LOG.exception("Could not store a reading for %s", serial)
        if stop.wait(interval):
            return


def sample_loop(cache: ProbeCache, root: Path, stop: threading.Event, interval: float = 2.0) -> None:
    while not stop.is_set():
        try:
            cache.sample(root)
        except Exception:
            _LOG.exception("Could not read the 1-Wire bus")
        if stop.wait(interval):
            return


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port = int(_env("THERMOMETER_PORT") or "8071")
    root = Path(_env("W1_DEVICES") or "/sys/bus/w1/devices")
    stop = threading.Event()
    url = _env("ODOO_URL")
    api_key = _env("ODOO_API_KEY")
    if url and api_key:
        database = _env("ODOO_DB")
        interval = float(_env("THERMOMETER_LOG_INTERVAL") or "300")

        def post(serial, temperature):
            post_reading(url, database, api_key, serial, temperature)

        thread = threading.Thread(
            target=journal_loop,
            args=(root, stop, interval, post),
            name="thermometer-journal",
            daemon=True,
        )
        thread.start()
        _LOG.info("Storing readings in Odoo every %.0f s", interval)
    else:
        _LOG.info("ODOO_URL or ODOO_API_KEY is unset, so readings are not stored")

    cache = ProbeCache()
    sampler = threading.Thread(
        target=sample_loop,
        args=(cache, root, stop),
        name="thermometer-sample",
        daemon=True,
    )
    sampler.start()
    server = ThermometerServer(("0.0.0.0", port), root, cache)
    _LOG.info("Listening on port %s for 1-Wire devices in %s", port, root)
    try:
        server.serve_forever()
    finally:
        stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
