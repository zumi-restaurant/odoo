"""TCP driver for a KERN scale speaking KCP.

One driver thread owns one socket. The only command sent is SI. Tare, zero,
and continuous transmission are present as methods and are not registered,
because their responses have not been captured from this scale.
"""

import logging
import socket
from threading import Lock

from odoo.addons.iot_drivers.driver import Driver
from odoo.addons.iot_drivers.iot_handlers.drivers.kern_kcp import (
    FrameBuffer,
    no_connection_payload,
    parse_line,
    reading_payload,
)
from odoo.addons.iot_drivers.iot_handlers.interfaces.kern_tcp_interface import KernTcpInterface

_logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 5
READ_TIMEOUT = 3
POLL_INTERVAL = 0.5
BACKOFF_START = 1
BACKOFF_MAX = 10
_COMMAND = b"SI\r\n"


class KernTcpDriver(Driver):
    interface = KernTcpInterface

    def __init__(self, identifier, device):
        super().__init__(identifier, device)
        self.device_type = "scale"
        self.device_connection = "network"
        self.device_name = device.get("name") or "KERN IXC"
        self._host = device["host"]
        self._port = int(device["port"])
        self._connect_timeout = float(device.get("connect_timeout", CONNECT_TIMEOUT))
        self._read_timeout = float(device.get("read_timeout", READ_TIMEOUT))
        self._poll_interval = float(device.get("poll_interval", POLL_INTERVAL))
        self._backoff_max = float(device.get("backoff_max", BACKOFF_MAX))
        self._backoff = float(device.get("backoff_start", BACKOFF_START))
        self._backoff_start = self._backoff
        self._socket = None
        self._socket_lock = Lock()
        self._io_lock = Lock()
        self._state_lock = Lock()
        self._frames = FrameBuffer()
        self._last_signature = None
        self.reachable = True
        self._actions["read_once"] = self._read_once
        self.data.update(no_connection_payload())

    @classmethod
    def supported(cls, device):
        return bool(
            isinstance(device, dict)
            and device.get("protocol") == "kcp"
            and device.get("host")
            and device.get("port")
        )

    def run(self):
        _logger.info(
            "KERN scale %s reader started for %s:%s",
            self.device_identifier, self._host, self._port,
        )
        while not self._stopped.is_set():
            try:
                readings = self._request_weight()
            except Exception as exc:
                if self._stopped.is_set():
                    break
                if not isinstance(exc, OSError):
                    _logger.exception("KERN scale %s reader failed", self.device_identifier)
                self._handle_connection_failure(exc)
                break
            with self._state_lock:
                self._backoff = self._backoff_start
            self._publish_readings(readings)
            if self._stopped.wait(self._poll_interval):
                break
        self._close_socket()
        _logger.info("KERN scale %s reader stopped", self.device_identifier)

    def disconnect(self):
        self.reachable = False
        self._stopped.set()
        self._close_socket()
        try:
            super().disconnect()
        except KeyError:
            return

    def _read_once(self, data):
        """One SI reading. The return value becomes the action result, in grams."""
        try:
            readings = self._request_weight()
        except Exception as exc:
            _logger.warning("KERN scale %s read_once failed: %s", self.device_identifier, exc)
            self._close_socket()
            payload = no_connection_payload()
            self._publish(payload)
            return 0
        with self._state_lock:
            self._backoff = self._backoff_start
        payload = self._publish_readings(readings)
        if data.get("detailed_response"):
            return {
                "weight": payload["result"],
                "stable": payload["stable"],
                "scale_status": payload["scale_status"],
                "unit": payload["unit"],
                "source_weight": payload["source_weight"],
                "source_unit": payload["source_unit"],
            }
        return payload["result"]

    def tare(self, data=None):
        """KCP T. Not sent until a response from this scale has been captured."""
        raise NotImplementedError("KCP T is not enabled until a live response is captured.")

    def zero(self, data=None):
        """KCP Z. Not sent until a response from this scale has been captured."""
        raise NotImplementedError("KCP Z is not enabled until a live response is captured.")

    def start_continuous(self, data=None):
        """KCP SIR. Not sent until a response from this scale has been captured."""
        raise NotImplementedError("KCP SIR is not enabled until a live response is captured.")

    def _request_weight(self):
        with self._io_lock:
            return self._exchange_locked()

    def _exchange_locked(self):
        sock = self._active_socket()
        try:
            sock.sendall(_COMMAND)
            lines = self._read_lines(sock)
        except Exception:
            self._close_socket()
            raise
        if not lines:
            self._close_socket()
            raise TimeoutError("no KCP response")
        readings = []
        for line in lines:
            try:
                readings.append(parse_line(line))
            except Exception:
                _logger.exception("KERN scale %s could not parse %r", self.device_identifier, line)
                readings.append(parse_line(""))
        return readings

    def _read_lines(self, sock):
        lines = []
        while not lines:
            if self._stopped.is_set():
                raise ConnectionError("driver stopped")
            chunk = sock.recv(1024)
            if not chunk:
                raise ConnectionError("scale closed the connection")
            decoded, overflow = self._frames.feed(chunk)
            lines.extend(decoded)
            if overflow and not lines:
                raise ConnectionError("KCP buffer exceeded")
        return lines

    def _publish_readings(self, readings):
        payload = no_connection_payload()
        for reading in readings:
            payload = reading_payload(reading)
            self._publish(payload, reading.raw)
        return payload

    def _publish(self, payload, raw=""):
        signature = (
            payload["scale_status"],
            payload["result"],
            payload["source_weight"],
            payload["source_unit"],
            payload["stable"],
            payload["error_code"],
        )
        with self._state_lock:
            if signature == self._last_signature:
                return
            self._last_signature = signature
            self.data.update(payload)
        if payload["status"] == "success":
            _logger.debug(
                "KERN scale %s %s g stable=%s",
                self.device_identifier, payload["result"], payload["stable"],
            )
        else:
            detail = f" ({raw})" if raw else ""
            _logger.warning(
                "KERN scale %s reports %s%s",
                self.device_identifier, payload["scale_status"], detail,
            )
        # The value stays on this box. Odoo 20 rejects a push that has no
        # browser session, and a poll has none. Driver.action() reports the
        # reading when a session asks for it.

    def _handle_connection_failure(self, exc):
        # Leave the reported list. The interface adds the scale again only
        # after its port accepts a new connection.
        self.reachable = False
        self._close_socket()
        _logger.warning(
            "KERN scale %s at %s:%s stopped answering: %s",
            self.device_identifier, self._host, self._port, exc,
        )
        self._publish(no_connection_payload())
        self.disconnect()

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
            self._frames.clear()
            return sock

    def _connect(self):
        _logger.info(
            "Connecting KERN scale %s to %s:%s",
            self.device_identifier, self._host, self._port,
        )
        sock = socket.create_connection((self._host, self._port), timeout=self._connect_timeout)
        sock.settimeout(self._read_timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            _logger.debug("TCP_NODELAY was not set for KERN scale %s", self.device_identifier)
        _logger.info("KERN scale %s connected to %s:%s", self.device_identifier, self._host, self._port)
        return sock

    def _close_socket(self):
        with self._socket_lock:
            sock = self._socket
            self._socket = None
        self._frames.clear()
        self._discard(sock)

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
