"""Pure protocol fixtures, injected WinUSB calls and real service threads."""

import ctypes as c
import struct
import sys
import time
import unittest
from queue import Queue
from threading import Event, Thread
from unittest.mock import Mock, call, patch

from backend import winusb_input as usb
from backend.hid_input import HIDFrame, RING_KEYS
from backend.touch_mapper import ExclusiveTouchTracker, TouchSensorMapper
from backend.touch_serial import TOUCH_ZONES
from tests.test_hid_input import Port


CENTERS = [
    (935, 192), (1246, 501), (1247, 936), (940, 1244), (501, 1244), (196, 935), (198, 500), (506, 193),
    (827, 463), (978, 614), (979, 827), (828, 979), (613, 979), (466, 827), (463, 613), (613, 463),
    (777, 703), (663, 743),
    (720, 95), (1159, 276), (1346, 720), (1163, 1162), (720, 1342), (279, 1163), (99, 719), (280, 279),
    (720, 308), (994, 414), (1133, 720), (994, 994), (720, 1126), (414, 994), (313, 720), (414, 414),
]


def raw(zone):
    x, y = CENTERS[zone]
    return round(18432 - y * 12.8), round(x * 32767 / 1440)


class MappingTests(unittest.TestCase):
    def test_zero_radius_half_open_edges_and_flipped_coordinates(self):
        mapper = TouchSensorMapper(0, 0, 1440, 1440, flip=True, radius=0, e=0)
        # AquaMai's strict ray crossing includes left/top, excludes right/bottom.
        for x, y, expected in ((930, 350, True), (1090, 430, False), (950, 510, False),
                               (930, 430, True), (1000, 350, True)):
            self.assertEqual(bool(mapper.parse_touch_point(y, x) & 1 << 27), expected)

    def test_zones_and_bounds(self):
        mapper = TouchSensorMapper()
        self.assertEqual(len(CENTERS), len(TOUCH_ZONES))
        for i, name in enumerate(TOUCH_ZONES):
            with self.subTest(zone=name):
                self.assertEqual(mapper.parse_touch_point(*raw(i)), 1 << i)
        for xy in [(-1, 16384), (18433, 16384), (9216, -1), (9216, 32768)]:
            self.assertEqual(mapper.parse_touch_point(*xy), 0)

    def test_inside_vertex_edge_and_extra_radius(self):
        def mask(x, y, **kw):
            return TouchSensorMapper(0, 0, 1440, 1440, flip=False, **kw).parse_touch_point(x, y)

        e2 = 1 << 27
        self.assertEqual(mask(1000, 450, radius=0, e=0) & e2, e2)
        self.assertFalse(mask(900, 430, e=0) & e2)
        self.assertTrue(mask(880, 430) & e2)  # edge tangent
        self.assertTrue(mask(900, 310) & e2)  # vertex distance 50
        self.assertFalse(mask(899, 310) & e2)
        self.assertTrue(mask(850, 580) & (1 << 8))
        self.assertFalse(mask(850, 580, b=0) & (1 << 8))
        self.assertEqual(mask(720, 720), 3 << 16)
        self.assertEqual(mask(720, 278, radius=0, e=0), 1 << 26)  # D1 notch

    def test_overlapping_fingers_releases_frames_and_expiry(self):
        now = [0]
        t = ExclusiveTouchTracker(timeout_ms=20, clock=lambda: now[0])
        self.assertEqual(t.handle_finger(*raw(0), 255, True), (["A1"], ["A1"]))
        self.assertEqual(t.handle_finger(*raw(0), 1, True), ([], ["A1"]))
        self.assertEqual(t.handle_releases([(0, 0, 255, False)]), ([], ["A1"]))
        self.assertEqual(t.handle_finger(*raw(33), 2, True), (["E8"], ["A1", "E8"]))
        self.assertEqual(t.handle_frame([(*raw(33), 2, True), (*raw(0), 256, True)]), ([], ["E8"]))
        self.assertEqual(t.mask, 1 << 33)
        now[0] += 0.021
        self.assertEqual(t.expire(), ([], []))
        t.handle_finger(*raw(2), 1, True)
        t.reset()
        self.assertEqual(t.mask, 0)
        self.assertEqual(t.handle_frame([]), ([], []))


