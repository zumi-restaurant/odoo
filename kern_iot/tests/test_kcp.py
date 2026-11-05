"""Parser tests, plus TCP behavior against a fake socket.

The fake socket does not replace a test on the IoT Box.
"""

import importlib.util
import sys
import threading
import time
import types
import unittest
from decimal import Decimal
from pathlib import Path

try:
    from odoo.tests.common import TransactionCase as TestCase
except ImportError:
    TestCase = unittest.TestCase


_MODULE_ROOT = Path(__file__).resolve().parents[1]
_PARSER_PATH = _MODULE_ROOT / "iot_handlers" / "drivers" / "kern_kcp.py"
_INTERFACE_PATH = _MODULE_ROOT / "iot_handlers" / "interfaces" / "kern_tcp_interface.py"
_DRIVER_PATH = _MODULE_ROOT / "iot_handlers" / "drivers" / "kern_tcp_driver.py"
_VERIFIED = b"S S      0.382 kg\r\n"


def _load_parser():
    name = "kern_kcp_under_test"
    spec = importlib.util.spec_from_file_location(name, _PARSER_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


kcp = _load_parser()


class TestKernKcpParser(TestCase):
    def test_verified_stable_kilograms_become_whole_grams(self):
        lines, overflow = kcp.FrameBuffer().feed(_VERIFIED)
        self.assertFalse(overflow)
        self.assertEqual(lines, ["S S      0.382 kg"])
        reading = kcp.parse_line(lines[0])
        payload = kcp.reading_payload(reading)

        self.assertEqual(reading.scale_status, "stable")
        self.assertEqual(reading.source_weight, "0.382")
        self.assertEqual(reading.source_unit, "kg")
        self.assertEqual(reading.weight_g, Decimal("382.000"))
        self.assertEqual(payload["status"], "success")
        self.assertEqual(payload["result"], 382)
        self.assertIsInstance(payload["result"], int)
        self.assertEqual(payload["value"], 382)
        self.assertTrue(payload["stable"])
        self.assertEqual(payload["unit"], "g")

    def test_unstable_grams_keep_source_precision(self):
        reading = kcp.parse_line("S D      129.07 g")
        payload = kcp.reading_payload(reading)
        self.assertEqual(reading.scale_status, "unstable")
        self.assertEqual(reading.source_weight, "129.07")
        self.assertEqual(reading.source_unit, "g")
        self.assertEqual(reading.weight_g, Decimal("129.07"))
        self.assertFalse(payload["stable"])
        self.assertEqual(payload["status"], "success")
        self.assertEqual(round(payload["result"], 2), 129.07)

    def test_negative_weight(self):
        reading = kcp.parse_line("S S    -100.00 g")
        self.assertEqual(reading.weight_g, Decimal("-100.00"))
        self.assertEqual(kcp.reading_payload(reading)["result"], -100)

    def test_hidden_decimal_space_is_not_part_of_the_number(self):
        reading = kcp.parse_line("S S    200.0  g")
        self.assertEqual(reading.source_weight, "200.0")
        self.assertEqual(reading.source_unit, "g")
        self.assertEqual(kcp.reading_payload(reading)["result"], 200)

    def test_fractional_grams_from_kilograms(self):
        reading = kcp.parse_line("S S     0.3824 kg")
        self.assertEqual(reading.weight_g, Decimal("382.4"))
        self.assertEqual(reading.source_weight, "0.3824")

    def test_status_lines_without_a_weight(self):
        cases = {
            "S I": "invalid",
            "S L": "logical_error",
            "S +": "overload",
            "S -": "underload",
            "ES": "invalid",
        }
        for line, status in cases.items():
            with self.subTest(line=line):
                reading = kcp.parse_line(line)
                payload = kcp.reading_payload(reading)
                self.assertEqual(reading.scale_status, status)
                self.assertIsNone(reading.weight_g)
                self.assertEqual(payload["status"], "error")
                self.assertEqual(payload["result"], 0)
                self.assertFalse(payload["stable"])

    def test_error_code_and_unsupported_unit_are_invalid(self):
        coded = kcp.parse_line("S S E1000")
        self.assertEqual(coded.scale_status, "invalid")
        self.assertEqual(coded.error_code, "E1000")
        self.assertIsNone(coded.weight_g)

        pounds = kcp.parse_line("S S       1.5 lb")
        self.assertEqual(pounds.scale_status, "invalid")
        self.assertEqual(pounds.source_weight, "1.5")
        self.assertEqual(pounds.source_unit, "lb")
        self.assertIsNone(pounds.weight_g)
        self.assertEqual(kcp.reading_payload(pounds)["result"], 0)

    def test_malformed_lines(self):
        for line in ("", "HELLO", "S", "S X", "S S", "S S not-a-weight kg"):
            with self.subTest(line=line):
                reading = kcp.parse_line(line)
                self.assertEqual(reading.scale_status, "invalid")
                self.assertIsNone(reading.weight_g)

    def test_partial_frame_then_completion(self):
        buffer = kcp.FrameBuffer()
        lines, overflow = buffer.feed(b"S S      0.")
        self.assertEqual(lines, [])
        self.assertFalse(overflow)
        lines, overflow = buffer.feed(b"382 kg\r\n")
        self.assertFalse(overflow)
        self.assertEqual(lines, ["S S      0.382 kg"])
        self.assertEqual(kcp.reading_payload(kcp.parse_line(lines[0]))["result"], 382)

    def test_several_frames_in_one_packet(self):
        packet = b"S S      1.250 kg\r\nS D      1.251 kg\r\nS +\r\n"
        lines, overflow = kcp.FrameBuffer().feed(packet)
        self.assertFalse(overflow)
        self.assertEqual(len(lines), 3)
        self.assertEqual(kcp.reading_payload(kcp.parse_line(lines[0]))["result"], 1250)
        second = kcp.parse_line(lines[1])
        self.assertEqual(second.scale_status, "unstable")
        self.assertEqual(second.weight_g, Decimal("1251"))
        self.assertEqual(kcp.parse_line(lines[2]).scale_status, "overload")

    def test_unterminated_overflow_is_discarded(self):
        buffer = kcp.FrameBuffer(limit=8)
        lines, overflow = buffer.feed(b"S S too-long")
        self.assertEqual(lines, [])
        self.assertTrue(overflow)
        lines, overflow = buffer.feed(b"S +\r\n")
        self.assertFalse(overflow)
        self.assertEqual(lines, ["S +\r\n".replace("\r\n", "")])

    def test_echoed_command_id_is_accepted(self):
        reading = kcp.parse_line("SI S      1 kg")
        self.assertEqual(reading.scale_status, "stable")
        self.assertEqual(kcp.reading_payload(reading)["result"], 1000)


class ScriptedSocket:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.sent = []
        self.closed = False
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value

    def setsockopt(self, *args, **kwargs):
        return None

    def sendall(self, data):
        if self.closed:
            raise OSError("closed")
        self.sent.append(bytes(data))

    def recv(self, size):
        if self.closed:
            raise OSError("closed")
        if not self.chunks:
            raise TimeoutError("timed out")
        item = self.chunks.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def shutdown(self, how):
        return None

    def close(self):
        self.closed = True


class HoldingSocket(ScriptedSocket):
    def recv(self, size):
        if self.chunks:
            return super().recv(size)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if self.closed:
                raise OSError("closed")
            time.sleep(0.01)
        raise TimeoutError("timed out")


class TestKernTcpDriver(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.modules = _load_driver_modules()

    def setUp(self):
        super().setUp()
        self.created = []
        self.scripts = []
        driver_module = self.modules["driver"]
        self._original_connect = driver_module.socket.create_connection
        driver_module.socket.create_connection = self._connect
        self.modules["events"].event_manager.events.clear()
        self.driver = None

    def tearDown(self):
        if self.driver is not None:
            self.driver.disconnect()
            if self.driver.is_alive():
                self.driver.join(timeout=2)
        self.modules["driver"].socket.create_connection = self._original_connect
        super().tearDown()

    def test_address_comes_from_the_device_and_one_socket_is_reused(self):
        self.scripts = [[
            b"S S      0.382 kg\r\n",
            b"S S      0.382 kg\r\n",
        ]]
        driver = self._driver()
        first = driver._request_weight()
        second = driver._request_weight()

        self.assertEqual(len(self.created), 1)
        address, timeout, sock = self.created[0]
        self.assertEqual(address, ("10.1.2.3", 23))
        self.assertEqual(timeout, 1)
        self.assertEqual(sock.sent, [b"SI\r\n", b"SI\r\n"])
        self.assertFalse(sock.closed)
        self.assertIs(driver._socket, sock)
        self.assertEqual(kcp.reading_payload(first[0])["result"], 382)
        self.assertEqual(second[0].source_weight, "0.382")
        self.assertNotIn("192.168.178.150", _DRIVER_PATH.read_text())

    def test_split_tcp_packet_is_one_reading(self):
        self.scripts = [[b"S S      0.", b"382 kg\r\n"]]
        readings = self._driver()._request_weight()
        self.assertEqual(len(readings), 1)
        self.assertEqual(kcp.reading_payload(readings[0])["result"], 382)
        self.assertEqual(len(self.created), 1)

    def test_timeout_closes_the_socket_and_the_next_read_reconnects(self):
        self.scripts = [
            [TimeoutError("timed out")],
            [b"S S      1.000 kg\r\n"],
        ]
        driver = self._driver()
        with self.assertRaises(TimeoutError):
            driver._request_weight()
        self.assertTrue(self.created[0][2].closed)
        self.assertIsNone(driver._socket)

        readings = driver._request_weight()
        self.assertEqual(len(self.created), 2)
        self.assertEqual(kcp.reading_payload(readings[0])["result"], 1000)
        self.assertFalse(self.created[1][2].closed)
        self.assertIs(driver._socket, self.created[1][2])

    def test_changed_readings_are_published_and_duplicates_are_not(self):
        first = b"S S      1.250 kg\r\nS D      1.251 kg\r\n"
        second = b"S D      1.251 kg\r\nS S      1.250 kg\r\n"
        self.scripts = [[first, second]]
        driver = self._driver()
        published = []

        class RecordingDict(dict):
            def update(self, payload):
                published.append((payload["result"], payload["stable"]))
                super().update(payload)

        driver.data = RecordingDict(driver.data)
        driver._publish_readings(driver._request_weight())
        driver._publish_readings(driver._request_weight())
        self.assertEqual(published, [(1250, True), (1251, False), (1250, True)])
        self.assertEqual(len(self.created), 1)

    def test_read_once_returns_grams_and_failure_reports_no_connection(self):
        self.scripts = [[
            b"S S      0.382 kg\r\n",
            b"S S      0.382 kg\r\n",
        ]]
        driver = self._driver()
        self.assertEqual(driver._read_once({}), 382)
        detailed = {
            "weight": 382,
            "stable": True,
            "scale_status": "stable",
            "unit": "g",
            "source_weight": "0.382",
            "source_unit": "kg",
        }
        self.assertEqual(driver._read_once({"detailed_response": True}), detailed)
        with self.assertLogs(
            "odoo.addons.iot_drivers.iot_handlers.drivers.kern_tcp_driver",
            level="WARNING",
        ):
            self.assertEqual(driver._read_once({}), 0)
        self.assertEqual(driver.data["scale_status"], "no_connection")
        self.assertTrue(self.created[0][2].closed)

    def test_unverified_commands_are_not_registered_or_sent(self):
        self.scripts = [[b"S +\r\n"]]
        driver = self._driver()
        self.assertEqual(set(driver._actions), {"read_once"})
        for method in (driver.tare, driver.zero, driver.start_continuous):
            with self.assertRaises(NotImplementedError):
                method({})
        self.assertEqual(self.created, [])

    def test_reader_thread_stops_and_closes_its_socket(self):
        driver = self._driver()
        self.driver = driver

        def connect(address, timeout=None):
            sock = HoldingSocket([_VERIFIED])
            self.created.append((address, timeout, sock))
            return sock

        self.modules["driver"].socket.create_connection = connect
        driver.start()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and driver.data.get("result") != 382:
            time.sleep(0.01)
        self.assertEqual(driver.data.get("result"), 382)
        driver.disconnect()
        driver.join(timeout=2)
        self.assertFalse(driver.is_alive())
        self.assertTrue(self.created[0][2].closed)
        self.assertIsNone(driver._socket)

    def test_connection_failure_removes_the_scale_from_the_list(self):
        driver = self._driver()
        self.assertTrue(driver.reachable)
        with self.assertLogs(
            "odoo.addons.iot_drivers.iot_handlers.drivers.kern_tcp_driver",
            level="WARNING",
        ):
            driver._handle_connection_failure(OSError("network unreachable"))
        self.assertFalse(driver.reachable)
        self.assertTrue(driver._stopped.is_set())
        self.assertIsNone(driver._socket)

    def test_interface_lists_a_scale_only_when_its_port_answers(self):
        interface_module = self.modules["interface"]
        original = interface_module.SCALES
        probes = []

        def probe(host, port, timeout=1.0):
            probes.append((host, port, timeout))
            return host == "10.0.0.8"

        interface_module.SCALES = (
            original[0],
            {
                "identifier": "kern-ixc-10-0-0-8",
                "name": "KERN IXC second",
                "host": "10.0.0.8",
                "port": 23,
                "protocol": "kcp",
            },
        )
        original_probe = interface_module.port_accepts_connection
        interface_module.port_accepts_connection = probe
        try:
            interface = interface_module.KernTcpInterface()
            devices = interface.get_devices()
            self.assertEqual(set(devices), {"kern-ixc-10-0-0-8"})
            self.assertEqual(devices["kern-ixc-10-0-0-8"]["host"], "10.0.0.8")
            devices["kern-ixc-10-0-0-8"]["host"] = "changed"
            self.assertEqual(set(interface.get_devices()), {"kern-ixc-10-0-0-8"})
        finally:
            interface_module.SCALES = original
            interface_module.port_accepts_connection = original_probe
        self.assertEqual(
            [host for host, _port, _timeout in probes],
            ["192.168.178.150", "10.0.0.8", "10.0.0.8"],
        )
        self.assertEqual(original[0]["host"], "192.168.178.150")
        self.assertEqual(_INTERFACE_PATH.read_text().count("192.168.178.150"), 1)
        driver_cls = self.modules["driver"].KernTcpDriver
        self.assertTrue(driver_cls.supported(original[0]))
        self.assertFalse(driver_cls.supported({"host": "10.0.0.8", "port": 23}))

    def test_interface_keeps_a_connected_scale_without_opening_another_socket(self):
        interface_module = self.modules["interface"]

        class Live:
            reachable = True

        def probe(host, port, timeout=1.0):
            raise AssertionError("probe while the driver is connected")

        original_lookup = interface_module.connected_driver
        original_probe = interface_module.port_accepts_connection
        interface_module.connected_driver = lambda identifier: Live()
        interface_module.port_accepts_connection = probe
        try:
            devices = interface_module.KernTcpInterface().get_devices()
        finally:
            interface_module.connected_driver = original_lookup
            interface_module.port_accepts_connection = original_probe
        self.assertEqual(set(devices), {"kern-ixc-192-168-178-150"})

    def _driver(self):
        self.driver = self.modules["driver"].KernTcpDriver("kern-test", {
            "name": "KERN test",
            "host": "10.1.2.3",
            "port": 23,
            "protocol": "kcp",
            "connect_timeout": 1,
            "read_timeout": 1,
            "poll_interval": 0,
            "backoff_start": 0,
            "backoff_max": 0,
        })
        return self.driver

    def _connect(self, address, timeout=None):
        sock = ScriptedSocket(self.scripts.pop(0))
        self.created.append((address, timeout, sock))
        return sock


def _load_driver_modules():
    """Load the real handler files against a stand-in of the IoT Box framework."""
    for name in (
        "odoo",
        "odoo.addons",
        "odoo.addons.iot_drivers",
        "odoo.addons.iot_drivers.iot_handlers",
        "odoo.addons.iot_drivers.iot_handlers.drivers",
        "odoo.addons.iot_drivers.iot_handlers.interfaces",
    ):
        if name not in sys.modules:
            package = types.ModuleType(name)
            package.__path__ = []
            package.__package__ = name
            sys.modules[name] = package

    class Driver(threading.Thread):
        interface = None
        priority = 0

        def __init__(self, identifier, device):
            super().__init__(daemon=True)
            self.dev = device
            self.device_identifier = identifier
            self.device_name = ""
            self.device_connection = "direct"
            self.device_type = ""
            self.data = {"value": "", "result": ""}
            self._actions = {}
            self._stopped = threading.Event()

        def disconnect(self):
            self._stopped.set()

    class Interface:
        _loop_delay = 3

        def __init__(self):
            return None

    class EventManager:
        def __init__(self):
            self.events = []

        def device_changed(self, device, data=None):
            payload = dict(device.data)
            if data:
                payload.update(data)
            self.events.append(payload)

    _install_module("odoo.addons.iot_drivers.interface", {"Interface": Interface})
    _install_module("odoo.addons.iot_drivers.driver", {"Driver": Driver})
    event_module = _install_module(
        "odoo.addons.iot_drivers.event_manager",
        {"event_manager": EventManager()},
    )
    parser = _load_file(
        "odoo.addons.iot_drivers.iot_handlers.drivers.kern_kcp",
        _PARSER_PATH,
    )
    interface = _load_file(
        "odoo.addons.iot_drivers.iot_handlers.interfaces.kern_tcp_interface",
        _INTERFACE_PATH,
    )
    driver = _load_file(
        "odoo.addons.iot_drivers.iot_handlers.drivers.kern_tcp_driver",
        _DRIVER_PATH,
    )
    return {
        "parser": parser,
        "interface": interface,
        "driver": driver,
        "events": event_module,
    }


def _install_module(name, attributes):
    module = types.ModuleType(name)
    module.__package__ = name.rpartition(".")[0]
    for key, value in attributes.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def _load_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
