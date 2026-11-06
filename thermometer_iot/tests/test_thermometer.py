"""Parser tests, plus TCP behavior against a fake socket.

The fake socket does not replace a test on the IoT Box.
"""

import importlib.util
import sys
import tempfile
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
_PROTOCOL_PATH = _MODULE_ROOT / "iot_handlers" / "drivers" / "thermometer_protocol.py"
_JOURNAL_PATH = _MODULE_ROOT / "iot_handlers" / "drivers" / "thermometer_journal.py"
_INTERFACE_PATH = _MODULE_ROOT / "iot_handlers" / "interfaces" / "thermometer_interface.py"
_DRIVER_PATH = _MODULE_ROOT / "iot_handlers" / "drivers" / "thermometer_driver.py"
_SERVER_PATH = _MODULE_ROOT / "pi" / "thermometer_server.py"
_W1_YES = (
    "70 01 4b 46 7f ff 10 10 e1 : crc=e1 YES\n"
    "70 01 4b 46 7f ff 10 10 e1 t=23000\n"
)
_SERIAL = "28-0b2574ff5d82"


def _load_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


protocol = _load_file("thermometer_protocol_under_test", _PROTOCOL_PATH)
server = _load_file("thermometer_server_under_test", _SERVER_PATH)


class TestThermometerProtocol(TestCase):
    def test_verified_w1_sample_is_23_degrees(self):
        temperature = server.reading_from_w1_text(_W1_YES)
        self.assertEqual(temperature, Decimal("23.000"))
        line = server.format_line(_SERIAL, temperature)
        self.assertEqual(line, "28-0b2574ff5d82 23.000\r\n")

        reading = protocol.parse_line(line)
        payload = protocol.reading_payload(reading)
        self.assertEqual(reading.temperature_status, "ok")
        self.assertEqual(reading.sensor_serial, _SERIAL)
        self.assertEqual(reading.temperature, Decimal("23.000"))
        self.assertEqual(payload["status"], "success")
        self.assertEqual(payload["result"], 23)
        self.assertIsInstance(payload["result"], int)
        self.assertEqual(payload["unit"], "C")
        self.assertEqual(payload["sensor_serial"], _SERIAL)

    def test_fractional_celsius_stays_fractional(self):
        reading = protocol.parse_line("28-0b2574ff5d82 23.125")
        payload = protocol.reading_payload(reading)
        self.assertEqual(reading.temperature, Decimal("23.125"))
        self.assertEqual(payload["result"], 23.125)
        self.assertIsInstance(payload["result"], float)

    def test_negative_celsius(self):
        reading = protocol.parse_line("28-0b2574ff5d82 -12.125")
        self.assertEqual(reading.temperature, Decimal("-12.125"))
        self.assertEqual(protocol.reading_payload(reading)["result"], -12.125)

    def test_crc_failure_and_range_are_rejected_by_the_host(self):
        failed = _W1_YES.replace("YES", "NO")
        self.assertIsNone(server.reading_from_w1_text(failed))
        self.assertIsNone(server.reading_from_w1_text("crc=e1 YES\nt=200000\n"))
        self.assertIsNone(server.reading_from_w1_text("crc=e1 YES\nno temperature\n"))

    def test_invalid_lines(self):
        for line in ("", "ERR", "HELLO", "28-0b2574ff5d82", "28-0b2574ff5d82 hot", "zz-0b2574ff5d82 23"):
            with self.subTest(line=line):
                reading = protocol.parse_line(line)
                payload = protocol.reading_payload(reading)
                self.assertEqual(reading.temperature_status, "invalid")
                self.assertIsNone(reading.temperature)
                self.assertEqual(payload["status"], "error")
                self.assertEqual(payload["result"], 0)

    def test_outside_probe_range_is_invalid(self):
        reading = protocol.parse_line("28-0b2574ff5d82 126")
        self.assertEqual(reading.temperature_status, "invalid")
        self.assertIsNone(reading.temperature)

    def test_split_tcp_packet_is_one_line(self):
        buffer = protocol.LineBuffer()
        lines, overflow = buffer.feed(b"28-0b2574ff5d82 23.")
        self.assertFalse(overflow)
        self.assertEqual(lines, [])
        lines, overflow = buffer.feed(b"000\r\n")
        self.assertFalse(overflow)
        self.assertEqual(lines, ["28-0b2574ff5d82 23.000"])

    def test_host_answers_only_a_named_probe_when_several_are_present(self):
        readings = {
            _SERIAL: Decimal("23.000"),
            "28-aaaaaaaaaaaa": Decimal("21.500"),
        }
        self.assertEqual(server.response_for("T\r\n", readings), "ERR\r\n")
        self.assertEqual(
            server.response_for(f"T {_SERIAL}\r\n", readings),
            "28-0b2574ff5d82 23.000\r\n",
        )
        self.assertEqual(server.response_for("T 28-bbbbbbbbbbbb\r\n", readings), "ERR\r\n")
        single = {_SERIAL: Decimal("23.000")}
        self.assertEqual(server.response_for("T\r\n", single), "28-0b2574ff5d82 23.000\r\n")

    def test_list_returns_serials_without_using_the_temperature(self):
        self.assertEqual(
            server.response_for("L\r\n", {}, ["28-bbbbbbbbbbbb", _SERIAL.upper()]),
            "28-0b2574ff5d82 28-bbbbbbbbbbbb\r\n",
        )
        self.assertEqual(server.response_for("L\r\n", {}, []), "NONE\r\n")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "28-aaaaaaaaaaaa").mkdir()
            (root / "w1_bus_master1").mkdir()
            self.assertEqual(server.list_serials(root), ["28-aaaaaaaaaaaa"])

    def test_cached_reply_is_immediate_after_one_empty_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            probe = root / "28-aaaaaaaaaaaa"
            probe.mkdir()
            (probe / "w1_slave").write_text(_W1_YES, encoding="ascii")
            cache = server.ProbeCache()
            self.assertEqual(cache.reply("L\r\n"), "NONE\r\n")
            cache.sample(root)
            self.assertEqual(cache.reply("L\r\n"), "28-aaaaaaaaaaaa\r\n")
            self.assertEqual(
                cache.reply("T 28-aaaaaaaaaaaa\r\n"),
                "28-aaaaaaaaaaaa 23.000\r\n",
            )

    def test_journal_body_keeps_three_decimal_places(self):
        body = server.journal_body(_SERIAL.upper(), Decimal("23"))
        self.assertEqual(body, {"sensor_serial": _SERIAL, "temperature": "23.000"})