def report(count, *contacts, fl=False, compact=False):
    data = bytearray(64)
    data[0] = 2
    data[1 if fl else 61] = count
    for i, (status, finger, zone, w, h) in enumerate(contacts):
        pos = (2 if fl else 1) + i * (6 if compact else 10)
        struct.pack_into("<BBHH", data, pos, status, finger, *raw(zone))
        if not compact:
            struct.pack_into("<HH", data, pos + 6, w, h)
    return bytes(data)


A1 = (4, 2, 0, 256, 0)
E8 = (4, 9, 33, 0, 256)
UP = (7, 2, 0, 0, 0)
HEADER = bytes.fromhex("09 02 1b 00 01 01 00 80 32")
CONFIG = HEADER + bytes.fromhex("09 04 00 00 01 03 00 00 00 09 21 11 01 00 01 22 34 01")
COMPACT_IDS = bytes.fromhex("05 0d 85 02 09 51 95 0a 75 08 81 02")


class DecoderTests(unittest.TestCase):
    def test_npro_every_bit_including_high_padding_and_split_reads(self):
        zones = [f"{bank}{n}" for bank in "ABCDE" for n in range(1, 3 if bank == "C" else 9)]
        self.assertEqual(list(TOUCH_ZONES), zones)
        decoder = usb.NProDecoder()
        for bit, zone in enumerate(zones):
            packet = ((1 << bit) | (0x3fff << 34)).to_bytes(6, "little") + b"\x80\x01"
            self.assertEqual(decoder.feed(packet[:3]), [])
            frame, = decoder.feed(packet[3:])
            self.assertEqual(usb.hid.mask_to_zones(frame.touch), [zone])
            self.assertEqual(frame, usb.hid.decode_npro_dx(b"\0" + packet))

    def test_expired_partial_snapshot_never_resurrects_on_late_continuation(self):
        for profile in ("pdx_touch", "fl_touch"):
            now = [0]
            tracker = ExclusiveTouchTracker(timeout_ms=20, clock=lambda: now[0])
            dec = usb.TouchDecoder(profile, tracker=tracker)
            fl = profile == "fl_touch"
            self.assertEqual(dec.feed(report(7, *[A1] * 6, fl=fl)), [])
            now[0] = 0.03
            self.assertEqual(dec.feed(report(0, E8, fl=fl)), [])
            self.assertFalse(dec.pending or dec.remaining)
            self.assertEqual(dec.feed(report(1, E8, fl=fl))[-1].touch, 1 << 33)
            self.assertEqual(dec.feed(report(255, A1, fl=fl)), [])
            self.assertEqual(dec.remaining, 0)

    def test_idle_baseline_and_same_zone_finger_replacement_are_atomic(self):
        dec = usb.TouchDecoder("fl_touch")
        self.assertEqual(dec.feed(b""), [HIDFrame(0, False)])
        self.assertEqual(dec.feed(b""), [])
        self.assertEqual(dec.feed(report(1, A1, fl=True)), [HIDFrame(0, False, 1)])
        replacement = (7, 3, 0, 1, 1)
        self.assertEqual(dec.feed(report(2, UP, replacement, fl=True)), [HIDFrame(0, False, 1)])

    def test_descriptor_does_not_inherit_interface_or_accept_broken_stack(self):
        for tail in ("09 22 a1 02", "c0", "a4", "b4"):
            self.assertEqual(usb.parse_fl_layout(COMPACT_IDS + bytes.fromhex(tail)), usb.ERASER)
        self.assertEqual(usb.report_descriptor_length(CONFIG[:18] + b"\x02\x04" + CONFIG[18:]), 0)
        self.assertEqual(usb.report_descriptor_length(CONFIG[:12] + b"\x01" + CONFIG[13:]), 0)

    def test_bulk_all_splits_including_padded_bits(self):
        full = bytes([255]) * 8
        packet = bytes(8) + full + bytes.fromhex("01 00 00 00 02 00 80 fe")
        for i in range(len(packet) + 1):
            decoder = usb.NProDecoder()
            self.assertEqual(decoder.feed(packet[:i]) + decoder.feed(packet[i:]),
                             [HIDFrame(0, False), HIDFrame(255, True, (1 << 34) - 1),
                              HIDFrame(128, False, 1 | 1 << 33)])
            self.assertFalse(decoder.pending)

    def test_pdx_incremental(self):
        dec = usb.TouchDecoder("pdx_touch", 1, tracker=ExclusiveTouchTracker())
        self.assertEqual(dec.feed(bytes(64)), [])
        self.assertEqual(dec.feed(b"\x02"), [])
        def delta(*slots):
            return dec.feed(report(0, *slots, compact=True))[-1].touch
        self.assertEqual(delta((7, 2, 0, 0, 0)), 1)
        self.assertEqual(delta(*([(0, 2, 0, 0, 0)] * 9), (1, 9, 33, 0, 0)), 1 | 1 << 33)
        self.assertEqual(delta(A1), 1 << 33)  # 04 is an explicit lift, not an empty slot
        self.assertEqual(delta(E8), 0)

    def test_split_area_reports_early_release_resync_and_stale_tail(self):
        for fl in (False, True):
            dec = usb.TouchDecoder("fl_touch" if fl else "pdx_touch", tracker=ExclusiveTouchTracker())
            def feed(count, *slots):
                return [f.touch for f in dec.feed(report(count, *slots, fl=fl))]
            self.assertEqual(feed(0, A1), [])
            self.assertEqual(feed(7, *([A1] * 6)), [])
            self.assertEqual(feed(0, E8), [1 | 1 << 33])
            self.assertEqual(feed(8, UP, *([E8] * 5)), [1 << 33])
            self.assertEqual(feed(1, A1, E8), [1])  # supersede incomplete frame, ignore stale E8
            self.assertEqual(feed(0, E8), [])
            self.assertEqual(feed(1, UP)[-1], 0)
            self.assertEqual(feed(7, *([E8] * 6)), [])
            self.assertEqual(dec.feed(b"\x02\x00"), [])
            self.assertEqual(feed(0, E8), [])

    def test_fl_compact_split(self):
        dec = usb.TouchDecoder("fl_touch", layout=usb.COMPACT)
        self.assertEqual(dec.feed(report(11, *([A1] * 10), fl=True, compact=True)), [])
        self.assertEqual(dec.feed(report(0, E8, fl=True, compact=True))[-1].touch, 1 | 1 << 33)
        self.assertEqual(dec.feed(report(1, (0, 2, 0, 0, 0), E8, fl=True, compact=True))[-1].touch, 0)

    def test_fl_descriptor_finger_widths_ids_and_truncation(self):
        parse = usb.parse_fl_layout
        preamble = bytes.fromhex("05 0d 85 02 75 08")
        slot = bytes.fromhex("09 22 a1 02 95 06 81 02 c0")
        first = slot.replace(b"\x95\x06", b"\x95\x07")
        other = bytes.fromhex("a4 85 01 95 0a 09 51 81 02 b4 fe 01 02 ff")
        self.assertEqual(parse(preamble + other + first + slot * 9), usb.COMPACT)
        self.assertEqual(parse(preamble + slot * 9), usb.ERASER)
        self.assertEqual(parse(preamble + slot.replace(b"\x95\x06", b"\x95\x0a") * 6), usb.ERASER)
        self.assertEqual(parse(COMPACT_IDS), usb.COMPACT)
        self.assertEqual(parse(COMPACT_IDS + bytes.fromhex("19 48 29 49 81 02")), usb.ERASER)
        self.assertEqual(parse(COMPACT_IDS.replace(b"\x09\x51", bytes.fromhex("0b 51 00 0d 00"))), usb.COMPACT)
        for tail in (b"\xfe", b"\xfe\x04\x00", b"\x0b\x01"):
            self.assertEqual(parse(COMPACT_IDS + tail), usb.ERASER)
        self.assertEqual(usb.report_descriptor_length(CONFIG[:11]), 0)
        self.assertEqual(usb.report_descriptor_length(CONFIG[:11] + b"\x01" + CONFIG[12:]), 0)

    def test_fl_setup_and_fallback(self):
        control = Mock(side_effect=[b"\x03\x40", 3, HEADER, CONFIG, COMPACT_IDS])
        self.assertEqual(usb.initialize_fl_touch(control), usb.COMPACT)
        self.assertEqual(control.call_args_list, [
            call(0xa1, 1, 0x303, 0, 2), call(0x21, 9, 0x304, 0, b"\x04\x02\x00"),
            call(0x80, 6, 0x200, 0, 9), call(0x80, 6, 0x200, 0, 27), call(0x81, 6, 0x2200, 0, 308)])
        for responses in ([b"\x03"], [b"\x02\x40"], [b"\x03\x40", 2]):
            with self.assertRaises(OSError):
                usb.initialize_fl_touch(Mock(side_effect=responses))
        control = Mock(side_effect=[b"\x03\x40", 3, OSError(), OSError()])
        self.assertEqual(usb.initialize_fl_touch(control), usb.ERASER)
        control.assert_called_with(0x81, 6, 0x2200, 0, 1024)


