import ctypes
import json
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend import touch_serial as serial
from backend.config import ConfigManager, DEFAULT_CONFIG


def packet(mask, offset=0):
    return b"(" + bytes(offset + ((mask >> shift) & 31) for shift in range(0, 35, 5)) + b")"


class FrameTests(unittest.TestCase):
    def test_corruption_does_not_become_a_press(self):
        buf = bytearray(b"(1234567)" + b"(" + bytes([0xff]) * 7 + b")" + packet(2, 0x40))
        self.assertEqual(serial.parse_touch_frames(buf), [2])
        self.assertFalse(buf)

    def test_each_zone_in_both_encodings(self):
        zones = tuple(f"{group}{i}" for group in "ABCDE"
                      for i in range(1, 3 if group == "C" else 9))
        self.assertEqual(serial.TOUCH_ZONES, zones)
        for offset in (0, 0x40):
            for bit, name in enumerate(zones):
                with self.subTest(offset=offset, zone=name):
                    buf = bytearray(packet(1 << bit, offset))
                    self.assertEqual(serial.parse_touch_frames(buf), [1 << bit])
                    self.assertEqual(serial.mask_to_zones(1 << bit), [name])
                    self.assertFalse(buf)
            buf = bytearray(packet(1 << 34, offset) + packet((1 << 35) - 1, offset))
            self.assertEqual(serial.parse_touch_frames(buf), [0, (1 << 34) - 1])
        self.assertEqual(serial.mask_to_zones((1 << 35) - 1), list(zones))

    def test_noise_bad_terminator_split_and_multiple_frames(self):
        first = packet(1 | (1 << 33))
        second = packet(1 << 16, 0x40)
        for split in range(1, 9):
            buf = bytearray(b"junk)(1234567!garbage" + first[:split])
            self.assertEqual(serial.parse_touch_frames(buf), [])
            self.assertEqual(buf, first[:split])
            buf.extend(first[split:] + b"xx(" + second + packet(0) + b"junk")
            self.assertEqual(serial.parse_touch_frames(buf), [1 | (1 << 33), 1 << 16, 0])
            self.assertEqual(buf, b"")
        buf = bytearray(b"noise")
        self.assertEqual(serial.parse_touch_frames(buf), [])
        self.assertFalse(buf)


class TransportTests(unittest.TestCase):
    @patch("backend.touch_serial._kernel32")
    def test_reject_non_serial_devices(self, kernel):
        for port in ("NUL", "COM0", "COM1:foo", "COM1\0"):
            with self.assertRaises(ValueError):
                serial.Win32SerialTransport(port, 9600).open()
        kernel.assert_not_called()

    def test_registry_sort_deduplicate_and_errors(self):
        registry = MagicMock()
        registry.QueryInfoKey.return_value = (0, 4, 0)
        registry.EnumValue.side_effect = [("device", port, 1)
                                          for port in ("COM21", "COM3", "COM1", "com3")]
        with patch.dict(sys.modules, winreg=registry), patch.object(sys, "platform", "win32"):
            self.assertEqual(serial.list_serial_ports(), ["COM1", "COM3", "COM21"])
            registry.OpenKey.side_effect = OSError("missing")
            self.assertEqual(serial.list_serial_ports(), [])
        with patch.object(sys, "platform", "linux"):
            self.assertEqual(serial.list_serial_ports(), [])

    @patch("backend.touch_serial._kernel32")
    def test_exclusive_binary_port_and_short_timeouts(self, kernel32):
        api = kernel32.return_value
        handle = api.CreateFileW.return_value = 0x100000001
        port = serial.Win32SerialTransport("COM21", 115200)
        port.open()
        self.addCleanup(port.close)
        api.CreateFileW.assert_called_once_with(r"\\.\COM21", 0xC0000000, 0, None, 3, 0, None)
        state = api.SetCommState.call_args.args[1]._obj
        self.assertEqual((ctypes.sizeof(state), state.DCBlength, state.BaudRate), (28, 28, 115200))
        self.assertEqual((state.ByteSize, state.Parity, state.StopBits), (8, 0, 0))
        self.assertEqual((state.fBinary, state.fDtrControl, state.fRtsControl), (1, 1, 1))
        self.assertEqual(int.from_bytes(bytes(state)[8:12], "little"), 0x1011)
        timeouts = api.SetCommTimeouts.call_args.args[1]._obj
        self.assertEqual(ctypes.sizeof(timeouts), 20)
        self.assertEqual([getattr(timeouts, k) for k, _ in timeouts._fields_], [10, 0, 40, 0, 100])
        port.purge()
        api.PurgeComm.assert_called_once_with(handle, 12)

        def read(_, buf, size, count, overlapped):
            buf[:3] = b"A\x00B"
            count._obj.value = 3
            return True

        api.ReadFile.side_effect = read
        self.assertEqual(port.read(10), b"A\x00B")
        with self.assertRaises(TimeoutError):
            port.write(b"partial write")
        port.close()
        port.close()
        self.assertFalse(port.is_open)
        api.CloseHandle.assert_called_once_with(handle)

    @patch("backend.touch_serial._kernel32")
    def test_open_failure_releases_handle(self, kernel32):
        api = kernel32.return_value
        api.CreateFileW.return_value = 42
        api.SetCommTimeouts.side_effect = OSError("configuration failed")
        port = serial.Win32SerialTransport("COM3", 9600)
        with self.assertRaises(OSError):
            port.open()
        self.assertFalse(port.is_open)
        self.assertTrue(port.close_confirmed)
        api.CloseHandle.assert_called_once_with(42)


