import ctypes as ct
import sys
import unittest
from threading import Event, Thread
from unittest.mock import Mock, call, patch

from backend.sys_monitor import SystemMonitor, _Adapter, _network_type, _WindowsSampler


GIB = 1024 ** 3


class SystemMonitorTests(unittest.TestCase):
    def setUp(self):
        self.clock = Mock(return_value=10.0)
        self.sampler = Mock(spec=_WindowsSampler)
        self.sampler.cpu_times.return_value = (50, 100, 50)
        self.sampler.memory.return_value = (16 * GIB, 6 * GIB)
        self.sampler.network_type.return_value = "WLAN"
        self.sampler.uptime_seconds.return_value = 12345
        self.monitor = SystemMonitor(self.sampler, clock=self.clock)

    def refresh(self):
        self.clock.return_value += 2.0
        return self.monitor.snapshot()

    def test_cpu_deltas_and_counter_reset(self):
        for times, expected in [
            ((50, 100, 50), 0.0),    # first frame
            ((80, 150, 90), 66.7),   # kernel includes idle
            ((90, 160, 90), 0.0),    # all idle
            ((90, 160, 100), 100.0), # all user
            ((90, 170, 100), 100.0), # all kernel
            ((90, 170, 100), 0.0),   # no progress
            ((120, 180, 105), 0.0),  # idle exceeds total
            ((10, 190, 110), 0.0),   # idle rollback
            ((15, 180, 150), 0.0),   # kernel rollback
            ((20, 230, 100), 0.0),   # user rollback
            ((25, 240, 110), 75.0),  # baseline reset
        ]:
            with self.subTest(times=times):
                self.sampler.cpu_times.return_value = times
                self.assertEqual(self.refresh()["cpu_percent"], expected)

    def test_memory_clamping_and_rounding(self):
        for total, available, expected in [
            (0, 0, (0.0, 0.0, 0.0)),
            (16 * GIB, 6 * GIB, (16.0, 10.0, 62.5)),
            (3 * GIB, GIB // 2, (3.0, 2.5, 83.3)),
            (4 * GIB, -1, (4.0, 4.0, 100.0)),
            (4 * GIB, 5 * GIB, (4.0, 0.0, 0.0)),
        ]:
            self.sampler.memory.return_value = total, available
            data = self.refresh()
            self.assertEqual((data["memory_total_gb"], data["memory_used_gb"],
                              data["memory_percent"]), expected)

    def test_network_flags_and_local_fallback(self):
        for connected, flags, adapter, expected in [
            (True, 2, "WLAN", "WLAN"), (True, 2, None, "LAN"),
            (True, 0, None, "Online"), (True, 0x20, "LAN", "Offline"),
            (False, 2, "LAN", "Offline"), (None, 0, None, "Offline"),
            (None, 0, "WLAN", "WLAN"), (None, 0, "LAN", "LAN"),
        ]:
            kind = _network_type(connected, flags, adapter)
            self.assertEqual(kind, expected)
            self.sampler.network_type.return_value = kind
            data = self.refresh()
            self.assertIs(data["network_online"], expected != "Offline")
            self.assertEqual(data["network_type"], expected)
        native = _WindowsSampler.__new__(_WindowsSampler)
        native._connected = Mock(side_effect=OSError)
        native._interface = Mock(return_value="WLAN")
        self.assertEqual(native._read_network(), "WLAN")
        native._interface.side_effect = OSError
        self.assertEqual(native._read_network(), "Offline")

    def test_network_worker_recovers_after_unexpected_exception(self):
        native = _WindowsSampler.__new__(_WindowsSampler)
        native._kind = "LAN"
        native._requested = Mock()
        native._requested.wait.side_effect = [True, True, False]
        native._read_network = Mock(side_effect=[RuntimeError("transient"), "WLAN"])
        with patch("backend.sys_monitor.sleep") as sleep:
            native._poll_network()
        self.assertEqual(sleep.call_args_list, [call(1.9), call(2.0), call(1.9)])
        self.assertEqual(native._kind, "WLAN")

    def test_adapter_buffer_retries_and_hard_cap(self):
        native = _WindowsSampler.__new__(_WindowsSampler)
        sizes = []

        def overflow(family, flags, reserved, buf, size):
            sizes.append(len(buf))
            size._obj.value *= 2
            return 111

        native._adapters = overflow
        self.assertIsNone(native._interface())
        self.assertEqual(sizes, [kb * 1024 for kb in (15, 30, 60, 120)])

        def oversize(family, flags, reserved, buf, size):
            size._obj.value = 256 * 1024 + 1
            return 111

        native._adapters = Mock(side_effect=oversize)
        self.assertIsNone(native._interface())
        native._adapters.assert_called_once()

    def test_interface_skips_loopback_tunnels_and_missing_macs(self):
        native = _WindowsSampler.__new__(_WindowsSampler)
        adapters = [_Adapter(kind=kind, status=1, unicast=1, address_length=length)
                    for kind, length in [(24, 6), (131, 6), (6, 0), (6, 6), (71, 6)]]
        for adapter, following in zip(adapters, adapters[1:]):
            adapter.next = ct.pointer(following)
        for i in (0, 1, 4):
            adapters[i].address[0] = 2

        def fill(family, flags, reserved, buf, size):
            ct.memmove(buf, ct.byref(adapters[0]), ct.sizeof(_Adapter))
            return 0

        native._adapters = fill
        self.assertEqual(native._interface(), "WLAN")
        adapters[-1].status = 2
        self.assertIsNone(native._interface())
        adapters[3].address[0] = 2
        self.assertEqual(native._interface(), "LAN")

    def test_two_second_ttl_and_copy_isolation(self):
        data = self.monitor.snapshot()
        data.clear()
        self.sampler.uptime_seconds.return_value = 12347
        self.clock.return_value += 1.999
        self.assertEqual(self.monitor.snapshot()["uptime_seconds"], 12345)
        self.sampler.cpu_times.assert_called_once_with()
        self.clock.return_value = 12.0
        self.assertEqual(self.monitor.snapshot()["uptime_seconds"], 12347)
        self.assertEqual(self.sampler.cpu_times.call_count, 2)

    def test_slow_refresh_does_not_block_other_readers(self):
        first = self.monitor.snapshot()
        started, release = Event(), Event()

        def sample():
            started.set()
            release.wait(3)
            return 12347

        self.sampler.uptime_seconds.side_effect = sample
        worker = Thread(target=self.refresh)
        worker.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(self.monitor.snapshot(), first)
            self.assertTrue(worker.is_alive())
        finally:
            release.set()
            worker.join(3)
        self.assertEqual(self.monitor.snapshot()["uptime_seconds"], 12347)
        self.assertEqual(self.sampler.cpu_times.call_count, 2)

    def test_partial_failure_and_recovery(self):
        self.sampler.cpu_times.side_effect = OSError
        self.sampler.memory.side_effect = RuntimeError
        self.sampler.network_type.side_effect = OSError
        self.sampler.uptime_seconds.side_effect = RuntimeError
        self.assertEqual(self.monitor.snapshot(), dict(
            cpu_percent=0.0, memory_percent=0.0, memory_used_gb=0.0, memory_total_gb=0.0,
            network_online=False, network_type="Offline", uptime_seconds=0))
        self.sampler.memory.side_effect = None
        self.assertEqual(self.refresh()["memory_percent"], 62.5)
        self.sampler.memory.side_effect = OSError
        self.sampler.uptime_seconds.side_effect = None
        data = self.refresh()
        self.assertEqual(data["memory_total_gb"], 16.0)
        self.assertEqual(data["uptime_seconds"], 12345)

    @unittest.skipUnless(sys.platform == "win32", "Windows counters")
    def test_native_snapshot(self):
        data = SystemMonitor().snapshot()
        for key in ("cpu_percent", "memory_percent", "memory_total_gb", "memory_used_gb"):
            self.assertIsInstance(data[key], float)
            self.assertEqual(data[key], round(data[key], 1))
            self.assertGreaterEqual(data[key], 0.0)
        self.assertLessEqual(data["cpu_percent"], 100.0)
        self.assertLessEqual(data["memory_percent"], 100.0)
        self.assertGreater(data["memory_total_gb"], 0)
        self.assertLessEqual(data["memory_used_gb"], data["memory_total_gb"])
        self.assertIsInstance(data["uptime_seconds"], int)
        self.assertGreater(data["uptime_seconds"], 0)
        self.assertIn(data["network_type"], {"Offline", "Online", "WLAN", "LAN"})
        self.assertIs(data["network_online"], data["network_type"] != "Offline")