NPRO = usb.identify_device("USB#VID_2E3C&PID_5751&MI_00")
PDX = usb.identify_device("USB#VID_3356&PID_3003&MI_01")
FL = usb.identify_device("USB#VID_227D&PID_0103&MI_00")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.devices = [NPRO]
        self.ports, self.buttons, self.touches = Queue(), Queue(), Queue()
        self.service = usb.CabinetWinUsbService(self.factory, lambda: self.devices.copy())
        self.addCleanup(self.service.stop)

    def factory(self, device):
        port = Port(device)
        port.control = Mock(side_effect=[b"\x03\x40", 3, b"", COMPACT_IDS])
        self.ports.put(port)
        return port

    def start(self, **options):
        config = {"hotplug_interval_ms": 50, "release_settle_ms": 0, **options}
        self.service.start(config, {k: k for k in RING_KEYS},
                           lambda *e: self.buttons.put(e), lambda *e: self.touches.put(e))

    def port(self):
        port = self.ports.get(timeout=2)
        self.assertTrue(port.reading.wait(1))
        return port

    def test_explicit_screen_paths_filter_before_open_and_survive_player_switch(self):
        self.devices = [FL, PDX]
        self.start(player=1, touch_paths={"1": PDX.path.lower(), "2": FL.path})
        first = self.port()
        self.assertEqual((first.d.path, first.d.player), (PDX.path, 1))
        self.assertTrue(self.ports.empty())
        self.assertTrue(self.service.reload({"player": 2}))
        self.assertTrue(first.closed.is_set())
        second = self.port()
        self.assertEqual((second.d.path, second.d.player), (FL.path, 2))
        self.assertTrue(self.service.reload({"profiles": {"adx_hid": False}}))
        self.assertFalse(second.closed.is_set())

    def test_first_press_after_idle_timeout_is_dispatched(self):
        self.devices = [PDX]
        self.start()
        port = self.port()
        port.reports.put(b"")
        port.reports.put(report(0, (7, 2, 0, 0, 0), compact=True))
        self.assertEqual(self.touches.get(timeout=1), (["A1"], ["A1"]))

    def test_stream_reconnect_baseline_and_filter(self):
        p2 = usb.identify_device("USB#vid_2e3c&pid_5752")
        self.assertEqual(p2.player, 2)
        self.devices.extend([p2, PDX])
        self.start(player=1, profiles={"pdx_touch": False})
        for cycle in range(2):
            port = self.port()
            self.assertEqual(port.d, NPRO)
            full = b"\xff" * 8
            port.reports.put(full[:3])
            port.reports.put(full[3:] + full + bytes(8) + full[:6])
            port.reports.put(full[6:] + full + b"\x01\x02")
            self.assertEqual(self.touches.get(timeout=1), (list(TOUCH_ZONES), list(TOUCH_ZONES)))
            self.assertEqual([self.buttons.get(timeout=1) for _ in range(9)],
                             [(k, k) for k in RING_KEYS] + [("select", "back")])
            if not cycle:
                self.devices.remove(NPRO)
                self.assertTrue(port.closed.wait(1))
                self.devices.append(NPRO)
        self.assertTrue(self.service.release_sync("launch"))
        self.assertTrue(port.closed.is_set())
        self.assertTrue(self.touches.empty() and self.buttons.empty() and self.ports.empty())
        self.assertEqual(self.service.get_status()["release_reason"], "launch")

    def test_two_screens_with_independent_baselines_and_fl_setup(self):
        self.devices = [PDX, FL]
        self.start()
        ports = {p.d: p for p in (self.port(), self.port())}
        self.assertEqual(ports[FL].control.call_count, 4)
        self.assertEqual(len(self.service.get_status()["connected_devices"]), 2)
        for fl in (False, True):
            port = ports[FL if fl else PDX]
            port.reports.put(report(1, (7, 2, 0, 0, 0), fl=fl, compact=True))
            port.reports.put(report(1, (7, 2, 33, 0, 0), fl=fl, compact=True))
            self.assertEqual(self.touches.get(timeout=1), (["E8"], ["E8"]))
        self.assertTrue(self.service.release_sync("play"))
        self.assertTrue(self.touches.empty())
        self.assertTrue(all(p.closed.is_set() for p in ports.values()))

    def test_abort_stall_does_not_free_a_live_reader_or_block_the_deadline(self):
        reading, aborted, unblock = Event(), Event(), Event()
        self.addCleanup(unblock.set)
        order = []
        port = Port(NPRO)
        def read(cancel):
            order.append("read")
            reading.set()
            unblock.wait(2)
            order.append("read returned")
        def abort():
            order.append("abort")
            aborted.set()
            unblock.wait(2)
        def close():
            order.append("close")
            port.is_open = False
        port.read, port.interrupt, port.close = read, abort, close
        self.service._factory = lambda d: port
        self.start()
        self.assertTrue(reading.wait(1))
        start = time.perf_counter()
        self.assertFalse(self.service.release_sync("play", timeout=0.05))
        self.assertLess(time.perf_counter() - start, 1)
        self.assertTrue(aborted.wait(1))
        self.assertFalse(self.service.get_status()["released"])
        self.assertEqual(order, ["read", "abort"])
        unblock.set()
        self.assertTrue(self.service.release_sync("play"))
        self.assertEqual(order, ["read", "abort", "read returned", "close"])

    def test_fl_initialization_failure_closes_before_retry(self):
        port = Port(FL)
        port.control = Mock(return_value=b"\0\0")
        self.devices = [FL]
        self.service._factory = lambda d: port
        self.start(hotplug_interval_ms=1000)
        self.assertTrue(port.closed.wait(1))
        self.assertFalse(port.reading.is_set())
        self.assertFalse(self.service.get_status()["connected"])
        self.assertTrue(self.service.release_sync("play"))

    def test_close_failure_is_fatal(self):
        self.start()
        port = self.port()
        port.confirmed = False
        self.assertFalse(self.service.release_sync("launch"))
        self.assertFalse(self.service.resume())
        self.assertFalse(self.service.get_status()["released"])
        self.assertIn("WinUSB", self.service.get_status()["last_error"])

    def test_timeout_and_settle_retry(self):
        self.start(release_settle_ms=140)
        p = self.port()
        p.close_gate.clear()
        self.addCleanup(p.close_gate.set)
        self.assertFalse(self.service.release_sync("launch", 0.01))
        self.assertFalse(self.service.get_status()["released"])
        p.close_gate.set()
        self.assertTrue(p.closed.wait(1))
        self.assertFalse(self.service.release_sync("retry", 0.01))
        self.assertFalse(self.service.get_status()["released"])
        self.assertTrue(self.service.release_sync("retry"))
        self.assertGreaterEqual(time.perf_counter() - p.closed_at, 0.14)

    def test_concurrent_resume_waits_for_close_and_settle(self):
        self.start(release_settle_ms=50)
        p = self.port()
        p.close_gate.clear()
        self.addCleanup(p.close_gate.set)
        draining = Event()
        original = p.interrupt
        def interrupt():
            draining.set()
            original()
        p.interrupt = interrupt
        results = {}
        release = Thread(target=lambda: results.update(released=self.service.release_sync("launch")))
        resume = Thread(target=lambda: results.update(resumed=self.service.resume()))
        release.start()
        self.assertTrue(draining.wait(1))
        resume.start()
        resume.join(0.02)
        self.assertTrue(resume.is_alive())
        self.assertFalse(self.service.get_status()["released"])
        p.close_gate.set()
        release.join(2)
        resume.join(2)
        self.assertEqual(results, dict(released=True, resumed=True))
        self.assertIsNot(self.port(), p)
        self.assertGreaterEqual(time.perf_counter() - p.closed_at, 0.05)
        self.assertFalse(self.service.get_status()["released"])


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.api = api = Mock()
        self.enterContext(patch.object(usb, "_api", return_value=api))
        self.error = self.enterContext(patch.object(c, "get_last_error", create=True, return_value=5))
        self.enterContext(patch.object(c, "WinError", create=True, side_effect=lambda code: OSError(code)))
        api.CreateFileW.return_value = 99
        def initialize(handle, ptr):
            ptr._obj.value = 100
            return True
        def interface(handle, alt, ptr):
            ptr._obj.number, ptr._obj.endpoints = self.number, len(self.pipes)
            return True
        def pipe(handle, alt, i, ptr):
            ptr._obj.type, ptr._obj.id = self.pipes[i]
            return True
        self.number, self.pipes = 0, [(2, 1), (3, 0x81), (2, 0x85)]
        api.WinUsb_Initialize.side_effect = initialize
        api.WinUsb_QueryInterfaceSettings.side_effect = interface
        api.WinUsb_QueryPipe.side_effect = pipe

    def test_associated_endpoint_owns_read_policy_abort_and_free(self):
        associated = 0x100000011 if c.sizeof(c.c_void_p) == 8 else 101
        def get_interface(primary, index, ptr):
            self.assertEqual((primary, index), (100, 0))
            ptr._obj.value = associated
            return True
        def settings(handle, alt, ptr):
            self.assertEqual(alt, 0)
            ptr._obj.number = int(handle == associated)
            ptr._obj.endpoints = 1
            return True
        def pipe(handle, alt, index, ptr):
            ptr._obj.type = 3
            ptr._obj.id = 0x82 if handle == associated else self.primary_pipe
            return True
        def read(handle, endpoint, buf, length, count, ov):
            self.assertEqual((handle, endpoint, length, ov), (associated, 0x82, 64, None))
            buf[:3] = [2, 4, 8]
            count._obj.value = 3
            return True
        self.api.WinUsb_GetAssociatedInterface.side_effect = get_interface
        self.api.WinUsb_QueryInterfaceSettings.side_effect = settings
        self.api.WinUsb_QueryPipe.side_effect = pipe
        self.api.WinUsb_ReadPipe.side_effect = read
        for suffix, self.primary_pipe in (("", 0x81), ("&mi_01", 0x81), ("&mi_00", 0x83)):
            transport = usb.WinUsbTransport(usb.identify_device("USB#vid_3356&pid_3003" + suffix))
            self.assertEqual(transport.open().interface, 1)
            self.assertEqual(self.api.WinUsb_SetPipePolicy.call_args.args[:2], (associated, 0x82))
            self.assertEqual(transport.read(Event()), b"\x02\x04\x08")
            transport.interrupt()
            transport.close()
            self.assertEqual(self.api.method_calls[-4:], [
                call.WinUsb_AbortPipe(associated, 0x82), call.WinUsb_Free(associated),
                call.WinUsb_Free(100), call.CloseHandle(99)])

    def test_single_interface_at32_and_associated_failure_rollback(self):
        dev = usb.identify_device("USB#vid_3356&pid_3003")
        self.api.WinUsb_GetAssociatedInterface.return_value = False
        self.error.return_value = 259
        t = usb.WinUsbTransport(dev)
        self.assertEqual(t.open().interface, 0)
        t.close()
        self.error.return_value = 5
        t = usb.WinUsbTransport(dev)
        with self.assertRaises(OSError):
            t.open()
        t.close()
        self.assertEqual(self.api.method_calls[-2:], [call.WinUsb_Free(100), call.CloseHandle(99)])

    def test_invalid_pipe_and_control_lengths(self):
        self.pipes = [(1, 0x81)]
        self.api.WinUsb_GetAssociatedInterface.return_value = False
        self.error.return_value = 259
        t = usb.WinUsbTransport(FL)
        with self.assertRaises(OSError):
            t.open()
        t.close()
        self.pipes = [(3, 0x81)]
        t = usb.WinUsbTransport(FL)
        t.open()
        for size in (-1, 4097, 65536):
            with self.assertRaises(ValueError):
                t.control(0x81, 6, 0x2200, 0, size)
        self.api.WinUsb_ControlTransfer.assert_not_called()
        def transfer(handle, packet, buf, size, count, ov):
            self.assertEqual(bytes(buf), b"\x04\x02\x00")
            self.assertEqual(size, packet.length)
            count._obj.value = size + 1
            return True
        self.api.WinUsb_ControlTransfer.side_effect = transfer
        with self.assertRaises(OSError):
            t.control(0x21, 9, 0x304, 0, memoryview(b"\x04!\x02!\x00!")[::2])
        t.close()

    def test_bulk_policy_read_abort_free_close(self):
        t = usb.WinUsbTransport(NPRO)
        t.open()
        self.api.CreateFileW.assert_called_once_with(NPRO.path, 0xc0000000, 0, None, 3, 0x40000000, None)
        args = self.api.WinUsb_SetPipePolicy.call_args.args
        self.assertEqual(args[:4], (100, 0x85, 3, 4))
        self.assertEqual(args[4]._obj.value, 100)
        self.api.WinUsb_ReadPipe.return_value = False
        self.error.return_value = 121
        self.assertEqual(t.read(Event()), b"")
        self.assertEqual(self.api.WinUsb_ReadPipe.call_args.args[3], 256)
        t.interrupt()
        t.close()
        t.close()
        self.assertEqual(self.api.method_calls[-3:], [
            call.WinUsb_AbortPipe(100, 0x85), call.WinUsb_Free(100), call.CloseHandle(99)])

    def test_interfaces_and_control_packet(self):
        self.assertIsNone(usb.identify_device("USB#vid_3356&pid_3003&mi_02"))
        self.assertIsNone(usb.identify_device("USB#vid_227d&pid_0103&mi_01"))
        old = usb.identify_device("USB#vid_3356&pid_3003&mi_00")
        for d, pipe in [(old, 0x81), (PDX, 0x82), (FL, 0x81)]:
            self.number, self.pipes = d.interface, [(3, 0x83), (3, pipe)]
            t = usb.WinUsbTransport(d)
            t.open()
            self.assertEqual(self.api.WinUsb_SetPipePolicy.call_args.args[1], pipe)
            if d == FL:
                def transfer(handle, packet, buf, length, transferred, ov):
                    self.assertEqual(bytes(packet), bytes.fromhex("21 09 04 03 00 00 03 00"))
                    self.assertEqual(bytes(buf), bytes([4, 2, 0]))
                    transferred._obj.value = length
                    return True
                self.api.WinUsb_ControlTransfer.side_effect = transfer
                self.assertEqual(t.control(0x21, 9, 0x304, 0, bytes([4, 2, 0])), 3)
            t.close()

    def test_setup_failure_closes_everything_even_if_free_fails(self):
        self.api.WinUsb_SetPipePolicy.return_value = False
        t = usb.WinUsbTransport(NPRO)
        with self.assertRaises(OSError):
            t.open()
        self.api.WinUsb_Free.return_value = False
        with self.assertRaises(usb.hid._CleanupError):
            t.close()
        self.api.CloseHandle.assert_called_once_with(99)

    def test_registered_touch_interface_guids_and_deduplication(self):
        api = self.api
        api.SetupDiGetClassDevsW.return_value = 77
        api.SetupDiEnumDeviceInfo.side_effect = [True, False]
        self.error.return_value = 259
        def instance(devices, info, buf, size, required):
            buf.value = r"USB\VID_3356&PID_3003&MI_01\TEST"
            return True
        def service(devices, info, prop, kind, buf, size, required):
            buf.value = "WinUSB"
            return True
        def registry(root, key, name, flags, kind, buf, length):
            self.assertTrue(key.endswith(r"\TEST\Device Parameters"))
            if name == "DeviceInterfaceGUID":
                return 2
            ids = "{00000000-0000-0000-0000-000000000001}\0{00000000-0000-0000-0000-000000000002}\0\0"
            buf[:len(ids)] = ids
            length._obj.value = len(ids) * 2
            return 0
        api.SetupDiGetDeviceInstanceIdW.side_effect = instance
        api.SetupDiGetDeviceRegistryPropertyW.side_effect = service
        api.RegGetValueW.side_effect = registry
        def enumerate_guid(api, raw, identify):
            if bytes(raw) == usb.NPRO_GUID.bytes_le:
                return [NPRO]
            return [identify(PDX.path + "#{" + str(raw[3]) + "}")]
        with (patch.object(usb.sys, "platform", "win32"),
              patch.object(usb.hid, "enumerate_interfaces", side_effect=enumerate_guid) as scan):
            devices = usb.scan_supported_devices()
        self.assertEqual(scan.call_count, 3)
        self.assertCountEqual([d["profile"] for d in devices], ["npro_winusb", "pdx_touch"])
        api.SetupDiDestroyDeviceInfoList.assert_called_once_with(77)
        api.CreateFileW.assert_not_called()

    def test_failed_device_list_cleanup_blocks_handoff(self):
        self.api.SetupDiGetClassDevsW.return_value = 77
        self.api.SetupDiEnumDeviceInfo.return_value = False
        self.error.return_value = 259
        self.api.SetupDiDestroyDeviceInfoList.return_value = False
        service = usb.CabinetWinUsbService()
        with patch.object(usb.sys, "platform", "win32"), self.assertRaises(OSError):
            service.scan_supported_devices()
        self.assertFalse(service.get_status()["released"])
        self.assertFalse(service.release_sync("launch"))

    def test_scan_cleanup_on_failure_and_no_exclusive_open(self):
        api = self.api
        api.SetupDiGetClassDevsW.side_effect = [77, 88]
        api.SetupDiEnumDeviceInfo.return_value = False
        self.error.return_value = 259
        api.SetupDiEnumDeviceInterfaces.side_effect = OSError("enumeration")
        with patch.object(usb.sys, "platform", "win32"), self.assertRaises(OSError):
            usb.scan_supported_devices()
        self.assertEqual(api.SetupDiDestroyDeviceInfoList.call_args_list, [call(77), call(88)])
        api.CreateFileW.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Windows SetupAPI")
