"""Byte-level fixtures, mocked kernel calls and real HID worker lifecycles."""

import ctypes as c
import time
import unittest
from dataclasses import replace
from queue import Queue
from threading import Event, Thread
from unittest.mock import Mock, call, patch

from backend import hid_input as hid
from backend.touch_serial import TOUCH_ZONES, mask_to_zones


def device(vid, pid, suffix="", container=""):
    return hid.identify_device(f"HID#VID_{vid:04X}&PID_{pid:04X}{suffix}", container)


def io4(size=64, bank=0, bit=None, select=False):
    report = bytearray(size)
    for b in (0, 1):
        word = 0xF80D  # no ring or Select presses
        if b == bank:
            if bit is not None:
                word &= ~(1 << bit)
            if select:
                word |= 2 if b == 0 else 16
        pos = size - 35 + 2 * b
        report[pos:pos + 2] = word.to_bytes(2, "little")
    return bytes(report)


class ProtocolTests(unittest.TestCase):
    def test_sega_io4_banks_polarity_and_offsets(self):
        self.assertEqual(device(0x0ca3, 0x21).profile, "sega_io4")
        for size in (63, 64):
            for bank in (0, 1):
                for index, bit in enumerate((2, 3, 0, 15, 14, 13, 12, 11)):
                    report = io4(size, bank, bit, True)
                    self.assertEqual(hid.decode_sega_io4(report, bank), hid.HIDFrame(1 << index, True))
                    self.assertEqual(hid.decode_sega_io4(report, 1-bank), hid.HIDFrame(0, False))
                self.assertEqual(hid.decode_sega_io4(io4(size), bank), hid.HIDFrame(0, False))
                self.assertEqual(hid.decode_sega_io4(bytes(size), bank), hid.HIDFrame(255, False))

    def test_maimoller_each_zone_and_system_bit(self):
        for prefix in (b"", b"\x01"):
            for index, zone in enumerate(TOUCH_ZONES):
                payload = bytearray(7)
                payload["ABCDE".index(zone[0])] = 1 << (int(zone[1]) - 1)
                frame = hid.decode_maimoller(prefix + payload)
                self.assertEqual(frame.touch, 1 << index)
                self.assertEqual(mask_to_zones(frame.touch), [zone])
            for i in range(8):
                frame = hid.decode_maimoller(prefix + bytes([0, 0, 252, 0, 0, 1 << i, 1 << i]))
                self.assertEqual(frame, hid.HIDFrame(1 << i, i == 3, 0, (1 << i) & 15))
            frame = hid.decode_maimoller(prefix + b"\xff" * 7)
            self.assertEqual(mask_to_zones(frame.touch), list(TOUCH_ZONES))
            self.assertEqual((frame.system, frame.buttons, frame.select), (15, 255, True))

    def test_adx_variants_and_alignment(self):
        for vid, pid, player in ((0x2E3C, 0x5750, 1), (0x2E3C, 0x5767, 1),
                                 (0x2E4C, 0x5750, 2), (0x2E3C, 0x5768, 2)):
            d = device(vid, pid)
            self.assertEqual((d.profile, d.player), ("adx_hid", player))
            for size, offset in ((10, 0), (13, 0), (14, 1), (15, 1), (14, 0)):
                for i, pos in enumerate((4, 3, 2, 1, 8, 7, 6, 5, 9)):
                    report = bytearray(size)
                    if size == 15:
                        report[0] = 7
                    report[pos + offset] = 0x80
                    opts = {"has_report_id": False} if (size, offset) == (14, 0) else {}
                    self.assertEqual(hid.decode_adx_hid(report, **opts),
                                     hid.HIDFrame((1 << i) & 255, i == 8))

    def test_npro_both_players_and_alignment(self):
        for pid, player in ((0x5751, 1), (0x5752, 2)):
            d = device(0x2e3c, pid)
            self.assertEqual((d.profile, d.player), ("npro_dx", player))
            for size in (8, 9):
                for i in range(8):
                    report = bytes(size - 2) + bytes([1 << i, 254])
                    self.assertEqual(hid.decode_npro_dx(report), hid.HIDFrame(1 << i, False))
                    self.assertEqual(hid.decode_npro_dx(report[:-1] + b"\x01"), hid.HIDFrame(1 << i, True))

    def test_npro_all_zones_and_trailing_padding(self):
        for i, name in enumerate(TOUCH_ZONES):
            raw = ((1 << i) | (0x3fff << 34)).to_bytes(6, "little") + b"\x80\x01"
            for report in (raw, b"\0" + raw):
                frame = hid.decode_npro_dx(report)
                self.assertEqual(frame, hid.HIDFrame(128, True, 1 << i))
                self.assertEqual(mask_to_zones(frame.touch), [name])
        self.assertEqual(hid.decode_npro_dx(b"\x01" + bytes(5) + b"\x10\x00\xff"),
                         hid.HIDFrame(16, False, 1))

    def test_malformed_reports_and_other_devices(self):
        self.assertIsNone(device(0x0CA3, 0x22))
        for decoder, n in ((hid.decode_sega_io4, 63), (hid.decode_maimoller, 7),
                           (hid.decode_adx_hid, 10), (hid.decode_npro_dx, 8)):
            for length in range(n):
                self.assertIsNone(decoder(bytes(length)))


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.api = api = Mock()
        self.enterContext(patch.object(hid, "_api", return_value=api))
        self.error = self.enterContext(patch.object(c, "get_last_error", create=True, return_value=5))
        self.enterContext(patch.object(c, "WinError", create=True, side_effect=lambda code: OSError(code)))
        self.d = device(0x0E8F, 0x1224, "&MI_00")
        api.CreateFileW.side_effect = [hid._INVALID, 91]
        api.CreateEventW.side_effect = [92, 93]

        def attrs(handle, data):
            data._obj.vid, data._obj.pid = self.d.vid, self.d.pid
            return True

        def caps(data, ptr):
            ptr._obj.input = 8
            ptr._obj.feature = self.feature_length
            return 0x110000

        def feature(handle, buf, length):
            self.assertEqual((buf[0], length), (1, max(33, self.feature_length)))
            buf[4] = self.player
            return True

        self.player = 2
        self.feature_length = 48
        api.HidD_GetAttributes.side_effect = attrs
        api.HidP_GetCaps.side_effect = caps
        api.HidD_GetFeature.side_effect = feature
        self.t = hid.Win32HIDTransport(self.d)
        self.addCleanup(self.t.close)

    def test_access_fallback_feature_and_cleanup(self):
        self.assertEqual(self.t.open().player, 2)
        self.assertEqual(self.api.CreateFileW.call_args_list, [
            call(self.d.path, access, 3, None, 3, 0x40000000, None)
            for access in (0xC0000000, 0x80000000)])
        self.t.close()
        self.api.HidD_FreePreparsedData.assert_called_once()
        self.assertEqual(self.api.CloseHandle.call_args_list, [call(91), call(92), call(93)])

    def test_native_npro_nonzero_report_id_does_not_shift_touch_bytes(self):
        d = device(0x2e3c, 0x5752)
        decoder = hid.CabinetHIDService()._decoder(d, hid.Win32HIDTransport(d))
        packet = (1 << 33).to_bytes(6, "little") + b"\x10\x01"
        for data in (packet, b"\x00" + packet, b"\x01" + packet + bytes(7)):
            self.assertEqual(list(decoder(data)), [(0, hid.HIDFrame(16, True, 1 << 33))])

    def test_caps_failure_frees_preparsed_data_and_rejects_short_collection(self):
        self.api.HidP_GetCaps.side_effect = None
        self.api.HidP_GetCaps.return_value = -1
        with self.assertRaisesRegex(OSError, "HidP_GetCaps"):
            self.t.open()
        self.t.close()
        self.api.HidD_FreePreparsedData.assert_called_once()
        self.api.CloseHandle.assert_called_once_with(91)
        self.api.CreateFileW.side_effect = [94]
        self.api.HidP_GetCaps.return_value = 0x110000
        with self.assertRaisesRegex(OSError, "too short"):
            self.t.open()
        self.t.close()
        self.assertEqual(self.api.HidD_FreePreparsedData.call_count, 2)
        self.api.HidD_GetFeature.assert_not_called()

    def test_cancel_failure_drains_even_when_completion_wins(self):
        self.t.open()
        api = self.api
        api.ReadFile.return_value = api.CancelIoEx.return_value = False
        api.WaitForMultipleObjects.return_value = 0
        api.GetOverlappedResult.return_value = True
        self.error.side_effect = [997, 1168, 997, 5]
        self.assertIsNone(self.t.read(Event()))
        with self.assertRaises(OSError):
            self.t.read(Event())
        self.assertEqual(api.GetOverlappedResult.call_count, 2)
        self.assertTrue(api.GetOverlappedResult.call_args.args[-1])

    def test_device_detail_fixed_size_and_path_offset(self):
        api = self.api
        api.SetupDiGetClassDevsW.return_value = 123
        api.SetupDiEnumDeviceInterfaces.side_effect = [True, False]
        path = "HID#VID_2E3C&PID_5751"
        raw = c.create_unicode_buffer(path)
        self.error.side_effect = [122, 259]
        def detail(devs, iface, buf, size, required, info):
            if buf is None:
                required._obj.value = 4 + c.sizeof(raw)
                return False
            self.assertEqual(hid._DWORD.from_buffer(buf).value, 8 if c.sizeof(c.c_void_p) == 8 else 6)
            c.memmove(c.addressof(buf) + 4, raw, c.sizeof(raw))
            return True
        api.SetupDiGetDeviceInterfaceDetailW.side_effect = detail
        self.assertEqual(hid.enumerate_interfaces(api, None, hid.identify_device), [hid.identify_device(path)])
        api.SetupDiDestroyDeviceInfoList.assert_called_once_with(123)

    def test_small_feature_and_p1(self):
        self.feature_length = 7
        self.player = 0
        self.assertEqual(self.t.open().player, 1)
        self.api.HidD_GetFeature.assert_called_once()

    def test_failed_feature_still_closes(self):
        self.api.HidD_GetFeature.side_effect = None
        self.api.HidD_GetFeature.return_value = False
        with self.assertRaises(OSError):
            self.t.open()
        self.t.close()
        self.api.HidD_FreePreparsedData.assert_called_once()
        self.api.CloseHandle.assert_called_once_with(91)

    def test_cancel_pending_then_drain_before_closing_even_if_close_fails(self):
        self.t.open()
        self.error.return_value = 997
        self.api.ReadFile.return_value = False
        self.api.WaitForMultipleObjects.return_value = 0
        self.t.interrupt()
        self.api.SetEvent.assert_called_once_with(93)
        self.assertIsNone(self.t.read(Event()))
        self.api.CloseHandle.side_effect = (False, True, True)
        with self.assertRaises(OSError):
            self.t.close()
        self.assertTrue(self.api.GetOverlappedResult.call_args.args[-1])
        self.assertEqual([entry[0] for entry in self.api.method_calls[-5:]],
                         ["CancelIoEx", "GetOverlappedResult", "CloseHandle", "CloseHandle", "CloseHandle"])

    def test_read_completion_trims_buffer(self):
        self.t.open()
        self.error.return_value = 997

        def read(handle, buf, length, size, ov):
            buf.raw = b"12345678"
            return False

        def result(handle, ov, size, wait):
            size._obj.value = 7
            return True

        self.api.ReadFile.side_effect = read
        self.api.WaitForMultipleObjects.side_effect = [258, 1]
        self.api.GetOverlappedResult.side_effect = result
        self.assertEqual(self.t.read(Event()), b"1234567")
        self.api.CancelIoEx.assert_not_called()

    def test_setup_failure_frees_device_list_without_open(self):
        self.api.SetupDiGetClassDevsW.return_value = 99
        self.api.SetupDiEnumDeviceInterfaces.side_effect = OSError("enumeration")
        with patch.object(hid.sys, "platform", "win32"), self.assertRaises(OSError):
            hid.scan_supported_devices()
        self.api.SetupDiDestroyDeviceInfoList.assert_called_once_with(99)
        self.api.CreateFileW.assert_not_called()