class FakeTransport:
    def __init__(self, port="COM3", baudrate=9600):
        self.settings = (port, baudrate)
        self.is_open = False
        self.calls = []
        self.incoming = queue.Queue()
        self.reading = threading.Event()
        self.processed = None
        self.closed_at = None

    def open(self):
        self.is_open = True
        self.calls.append("open")

    def purge(self):
        self.calls.append("purge")

    def write(self, data):
        self.calls.append(data)

    def read(self, size):
        self.reading.set()
        # Acknowledge the previous chunk only once all callbacks have run.
        if self.processed is not None:
            self.processed.set()
            self.processed = None
        try:
            data, self.processed = self.incoming.get(timeout=0.01)
            return data
        except queue.Empty:
            return b""

    def feed(self, data):
        done = threading.Event()
        self.incoming.put((data, done))
        if not done.wait(1):
            raise AssertionError("worker did not process the chunk")

    def close(self):
        self.calls.append("close")
        self.is_open = False
        # Python 3.12 on Windows: use QPC, not coarse GetTickCount64.
        self.closed_at = time.perf_counter()


class ListenerTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.emit = True
        self.events = []
        self.ports = queue.Queue()

    def factory(self, port, baudrate):
        transport = FakeTransport(port, baudrate)
        self.ports.put(transport)
        return transport

    def start(self, config=None, factory=None, settle=0.0, *, baseline_first_frame=False):
        self.listener = serial.TouchSerialListener(
            transport_factory=factory or self.factory, settle_delay=settle,
            retry_interval=0.02, clock=lambda: self.now, baseline_first_frame=baseline_first_frame)
        self.addCleanup(self.listener.stop)
        self.listener.start(config or {}, lambda: self.emit, self.events.append)

    def next_port(self):
        port = self.ports.get(timeout=1)
        self.assertTrue(port.reading.wait(1))
        return port

    def test_handshake_release_settle_and_resume(self):
        self.start(settle=0.06)
        port = self.next_port()
        handshake = ["open", "purge", b"{HALT}", b"{RSET}", b"{STAT}"]
        self.assertEqual(port.calls, handshake)
        port.feed(packet(1))
        self.assertTrue(self.listener.release_sync(reason="game launch"))
        returned = time.perf_counter()
        self.assertEqual(port.calls, handshake + [b"{HALT}", "close"])
        self.assertFalse(port.is_open)
        self.assertGreaterEqual(returned - port.closed_at, 0.059)
        self.assertEqual(self.listener.get_status(), {
            "enabled": True, "port": "COM3", "baudrate": 9600, "connected": False,
            "released": True, "release_reason": "game launch", "last_error": "",
            "active_zones": [],
        })
        self.listener.reload({"port": "COM9"})
        with self.assertRaises(queue.Empty):
            self.ports.get(timeout=0.08)
        self.listener.resume()
        second = self.next_port()
        self.assertEqual(second.settings, ("COM9", 9600))
        self.assertEqual(second.calls, handshake)
        self.assertEqual(self.listener.get_status()["release_reason"], "")
        second.feed(packet(1))
        self.assertEqual(len(self.events), 2)
        self.listener.stop()
        self.assertFalse(second.is_open)

    def test_same_port_reopen_baselines_first_complete_frame_only(self):
        self.start()
        self.next_port().feed(packet(1))
        self.assertEqual(self.events.pop()["pressed"], ["A1"])
        self.assertTrue(self.listener.release_sync(reason="game launch"))
        self.listener.resume()
        port = self.next_port()
        held = packet(1 | (1 << 33))
        port.feed(b"noise" + held[:4])
        port.feed(b"")
        port.feed(held[4:] + held)
        self.assertEqual(self.events, [])
        self.assertEqual(self.listener.get_status()["active_zones"], ["A1", "E8"])
        port.feed(packet(1))
        self.assertEqual(self.events.pop()["released"], ["E8"])
        self.now += 0.04
        port.feed(held)
        self.assertEqual(self.events.pop()["pressed"], ["E8"])

    def test_launcher_baseline_on_first_open_and_timeout_recovery(self):
        self.start(baseline_first_frame=True)
        first = self.next_port()
        first.feed(packet(1) + packet(3))
        self.assertEqual(self.events.pop()["pressed"], ["A2"])
        self.now += 6
        recovered = self.next_port()
        recovered.feed(packet(3))
        self.assertEqual(self.events, [])
        self.assertEqual(self.listener.get_status()["active_zones"], ["A1", "A2"])

    def test_fragment_expiry_and_silent_device_reconnect(self):
        self.start()
        port = self.next_port()
        port.feed(packet(1)[:4])
        self.now += 0.5
        port.feed(packet(1)[4:])
        self.assertEqual(self.events, [])
        self.now += 6
        second = self.next_port()
        self.assertFalse(port.is_open)
        second.feed(packet(2))
        self.assertEqual(self.events[0]["pressed"], ["A2"])

    def test_purge_failure_closes_without_read_and_retries(self):
        bad, good = FakeTransport(), FakeTransport()
        bad.purge = MagicMock(side_effect=OSError("purge failed"))
        ports = iter((bad, good))
        self.start(factory=lambda *_: next(ports))
        self.assertTrue(good.reading.wait(1))
        self.assertFalse(bad.is_open or bad.reading.is_set())

    def test_timeout_during_open_and_close_never_reports_success(self):
        port = FakeTransport()
        opening, closing = threading.Event(), threading.Event()
        allow_open, allow_close = threading.Event(), threading.Event()

        def slow_open():
            opening.set()
            allow_open.wait(2)
            FakeTransport.open(port)

        def slow_close():
            closing.set()
            allow_close.wait(2)
            FakeTransport.close(port)

        port.open, port.close = slow_open, slow_close
        self.start(factory=lambda *_: port)
        self.addCleanup(allow_close.set)
        self.addCleanup(allow_open.set)
        self.assertTrue(opening.wait(1))
        self.assertFalse(self.listener.release_sync(timeout=0.01))
        self.assertFalse(self.listener.get_status()["released"])
        allow_open.set()
        self.assertTrue(closing.wait(1))
        self.assertFalse(self.listener.release_sync(timeout=0.01))
        self.assertTrue(port.is_open)
        allow_close.set()
        self.assertTrue(self.listener.release_sync())
        self.assertEqual(port.calls, ["open", b"{HALT}", "close"])

    def test_stalled_shutdown_retains_worker_without_blocking_reload(self):
        self.start()
        port = self.next_port()
        unblock = threading.Event()
        self.addCleanup(unblock.set)
        def close():
            unblock.wait(2)
            FakeTransport.close(port)
        port.close = close
        self.assertFalse(self.listener.stop(timeout=0.03))
        self.assertTrue(self.listener._thread.is_alive())
        self.assertFalse(self.listener.get_status()["released"])
        self.listener.reload({"enabled": False})
        self.assertTrue(port.is_open)
        unblock.set()
        self.assertTrue(self.listener.stop())
        self.assertIsNone(self.listener._thread)
        self.assertFalse(port.is_open)

    def test_timeout_while_disconnected_but_still_settling(self):
        settling, finish = threading.Event(), threading.Event()

        def settle(delay):
            settling.set()
            finish.wait(2)

        with patch.object(serial.time, "sleep", side_effect=settle) as sleep:
            self.start(settle=0.12)
            port = self.next_port()
            try:
                self.assertFalse(self.listener.release_sync(timeout=0))
                self.assertTrue(settling.wait(1))
                self.assertFalse(port.is_open)
                self.assertFalse(self.listener.get_status()["connected"])
                self.assertFalse(self.listener.release_sync(timeout=0.01))
                sleep.assert_called_once_with(0.12)
            finally:
                finish.set()
            self.assertTrue(self.listener.release_sync())

    def test_failed_halt_still_closes_but_rejects_handoff(self):
        self.start()
        port = self.next_port()
        port.write = MagicMock(side_effect=OSError("write failed"))
        self.assertFalse(self.listener.release_sync())
        port.write.assert_called_once_with(b"{HALT}")
        self.assertFalse(self.listener.get_status()["released"])
        self.assertFalse(port.is_open)
        self.assertEqual(self.listener.get_status()["last_error"], "write failed")
        self.listener.resume()
        self.next_port()
        self.assertTrue(self.listener.release_sync())

    def test_unconfirmed_close_prevents_handoff_and_second_open(self):
        self.start()
        port = self.next_port()
        port.close = MagicMock()  # Broken transport: still holds the port after close().
        self.assertFalse(self.listener.release_sync())
        port.close.assert_called_once_with()
        self.assertTrue(self.listener.get_status()["connected"])
        self.listener.resume()
        with self.assertRaises(queue.Empty):
            self.ports.get(timeout=0.06)

    @patch("backend.touch_serial._kernel32")
    def test_failed_setup_and_failed_rollback_do_not_authorize_handoff(self, kernel32):
        api = kernel32.return_value
        api.CreateFileW.return_value = 42
        api.SetCommState.side_effect = OSError("configuration failed")
        attempted = threading.Event()

        def fail_close(handle):
            attempted.set()
            raise OSError("close failed")

        api.CloseHandle.side_effect = fail_close
        port = serial.Win32SerialTransport("COM3", 9600)
        self.start(factory=lambda *_: port)
        self.assertTrue(attempted.wait(1))
        self.assertFalse(self.listener.release_sync())
        self.assertFalse(port.is_open)
        self.assertFalse(port.close_confirmed)
        api.CloseHandle.assert_called_once_with(42)

    def test_debounce_and_independent_edges(self):
        self.start()
        port = self.next_port()
        data = packet(1, 0x40)
        port.feed(data[:4])
        port.feed(data[4:] + data)
        self.now = 0.010
        port.feed(packet(0) + packet(1) + packet(2))
        self.assertEqual(self.listener.get_status()["active_zones"], ["A1", "A2"])
        self.now = 0.040
        port.feed(packet(2) + packet(3))
        self.now = 0.050
        port.feed(packet(2) + packet(0))
        self.assertEqual(self.events, [
            {"type": "touch_event", "pressed": ["A1"], "released": [], "active": ["A1"]},
            {"type": "touch_event", "pressed": ["A2"], "released": [], "active": ["A1", "A2"]},
            {"type": "touch_event", "pressed": [], "released": ["A1"], "active": ["A2"]},
            {"type": "touch_event", "pressed": [], "released": ["A2"], "active": []},
        ])

    def test_gating_discards_state_and_incomplete_packets(self):
        self.start()
        port = self.next_port()
        port.feed(packet(1))
        self.emit = False
        port.feed(packet(2) + packet(4)[:5])
        self.assertEqual(self.listener.get_status()["active_zones"], [])
        self.emit = True
        port.feed(packet(4)[5:] + packet(0) + packet(1))
        self.assertEqual(len(self.events), 2)
        self.assertEqual(self.events[0], self.events[1])

    def test_reload_baud_disable_blank_port_and_handshake_flags(self):
        self.start({"touch_sensor": {"send_stat_on_open": False}})
        first = self.next_port()
        first.feed(packet(3))
        self.listener.reload({"baudrate": 19200, "send_halt_on_close": False})
        self.assertEqual(first.calls, ["open", "purge", "close"])
        self.assertEqual(self.listener.get_status()["active_zones"], [])
        second = self.next_port()
        self.assertEqual(second.settings, ("COM3", 19200))
        self.listener.reload({"enabled": False})
        self.assertFalse(second.is_open)
        self.listener.reload({"enabled": True, "port": ""})
        with self.assertRaises(queue.Empty):
            self.ports.get(timeout=0.06)
        self.assertTrue(self.listener.release_sync(timeout=0))

    def test_retry_open_and_continue_after_failed_handshake_write(self):
        port = FakeTransport()
        attempts = []

        def factory(*_):
            attempts.append(True)
            if len(attempts) == 1:
                raise OSError("busy")
            return port

        def write(command):
            port.calls.append(command)
            if command == b"{RSET}":
                raise OSError("unsupported")

        port.write = write
        self.start(factory=factory)
        self.assertTrue(port.reading.wait(1))
        self.assertEqual(len(attempts), 2)
        self.assertEqual(port.calls[-1], b"{STAT}")
        port.feed(packet(1 << 33))
        self.assertEqual(self.events[0]["active"], ["E8"])


class SensorConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.json"
        self.manager = ConfigManager(self.path)

    def test_legacy_and_partial_configs_merge(self):
        self.path.write_text(json.dumps({"monitor_index": 2}), encoding="utf-8")
        loaded = self.manager.load()
        self.assertEqual(loaded["monitor_index"], 2)
        self.assertEqual(loaded["touch_sensor"], {
            "enabled": True, "port": "COM3", "baudrate": 9600,
            "send_stat_on_open": True, "send_halt_on_close": True,
        })
        self.manager.update({"touch_sensor": {"enabled": False}})
        self.assertEqual(self.manager.load()["touch_sensor"],
                         dict(DEFAULT_CONFIG["touch_sensor"], enabled=False))

    def test_validation_and_atomicity(self):
        for port, rate in (("", 1200), ("com1", 9600), ("CoM999", 4_000_000)):
            saved = self.manager.save({"touch_sensor": {"port": port, "baudrate": rate}})
            self.assertEqual(saved["touch_sensor"]["port"], port.upper())
            self.assertEqual(saved["touch_sensor"]["baudrate"], rate)
        original = self.path.read_bytes()
        for field, values in {
            "port": [None, 3, "COM", "COM0", "COM01", "COM1000", "COM1\n", " COM3", "ttyS0"],
            "baudrate": [True, 1199, 4_000_001, 9600.0, "9600"],
            "enabled": [1], "send_stat_on_open": [None], "send_halt_on_close": ["false"],
        }.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.manager.update({"touch_sensor": {field: value}})
        self.assertEqual(self.path.read_bytes(), original)
