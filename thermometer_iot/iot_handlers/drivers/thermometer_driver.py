"""TCP driver for a DS18B20 host.

One driver thread owns one socket. Each poll sends T and the serial, then
waits for one CRLF line. The host is the Raspberry Pi that has the probe
wired to GPIO4. This process runs on the IoT Box.
"""

import logging
import select
import socket
from threading import Lock

from odoo.addons.iot_drivers.driver import Driver
from odoo.addons.iot_drivers.iot_handlers.drivers.thermometer_journal import (
    post_reading,
    store_reading,
)
from odoo.addons.iot_drivers.iot_handlers.drivers.thermometer_protocol import (
    LineBuffer,
    TemperatureReading,
    no_connection_payload,
    parse_line,
    reading_payload,
)
from odoo.addons.iot_drivers.iot_handlers.interfaces.thermometer_interface import (
    ThermometerInterface,
)

_logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 5
READ_TIMEOUT = 10
POLL_INTERVAL = 5
BACKOFF_START = 1
BACKOFF_MAX = 10


class ThermometerDriver(Driver):
    interface = ThermometerInterface

    def __init__(self, identifier, device):
        super().__init__(identifier, device)
        self.device_type = "thermometer"
        self.device_connection = "network"
        self.device_name = device.get("name") or "DS18B20"
        self._host = device["host"]
        self._port = int(device["port"])
        self._sensor_serial = str(device.get("sensor_serial") or "").strip().lower()
        self._connect_timeout = float(device.get("connect_timeout", CONNECT_TIMEOUT))
        self._read_timeout = float(device.get("read_timeout", READ_TIMEOUT))
        self._poll_interval = float(device.get("poll_interval", POLL_INTERVAL))
        self._backoff_max = float(device.get("backoff_max", BACKOFF_MAX))
        self._backoff = float(device.get("backoff_start", BACKOFF_START))
        self._backoff_start = self._backoff
        self._command = self._request_bytes()
        self._socket = None
        self._socket_lock = Lock()
        self._io_lock = Lock()
        self._state_lock = Lock()
        self._lines = LineBuffer()
        self._last_signature = None
        self._journal_minute = None
        self.reachable = True
        self._actions["read_once"] = self._read_once
        self.data.update(no_connection_payload())

    @classmethod
    def supported(cls, device):
        return bool(
            isinstance(device, dict)
            and device.get("protocol") == "ds18b20"
            and device.get("host")
            and device.get("port")
        )

    def run(self):
        _logger.info(
            "Thermometer %s reader started for %s:%s",
            self.device_identifier, self._host, self._port,
        )
        while not self._stopped.is_set():
            try:
                reading = self._request_temperature()
            except Exception as exc:
                if self._stopped.is_set():
                    break
                if not isinstance(exc, OSError):
                    _logger.exception("Thermometer %s reader failed", self.device_identifier)
                self._handle_connection_failure(exc)
                continue
            with self._state_lock:
                self._backoff = self._backoff_start
            payload = self._publish_reading(reading)
            previous_minute = self._journal_minute
            self._journal_minute = store_reading(
                payload,
                post_reading,
                last_minute=self._journal_minute,
            )
            if (
                self._journal_minute is not None
                and self._journal_minute != previous_minute
            ):
                _logger.info(
                    "Thermometer %s stored %s C",
                    self.device_identifier, payload.get("result"),
                )
            if self._stopped.wait(self._poll_interval):
                break
        self._close_socket()
        _logger.info("Thermometer %s reader stopped", self.device_identifier)

    def disconnect(self):
        self.reachable = False
        self._stopped.set()
        self._close_socket()
        try:
            super().disconnect()
        except KeyError:
            return

    def _read_once(self, data):
        """One reading. The return value becomes the action result, in degrees Celsius."""
        try:
            reading = self._request_temperature()
        except Exception as exc:
            _logger.warning("Thermometer %s read_once failed: %s", self.device_identifier, exc)
            self._close_socket()
            payload = no_connection_payload()
            self._publish(payload)
            return 0
        with self._state_lock:
            self._backoff = self._backoff_start
        payload = self._publish_reading(reading)
        if data.get("detailed_response"):
            return {
                "temperature": payload["result"],
                "sensor_serial": payload["sensor_serial"],
                "unit": payload["unit"],
                "temperature_status": payload["temperature_status"],
            }
        return payload["result"]

    def _request_temperature(self):
        with self._io_lock:
            return self._exchange_locked()

    def _exchange_locked(self):
        sock = self._active_socket()
        try:
            sock.sendall(self._command)
            line = self._read_line(sock)
        except Exception:
            self._close_socket()
            raise
        reading = parse_line(line)
        if (
            reading.measured
            and self._sensor_serial
            and reading.sensor_serial != self._sensor_serial
        ):
            return TemperatureReading("invalid", raw=reading.raw)
        return reading

    def _read_line(self, sock):
        while True:
            if self._stopped.is_set():
                raise ConnectionError("driver stopped")
            self._wait_readable(sock)
            chunk = sock.recv(256)
            if not chunk:
                raise ConnectionError("thermometer closed the connection")
            lines, overflow = self._lines.feed(chunk)
            if lines:
                return lines[-1]
            if overflow:
                raise ConnectionError("thermometer line exceeded")

    def _wait_readable(self, sock):
        # settimeout alone has stayed blocked on this box after connect.
        # select uses its own deadline, so a silent peer cannot hold the thread.
        try:
            readable, _, _ = select.select([sock], [], [], self._read_timeout)
        except (TypeError, ValueError):
            return
        if not readable:
            raise TimeoutError("thermometer timed out")

    def _publish_reading(self, reading):
        payload = reading_payload(reading)
        self._publish(payload, reading.raw)
        return payload

    def _publish(self, payload, raw=""):
        signature = (
            payload["temperature_status"],
            payload["result"],
            payload["sensor_serial"],
        )
        with self._state_lock:
            if signature == self._last_signature:
                return
            self._last_signature = signature
            self.data.update(payload)
        if payload["status"] == "success":
            _logger.debug(
                "Thermometer %s %s C",
                self.device_identifier, payload["result"],
            )
        else:
            detail = f" ({raw})" if raw else ""
            _logger.warning(
                "Thermometer %s reports %s%s",
                self.device_identifier, payload["temperature_status"], detail,
            )
        # The live value stays on this box. A separate journal stores one row
        # every five minutes. Driver.action() still answers the session that asks.

    def _handle_connection_failure(self, exc):
        # A timed-out read is not an unplug. Leaving the device list here
        # made the interface keep the identifier and never start the thread
        # again, so Odoo stayed on disconnected while the probe answered.
        self._close_socket()
        _logger.warning(
            "Thermometer %s at %s:%s did not answer, retrying: %s",
            self.device_identifier, self._host, self._port, exc,
        )
        self._publish(no_connection_payload())
        if self._stopped.wait(self._backoff):
            return
        self._backoff = min(self._backoff * 2, self._backoff_max)

    def _active_socket(self):
        with self._socket_lock:
            current = self._socket
        if current is not None:
            return current
        sock = self._connect()
        with self._socket_lock:
            if self._stopped.is_set():
                self._discard(sock)
                raise ConnectionError("driver stopped")
            if self._socket is not None:
                self._discard(sock)
                return self._socket
            self._socket = sock
            self._lines.clear()
            return sock

    def _connect(self):
        _logger.info(
            "Connecting thermometer %s to %s:%s",
            self.device_identifier, self._host, self._port,
        )
        sock = socket.create_connection((self._host, self._port), timeout=self._connect_timeout)
        sock.settimeout(self._read_timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            _logger.debug("TCP_NODELAY was not set for thermometer %s", self.device_identifier)
        _logger.info(
            "Thermometer %s connected to %s:%s",
            self.device_identifier, self._host, self._port,
        )
        return sock

    def _close_socket(self):
        with self._socket_lock:
            sock = self._socket
            self._socket = None
        self._lines.clear()
        self._discard(sock)

    def _request_bytes(self):
        if self._sensor_serial:
            return f"T {self._sensor_serial}\r\n".encode("ascii")
        return b"T\r\n"

    @staticmethod
    def _discard(sock):
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