class ScriptedSocket:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.sent = []
        self.closed = False

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, size):
        if self.closed:
            raise OSError("closed")
        if not self.chunks:
            raise TimeoutError("timed out")
        item = self.chunks.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def settimeout(self, timeout):
        return None

    def setsockopt(self, level, option, value):
        return None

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


class TestThermometerDriver(TestCase):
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
            b"28-0b2574ff5d82 23.000\r\n",
            b"28-0b2574ff5d82 23.000\r\n",
        ]]
        driver = self._driver()
        first = driver._request_temperature()
        second = driver._request_temperature()

        self.assertEqual(len(self.created), 1)
        address, timeout, sock = self.created[0]
        self.assertEqual(address, ("10.1.2.3", 8071))
        self.assertEqual(timeout, 1)
        self.assertEqual(sock.sent, [b"T 28-0b2574ff5d82\r\n", b"T 28-0b2574ff5d82\r\n"])
        self.assertFalse(sock.closed)
        self.assertIs(driver._socket, sock)
        self.assertEqual(protocol.reading_payload(first)["result"], 23)
        self.assertEqual(second.temperature, Decimal("23.000"))
        self.assertNotIn("192.168.178.38", _DRIVER_PATH.read_text())

    def test_split_tcp_packet_is_one_reading(self):
        self.scripts = [[b"28-0b2574ff5d82 23.", b"000\r\n"]]
        reading = self._driver()._request_temperature()
        self.assertEqual(protocol.reading_payload(reading)["result"], 23)
        self.assertEqual(len(self.created), 1)

    def test_timeout_closes_the_socket_and_the_next_read_reconnects(self):
        self.scripts = [
            [TimeoutError("timed out")],
            [b"28-0b2574ff5d82 21.250\r\n"],
        ]
        driver = self._driver()
        with self.assertRaises(TimeoutError):
            driver._request_temperature()
        self.assertTrue(self.created[0][2].closed)
        self.assertIsNone(driver._socket)

        reading = driver._request_temperature()
        self.assertEqual(len(self.created), 2)
        self.assertEqual(protocol.reading_payload(reading)["result"], 21.25)
        self.assertFalse(self.created[1][2].closed)
        self.assertIs(driver._socket, self.created[1][2])

    def test_select_timeout_closes_the_socket_before_recv(self):
        self.scripts = [[b"28-0b2574ff5d82 23.000\r\n"]]
        driver = self._driver()
        driver_module = self.modules["driver"]

        def nothing_readable(read_list, write_list, error_list, timeout=None):
            return [], [], []

        original = driver_module.select.select
        driver_module.select.select = nothing_readable
        try:
            with self.assertRaises(TimeoutError):
                driver._request_temperature()
        finally:
            driver_module.select.select = original
        self.assertTrue(self.created[0][2].closed)
        self.assertEqual(self.created[0][2].chunks, [b"28-0b2574ff5d82 23.000\r\n"])

    def test_changed_readings_are_published_and_duplicates_are_not(self):
        self.scripts = [[
            b"28-0b2574ff5d82 23.000\r\n",
            b"28-0b2574ff5d82 23.000\r\n",
            b"28-0b2574ff5d82 23.125\r\n",
        ]]
        driver = self._driver()
        published = []

        class RecordingDict(dict):
            def update(self, payload):
                published.append(payload["result"])
                super().update(payload)

        driver.data = RecordingDict(driver.data)
        for _ in range(3):
            driver._publish_reading(driver._request_temperature())
        self.assertEqual(published, [23, 23.125])
        self.assertEqual(driver.data["sensor_serial"], _SERIAL)
        self.assertEqual(len(self.created), 1)

    def test_read_once_returns_celsius_and_failure_reports_no_connection(self):
        self.scripts = [[
            b"28-0b2574ff5d82 23.000\r\n",
            b"28-0b2574ff5d82 23.000\r\n",
        ]]
        driver = self._driver()
        self.assertEqual(driver._read_once({}), 23)
        self.assertEqual(driver._read_once({"detailed_response": True}), {
            "temperature": 23,
            "sensor_serial": _SERIAL,
            "unit": "C",
            "temperature_status": "ok",
        })
        with self.assertLogs(
            "odoo.addons.iot_drivers.iot_handlers.drivers.thermometer_driver",
            level="WARNING",
        ):
            self.assertEqual(driver._read_once({}), 0)
        self.assertEqual(driver.data["temperature_status"], "no_connection")
        self.assertTrue(self.created[0][2].closed)

    def test_error_line_is_not_a_disconnect(self):
        self.scripts = [[b"ERR\r\n"]]
        driver = self._driver()
        with self.assertLogs(
            "odoo.addons.iot_drivers.iot_handlers.drivers.thermometer_driver",
            level="WARNING",
        ):
            self.assertEqual(driver._read_once({}), 0)
        self.assertEqual(driver.data["temperature_status"], "invalid")
        self.assertFalse(self.created[0][2].closed)

    def test_reader_thread_stops_and_closes_its_socket(self):
        driver = self._driver()
        self.driver = driver

        def connect(address, timeout=None):
            sock = HoldingSocket([b"28-0b2574ff5d82 23.000\r\n"])
            self.created.append((address, timeout, sock))
            return sock

        self.modules["driver"].socket.create_connection = connect
        driver.start()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and driver.data.get("result") != 23:
            time.sleep(0.01)
        self.assertEqual(driver.data.get("result"), 23)
        driver.disconnect()
        driver.join(timeout=2)
        self.assertFalse(driver.is_alive())
        self.assertTrue(self.created[0][2].closed)
        self.assertIsNone(driver._socket)

    def test_journal_stores_one_reading_per_five_minutes(self):
        journal = self.modules["journal"]
        calls = []

        def post(payload):
            calls.append(payload["result"])
            return True

        payload = {"status": "success", "result": 23, "sensor_serial": _SERIAL}
        last = journal.store_reading(payload, post, now=120, last_minute=None)
        last = journal.store_reading(payload, post, now=200, last_minute=last)
        last = journal.store_reading(payload, post, now=300, last_minute=last)
        self.assertEqual(calls, [23, 23])
        self.assertEqual(last, 1)

    def test_journal_retries_the_same_minute_after_a_failed_post(self):
        journal = self.modules["journal"]
        calls = []

        def post(payload):
            calls.append(payload["result"])
            return len(calls) == 2

        payload = {"status": "success", "result": 23, "sensor_serial": _SERIAL}
        last = journal.store_reading(payload, post, now=120, last_minute=None)
        self.assertIsNone(last)
        last = journal.store_reading(payload, post, now=121, last_minute=last)
        self.assertEqual(last, 0)
        self.assertEqual(len(calls), 2)

    def test_journal_ignores_a_failed_reading(self):
        journal = self.modules["journal"]

        def post(payload):
            raise AssertionError(payload)

        payload = {"status": "error", "result": 0, "sensor_serial": ""}
        self.assertIsNone(journal.store_reading(payload, post, now=120, last_minute=None))

    def test_connection_failure_retries_without_dropping_the_probe(self):
        driver = self._driver()
        self.assertTrue(driver.reachable)
        with self.assertLogs(
            "odoo.addons.iot_drivers.iot_handlers.drivers.thermometer_driver",
            level="WARNING",
        ):
            driver._handle_connection_failure(OSError("network unreachable"))
        self.assertTrue(driver.reachable)
        self.assertFalse(driver._stopped.is_set())
        self.assertIsNone(driver._socket)

    def test_interface_lists_a_probe_only_when_its_host_answers(self):
        interface_module = self.modules["interface"]
        original = interface_module.HOSTS
        probes = []

        def probe(host, port, timeout=3.0):
            probes.append((host, port, timeout))
            if host == "10.0.0.8":
                return ["28-aaaaaaaaaaaa"]
            return None

        interface_module.HOSTS = (
            original[0],
            {"host": "10.0.0.8", "port": 8071, "protocol": "ds18b20"},
        )
        original_probe = interface_module.sensors_on_host
        interface_module.sensors_on_host = probe
        try:
            interface = interface_module.ThermometerInterface()
            devices = interface.get_devices()
            self.assertEqual(set(devices), {"thermometer-28-aaaaaaaaaaaa"})
            self.assertEqual(devices["thermometer-28-aaaaaaaaaaaa"]["host"], "10.0.0.8")
            self.assertEqual(
                devices["thermometer-28-aaaaaaaaaaaa"]["sensor_serial"],
                "28-aaaaaaaaaaaa",
            )
            devices["thermometer-28-aaaaaaaaaaaa"]["host"] = "changed"
            self.assertEqual(set(interface.get_devices()), {"thermometer-28-aaaaaaaaaaaa"})
        finally:
            interface_module.HOSTS = original
            interface_module.sensors_on_host = original_probe
        self.assertEqual(
            [host for host, _port, _timeout in probes],
            ["192.168.178.38", "10.0.0.8", "10.0.0.8"],
        )
        self.assertEqual(original[0]["host"], "192.168.178.38")
        self.assertNotIn("sensor_serial", original[0])
        self.assertEqual(_INTERFACE_PATH.read_text().count("192.168.178.38"), 1)
        driver_cls = self.modules["driver"].ThermometerDriver
        self.assertTrue(driver_cls.supported({
            "host": "192.168.178.38",
            "port": 8071,
            "protocol": "ds18b20",
        }))
        self.assertFalse(driver_cls.supported({"host": "10.0.0.8", "port": 8071}))

    def test_interface_adds_a_serial_the_host_reports_later(self):
        interface_module = self.modules["interface"]
        answers = [
            ["28-aaaaaaaaaaaa"],
            ["28-aaaaaaaaaaaa", "28-bbbbbbbbbbbb"],
        ]

        def probe(host, port, timeout=3.0):
            return answers.pop(0)

        original_probe = interface_module.sensors_on_host
        interface_module.sensors_on_host = probe
        try:
            interface = interface_module.ThermometerInterface()
            first = interface.get_devices()
            second = interface.get_devices()
        finally:
            interface_module.sensors_on_host = original_probe
        self.assertEqual(set(first), {"thermometer-28-aaaaaaaaaaaa"})
        self.assertEqual(set(second), {
            "thermometer-28-aaaaaaaaaaaa",
            "thermometer-28-bbbbbbbbbbbb",
        })
        self.assertEqual(second["thermometer-28-bbbbbbbbbbbb"]["name"], "DS18B20 bbbb")

    def test_interface_keeps_known_probes_until_three_lists_fail(self):
        interface_module = self.modules["interface"]
        answers = [
            ["28-aaaaaaaaaaaa", "28-bbbbbbbbbbbb"],
            None,
            None,
            None,
        ]

        def probe(host, port, timeout=8.0):
            return answers.pop(0)

        original_probe = interface_module.sensors_on_host
        interface_module.sensors_on_host = probe
        try:
            interface = interface_module.ThermometerInterface()
            reports = []
            for _ in range(4):
                reports.append(set(interface.get_devices()))
                interface._quiet_until.clear()
        finally:
            interface_module.sensors_on_host = original_probe
        both = {"thermometer-28-aaaaaaaaaaaa", "thermometer-28-bbbbbbbbbbbb"}
        self.assertEqual(reports, [both, both, both, set()])

    def test_interface_forgets_a_dead_driver_so_it_can_start_again(self):
        interface_module = self.modules["interface"]

        class Dead:
            def is_alive(self):
                return False

        class Alive:
            def is_alive(self):
                return True

        dead = "thermometer-28-aaaaaaaaaaaa"
        alive = "thermometer-28-bbbbbbbbbbbb"
        original = interface_module.live_devices
        interface_module.live_devices = lambda: {alive: Alive(), dead: Dead()}
        try:
            interface = interface_module.ThermometerInterface()
            interface._detected_devices = {dead, alive}
            interface._revive_dead({dead: {}, alive: {}})
        finally:
            interface_module.live_devices = original
        self.assertEqual(interface._detected_devices, {alive})

    def _driver(self):
        self.driver = self.modules["driver"].ThermometerDriver("thermometer-test", {
            "name": "DS18B20 test",
            "host": "10.1.2.3",
            "port": 8071,
            "protocol": "ds18b20",
            "sensor_serial": _SERIAL,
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
    _load_file(
        "odoo.addons.iot_drivers.iot_handlers.drivers.thermometer_protocol",
        _PROTOCOL_PATH,
    )
    journal = _load_file(
        "odoo.addons.iot_drivers.iot_handlers.drivers.thermometer_journal",
        _JOURNAL_PATH,
    )
    interface = _load_file(
        "odoo.addons.iot_drivers.iot_handlers.interfaces.thermometer_interface",
        _INTERFACE_PATH,
    )
    driver = _load_file(
        "odoo.addons.iot_drivers.iot_handlers.drivers.thermometer_driver",
        _DRIVER_PATH,
    )
    return {
        "interface": interface,
        "driver": driver,
        "journal": journal,
        "events": event_module,
    }


def _install_module(name, attributes):
    module = types.ModuleType(name)
    module.__package__ = name.rpartition(".")[0]
    for key, value in attributes.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module