class Port:
    def __init__(self, d):
        self.d = d
        self.reports = Queue()
        self.reading = Event()
        self.closed = Event()
        self.close_gate = Event()
        self.close_gate.set()
        self.confirmed = True
        self.is_open = False

    def open(self):
        self.is_open = True
        return self.d

    def read(self, cancel):
        self.reading.set()
        return self.reports.get(timeout=3)

    def interrupt(self):
        self.reports.put(None)

    def close(self):
        self.close_gate.wait(3)
        self.is_open = False
        self.closed_at = time.perf_counter()
        self.closed.set()
        return self.confirmed


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.io4 = device(0x0ca3, 0x21)
        self.devices = [self.io4]
        self.ports = Queue()
        self.buttons, self.touches = Queue(), Queue()
        self.service = hid.CabinetHIDService(self.factory, lambda: self.devices.copy())
        self.addCleanup(self.service.stop)

    def factory(self, d):
        port = Port(d)
        self.ports.put(port)
        return port

    def start(self, **cfg):
        settings = dict(player=0, hotplug_interval_ms=200, release_settle_ms=0)
        settings.update(cfg)
        self.service.start(settings, {key: key + "!" for key in hid.RING_KEYS},
                           lambda *args: self.buttons.put(args), lambda *args: self.touches.put(args))

    def next_port(self):
        port = self.ports.get(timeout=2)
        self.assertTrue(port.reading.wait(1))
        return port

    def test_npro_touch_rising_edges_after_baseline(self):
        self.devices = [device(0x2e3c, 0x5751)]
        self.start()
        port = self.next_port()
        for mask in (1, 1, 1 | 1 << 33, 1 << 33, 0, 1 << 16):
            port.reports.put(b"\0" + mask.to_bytes(6, "little") + bytes(2))
        self.assertEqual(self.touches.get(timeout=1), (["E8"], ["A1", "E8"]))
        self.assertEqual(self.touches.get(timeout=1), (["C1"], ["C1"]))
        self.assertTrue(self.service.release_sync("play"))
        self.assertTrue(self.touches.empty())
        self.assertTrue(self.buttons.empty())

    def test_io4_baseline_reconnect_and_resume(self):
        self.start()
        for cycle in range(3):
            port = self.next_port()
            for report in (bytes(64), bytes(64), io4(), io4(bit=3), io4(bit=3),
                           io4(bank=1, bit=11, select=True)):
                port.reports.put(report)
            self.assertEqual([self.buttons.get(timeout=1) for _ in range(3)],
                             [("e", "e!"), ("q", "q!"), ("select", "back")])
            self.assertTrue(self.buttons.empty())
            if not cycle:
                port.reports.put(None)
                self.assertTrue(port.closed.wait(1))
            else:
                self.assertTrue(self.service.release_sync("play"))
                self.assertTrue(port.closed.is_set())
                self.assertTrue(self.service.get_status()["released"])
                self.assertTrue(self.service.resume())

    def test_two_io4s_unplug_filter_and_bindings(self):
        self.devices += [replace(self.io4, path=self.io4.path + "#2"), device(0x2e3c, 0x5752)]
        self.start(player=1, profiles={"maimoller": False})
        a, b = self.next_port(), self.next_port()
        self.assertNotEqual(a.d.path, b.d.path)
        self.assertEqual(len(self.service.get_status()["connected_devices"]), 2)
        self.service.reload({}, {"w": "new"})
        for port in (a, b):
            for packet in (io4(), io4(bank=1, bit=3), io4(bit=2)):
                port.reports.put(packet)
        for _ in (a, b):
            self.assertEqual(self.buttons.get(timeout=1), ("w", "new"))
        self.devices = []
        self.assertTrue(a.closed.wait(1))
        self.assertTrue(b.closed.wait(1))
        self.assertTrue(self.ports.empty())

    def test_scan_interface_preference_and_mmlio_edges(self):
        other = device(0xe8f, 0x1224, "&mi_01", "same")
        main = device(0xe8f, 0x1224, "&MI_00", "same")
        self.devices = [other, main]
        self.assertEqual(self.service.scan_supported_devices()[0], main.describe())
        self.assertTrue(self.ports.empty())
        self.start()
        port = self.next_port()
        self.assertEqual(port.d, main)
        self.assertTrue(self.ports.empty())
        for report in (b"\xff" * 7, bytes(7), bytes([1, 0, 1, 0, 128, 255, 15]),
                       bytes([1, 0, 1, 0, 128, 255, 15]), bytes([1, 128, 0, 0, 0, 0, 0])):
            port.reports.put(report)
        self.assertEqual(self.touches.get(timeout=1), (["A1", "C1", "E8"], ["A1", "C1", "E8"]))
        self.assertEqual(self.touches.get(timeout=1), (["B8"], ["A1", "B8"]))
        self.assertEqual([self.buttons.get(timeout=1) for _ in range(9)],
                         [(k, k + "!") for k in "wedcxzaq"] + [("select", "back")])
        self.assertTrue(self.buttons.empty())

    def test_close_failure_latches_out_reopen(self):
        self.start()
        port = self.next_port()
        port.confirmed = False
        self.assertFalse(self.service.release_sync("launch"))
        self.assertFalse(self.service.get_status()["released"])
        self.assertIn("closure", self.service.get_status()["last_error"])
        self.assertFalse(self.service.resume())
        self.assertFalse(self.service.release_sync("retry"))
        self.assertTrue(self.ports.empty())

    def test_mmlio_invalid_interface_fallback_and_player_filter(self):
        first = device(0xe8f, 0x1224, "&mi_00", "unit")
        second = device(0xe8f, 0x1224, "&mi_01", "unit")
        self.devices = [second, first, device(0x2e3c, 0x5751)]

        def resolve(port):
            if port.d == first:
                raise OSError("Feature failed")
            return replace(port.d, player=2)

        with patch.object(Port, "open", resolve):
            self.start(player=1, profiles={"npro_dx": False})
            for d in (first, second):
                port = self.ports.get(timeout=1)
                self.assertEqual(port.d, d)
                self.assertTrue(port.closed.wait(1))
                self.assertFalse(port.reading.is_set())
            self.assertFalse(self.service.get_status()["connected"])
            self.service.reload({"player": 2})
            self.assertTrue(self.ports.get(timeout=1).closed.wait(1))
            self.assertEqual(self.next_port().d, second)
            self.assertEqual(self.service.get_status()["connected_devices"], [dict(second.describe(), player=2)])
            self.service.reload({"enabled": False})
            self.assertTrue(self.service.get_status()["released"])

    def test_enumeration_stall_does_not_hold_existing_devices(self):
        busy, unblock = Event(), Event()
        self.addCleanup(unblock.set)
        self.start()
        port = self.next_port()

        def stall():
            busy.set()
            unblock.wait(3)
            return self.devices

        self.service._enumerate = stall
        self.assertTrue(busy.wait(1))
        self.assertFalse(self.service.release_sync("launch", timeout=0.05))
        self.assertTrue(port.closed.wait(1))
        self.assertFalse(self.service.get_status()["released"])
        unblock.set()
        self.assertTrue(self.service.release_sync("retry"))
        self.assertTrue(self.ports.empty())

    def test_rollback_close_exception_is_not_a_reconnect(self):
        attempted = Event()

        def fail_close(port):
            attempted.set()
            raise OSError("close failed during rollback")

        with patch.object(Port, "open", side_effect=OSError("bad caps")), patch.object(Port, "close", fail_close):
            self.start()
            self.assertTrue(attempted.wait(1))
            self.assertFalse(self.service.release_sync("launch"))
            self.assertFalse(self.service.get_status()["released"])
            self.assertIn("rollback", self.service.get_status()["last_error"])

    def test_timeout_during_close_and_settle(self):
        self.start(release_settle_ms=150)
        port = self.next_port()
        port.close_gate.clear()
        self.addCleanup(port.close_gate.set)
        self.assertFalse(self.service.release_sync("launch", timeout=0.02))
        self.assertFalse(self.service.get_status()["released"])
        port.close_gate.set()
        self.assertTrue(port.closed.wait(1))
        self.assertFalse(self.service.release_sync("retry", timeout=0.02))
        self.assertFalse(self.service.get_status()["released"])
        self.assertTrue(self.service.release_sync("retry"))
        self.assertGreaterEqual(time.perf_counter() - port.closed_at, 0.149)
        self.assertTrue(self.service.get_status()["released"])

    def test_inflight_open_is_covered_by_release(self):
        opening, ready = Event(), Event()

        def slow_open(port):
            opening.set()
            ready.wait(2)
            return port.d

        with patch.object(Port, "open", slow_open):
            self.start()
            self.assertTrue(opening.wait(1))
            port = self.ports.get(timeout=1)
            self.assertFalse(self.service.release_sync("game", timeout=0.02))
            self.assertFalse(self.service.get_status()["released"])
            ready.set()
            self.assertTrue(self.service.release_sync("game"))
            self.assertTrue(port.closed.is_set())
            self.assertFalse(port.reading.is_set())

    def test_concurrent_resume_cannot_reopen_during_settle(self):
        self.start(release_settle_ms=100)
        port = self.next_port()
        result = []
        release = Thread(target=lambda: result.append(self.service.release_sync("play")))
        release.start()
        self.assertTrue(port.closed.wait(1))
        self.assertFalse(self.service.get_status()["released"])
        resume = Thread(target=self.service.resume)
        resume.start()
        next_port = self.next_port()
        self.assertGreaterEqual(time.perf_counter() - port.closed_at, 0.099)
        release.join(1)
        resume.join(1)
        self.assertEqual(result, [True])
        self.assertFalse(self.service.get_status()["released"])
        self.assertTrue(next_port.is_open)