class WindowsTests(unittest.TestCase):
    def test_abi_layout_and_native_signatures(self):
        hid = usb.hid
        width = c.sizeof(c.c_void_p)
        self.assertEqual(c.sizeof(hid._Interface), 24 + width)
        self.assertEqual(c.sizeof(hid._Attributes), 12)
        self.assertEqual(c.sizeof(hid._Caps), 64)
        self.assertEqual(c.sizeof(hid._Overlapped), 3 * width + 8)
        self.assertEqual(hid._Overlapped.event.offset, 2 * width + 8)
        self.assertEqual((c.sizeof(usb._SetupPacket), c.alignment(usb._SetupPacket)), (8, 1))
        self.assertEqual(c.sizeof(usb._InterfaceDescriptor), 9)
        self.assertEqual((c.sizeof(usb._Pipe), usb._Pipe.packet_size.offset), (12, 6))
        api = usb._api()
        for name, fn in vars(api).items():
            if name.startswith("WinUsb_"):
                self.assertEqual(fn.restype, c.c_int32)
                self.assertEqual(fn.argtypes[0], c.c_void_p)
        self.assertEqual(api.WinUsb_Initialize.argtypes[1], c.POINTER(c.c_void_p))
        self.assertEqual(api.WinUsb_ControlTransfer.argtypes[1], usb._SetupPacket)
        self.assertEqual(api.WinUsb_ReadPipe.argtypes[1:], [
            c.c_ubyte, c.POINTER(c.c_ubyte), c.c_uint32, c.POINTER(c.c_uint32), c.POINTER(hid._Overlapped)])
        self.assertEqual(api.CreateFileW.restype, c.c_void_p)
        self.assertEqual(api.HidD_GetPreparsedData.argtypes[1], c.POINTER(c.c_void_p))
        self.assertEqual(api.HidD_GetFeature.restype, c.c_ubyte)
        self.assertEqual(api.CancelIoEx.argtypes[1], c.POINTER(hid._Overlapped))

    def test_native_scans_do_not_accumulate_handles(self):
        kernel = c.WinDLL("kernel32.dll", use_last_error=True)
        count = kernel.GetProcessHandleCount
        count.argtypes = [c.c_void_p, c.POINTER(c.c_uint32)]
        def handles():
            result = c.c_uint32()
            self.assertTrue(count(c.c_void_p(-1), c.byref(result)))
            return result.value
        usb.scan_supported_devices()  # load DLLs and warm up SetupAPI
        before = handles()
        for _ in range(12):
            self.assertIsInstance(usb.scan_supported_devices(), list)
        self.assertLessEqual(handles(), before)
