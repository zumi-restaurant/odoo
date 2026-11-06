"""Report every DS18B20 the thermometer host currently has on its bus.

The host answers ``L`` with the serials it sees. A probe that disappears is
left out of the box report. Odoo keeps the record and marks it disconnected.
It is reported again when the host lists it.
"""

import logging
import re
import socket
import time

from odoo.addons.iot_drivers.interface import Interface

_logger = logging.getLogger(__name__)

# The Raspberry Pi address lives only here. Probes are not listed: the host
# reports whichever DS18B20 is wired when the box asks.
HOSTS = (
    {
        "host": "192.168.178.38",
        "port": 8071,
        "protocol": "ds18b20",
    },
)

PROBE_TIMEOUT = 8.0
PROBE_AGAIN_AFTER = 15.0
# One timed-out list is a busy bus, not an empty one. Drop the probes only
# after this many failed lists in a row.
FAILURES_BEFORE_REMOVAL = 3
_SERIAL_RE = re.compile(r"28-[0-9a-f]{12}\Z")


def sensors_on_host(host, port, timeout=PROBE_TIMEOUT):
    """Serials from ``L``, an empty list when the bus is empty, or None.

    None means the host did not answer or does not understand ``L``. Callers
    leave that host out of this report and try again after the quiet window.
    """
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b"L\r\n")
            data = b""
            while b"\n" not in data:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                data += chunk
                if len(data) > 4096:
                    break
    except OSError:
        return None
    text = data.decode("ascii", errors="replace").strip()
    if text == "NONE":
        return []
    serials = []
    for token in text.split():
        serial = token.lower()
        if _SERIAL_RE.fullmatch(serial) and serial not in serials:
            serials.append(serial)
    if not serials:
        return None
    return serials


def live_devices():
    """The box device table. Tests replace this."""
    from odoo.addons.iot_drivers.main import iot_devices
    return iot_devices


class ThermometerInterface(Interface):
    _loop_delay = 3

    def __init__(self):
        super().__init__()
        self._quiet_until = {}
        self._last_serials = {}
        self._failures = {}

    def run(self):
        # The stock loop leaves a driver that exited in the detected set, so
        # the probe stays missing until the process restarts.
        while True:
            try:
                devices = self.get_devices()
                self._revive_dead(devices)
                self.update_iot_devices(devices)
            except Exception:
                _logger.exception("Thermometer interface failed")
            time.sleep(self._loop_delay)

    def _revive_dead(self, devices):
        detected = getattr(self, "_detected_devices", None)
        if not detected:
            return
        try:
            current = live_devices()
        except Exception:
            return
        for identifier in list(detected):
            if identifier not in devices:
                continue
            driver = current.get(identifier) if hasattr(current, "get") else None
            if driver is not None and driver.is_alive():
                continue
            detected.discard(identifier)

    def get_devices(self):
        devices = {}
        now = time.monotonic()
        for host in HOSTS:
            for serial in self._serials(host, now):
                identifier = "thermometer-" + serial
                devices[identifier] = {
                    "identifier": identifier,
                    "name": "DS18B20 " + serial[-4:],
                    "host": host["host"],
                    "port": int(host["port"]),
                    "protocol": host.get("protocol") or "ds18b20",
                    "sensor_serial": serial,
                }
        return devices

    def _serials(self, host, now):
        address = (host["host"], int(host["port"]))
        if self._quiet_until.get(address, 0) > now:
            return list(self._last_serials.get(address, []))
        serials = sensors_on_host(address[0], address[1])
        if serials is None:
            failures = self._failures.get(address, 0) + 1
            self._failures[address] = failures
            self._quiet_until[address] = now + PROBE_AGAIN_AFTER
            if failures >= FAILURES_BEFORE_REMOVAL:
                self._last_serials[address] = []
                _logger.info(
                    "Thermometer host %s:%s missed %s lists, reporting no probes",
                    address[0], address[1], failures,
                )
                return []
            _logger.info(
                "Thermometer host %s:%s did not list its probes",
                address[0], address[1],
            )
            return list(self._last_serials.get(address, []))
        self._failures.pop(address, None)
        self._quiet_until.pop(address, None)
        self._last_serials[address] = list(serials)
        return serials
