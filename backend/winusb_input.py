"""Exclusive WinUSB cabinet input, with per-open decoders and no driver changes.

Wire layouts and HID descriptor rules adapted from MuNET-OSS/AquaMai
(NproDevice, PdxTouchDevice, FlTouchDevice, ExclusiveTouch; Apache-2.0).
"""

import ctypes as c
import re
import struct
import sys
import threading
from dataclasses import dataclass, replace
from functools import lru_cache
from types import SimpleNamespace
from uuid import UUID

from . import hid_input as hid
from .touch_mapper import ExclusiveTouchTracker, TouchUpdate


class NProDecoder:
    """Bulk reads do not preserve report boundaries."""

    def __init__(self):
        self.pending = bytearray()

    def feed(self, data):
        self.pending.extend(data)
        end = len(self.pending) // 8 * 8
        frames = [hid.decode_npro_dx(self.pending[i:i+8]) for i in range(0, end, 8)]
        del self.pending[:end]
        return frames


ERASER = "Eraser"
COMPACT = "Compact"


def report_descriptor_length(config):
    """Walk interface 0's HID subordinate descriptor table."""
    pos = 0
    interface = None
    while pos + 2 <= len(config):
        size, kind = config[pos:pos+2]
        end = pos + size
        if size < 2 or end > len(config):
            break
        if kind == 4:
            # Never inherit interface 0 across a malformed or alternate descriptor.
            interface = config[pos+2] if size >= 9 and config[pos+3] == 0 else None
        elif kind == 0x21 and interface == 0 and size >= 9:
            for sub in range(pos + 6, min(end, pos + 6 + 3 * config[pos+5]) - 2, 3):
                if config[sub] == 0x22:
                    return int.from_bytes(config[sub+1:sub+3], "little")
        pos = end
    return 0


def parse_fl_layout(descriptor):
    """Count report 2 input bits inside Digitizer/Finger collections."""
    page = size = count = report_id = 0
    stack, slots = [], []
    usages = set()
    low = high = None
    depth = bits = ids = 0
    finger = None
    has_area = False

    def contains(usage):
        target = 0x000D0000 | usage
        return target in usages or (low is not None and high is not None and low <= target <= high)

    pos = 0
    while pos < len(descriptor):
        prefix = descriptor[pos]
        pos += 1
        if prefix == 0xFE:
            if pos + 2 > len(descriptor):
                return ERASER
            pos += 2 + descriptor[pos]
            if pos > len(descriptor):
                return ERASER
            continue
        length = (0, 1, 2, 4)[prefix & 3]
        if pos + length > len(descriptor):
            return ERASER
        value = int.from_bytes(descriptor[pos:pos+length], "little")
        pos += length
        kind, tag = (prefix >> 2) & 3, prefix >> 4
        if kind == 1:  # global items
            if tag == 0:
                page = value & 0xFFFF
            elif tag == 7:
                size = value
            elif tag == 8:
                report_id = value
            elif tag == 9:
                count = value
            elif tag == 10:
                stack.append((page, size, count, report_id))
            elif tag == 11:
                if not stack:
                    return ERASER
                page, size, count, report_id = stack.pop()
        elif kind == 2:  # local items
            usage = value if length == 4 else (page << 16) | value
            if tag == 0:
                usages.add(usage)
            elif tag == 1:
                low = usage
            elif tag == 2:
                high = usage
        elif kind == 0:
            if tag == 10:  # Collection
                depth += 1
                if finger is None and contains(0x22):
                    finger, bits = depth, 0
            elif tag == 8 and report_id == 2:  # Input
                if finger is not None:
                    bits += size * count
                if contains(0x51):
                    ids += count
                has_area |= contains(0x48) or contains(0x49)
            elif tag == 12:
                if not depth:
                    return ERASER
                if finger == depth:
                    if bits:
                        slots.append(bits)
                    finger = None
                depth -= 1
            usages.clear()
            low = high = None

    if depth or stack:
        return ERASER
    # Some firmware includes the contact count in the first Finger.
    if len(slots) == 10 and slots[0] in (48, 56) and slots[1:] == [48] * 9:
        return COMPACT
    if slots:
        return ERASER
    return COMPACT if ids == 10 and not has_area else ERASER


def initialize_fl_touch(control):
    """control(type, request, value, index, length|bytes) -> bytes IN / count OUT."""
    caps = control(0xA1, 1, 0x0303, 0, 2)
    if len(caps) != 2 or caps[0] != 3:
        raise OSError("FLTouch capability query failed")
    if control(0x21, 9, 0x0304, 0, b"\x04\x02\x00") != 3:
        raise OSError("FLTouch multiple input mode failed")
    length = 0
    try:
        header = control(0x80, 6, 0x0200, 0, 9)
        total = int.from_bytes(header[2:4], "little")
        if len(header) >= 9 and header[1] == 2 and 9 <= total <= 4096:
            length = report_descriptor_length(control(0x80, 6, 0x0200, 0, total))
    except OSError:
        pass  # The report descriptor can still be read without its exact length.
    try:
        data = control(0x81, 6, 0x2200, 0, length if 0 < length <= 4096 else 1024)
        return parse_fl_layout(data)
    except OSError:
        return ERASER


class TouchDecoder:
    """PDX sends deltas on MI_01. AT32 and FL send counted, split snapshots."""

    def __init__(self, profile, interface=0, layout=ERASER, *, tracker=None):
        self.fl = profile == "fl_touch"
        self.delta = not self.fl and interface == 1
        self.compact = self.fl and layout == COMPACT
        self.tracker = tracker or ExclusiveTouchTracker(timeout_ms=100 if self.fl else 20)
        self.pending = []
        self.remaining = 0
        self.committed = False

    def _frame(self):
        return hid.HIDFrame(0, False, self.tracker.mask)

    def feed(self, data):
        frames = []
        before = self.tracker.mask
        self.tracker.expire()
        if self.remaining and self.tracker.expired_since(self._header_time):
            self.pending.clear()
            self.remaining = 0
        if before != self.tracker.mask:
            frames.append(self._frame())
        if not data:
            # A timeout is an idle baseline for event-only panels. Otherwise
            # the first tap after a long idle would be eaten on every open.
            if not self.committed and not self.remaining and not self.tracker.mask:
                frames.append(self._frame())
                self.committed = True
            return frames
        if data[0] != 2:
            return frames
        if len(data) < (61 if self.delta else 62):
            self.pending.clear()
            self.remaining = 0
            return frames

        if self.delta:
            for pos in range(1, 61, 6):
                status, finger, x, y = struct.unpack_from("<BBHH", data, pos)
                if status:
                    self.tracker.handle_finger(x, y, finger, bool(status & 1))
            self.committed = True
            frames.append(self._frame())
            return frames

        count = data[1 if self.fl else 61]
        if count:
            self.pending.clear()  # new header supersedes any incomplete snapshot
            self.remaining = count if count <= 40 else 0
            self._header_time = self.tracker.timestamp()
        if not self.remaining:
            return frames
        take = min(self.remaining, 10 if self.compact else 6)
        start = 2 if self.fl else 1
        batch = []
        for slot in range(take):
            pos = start + slot * (6 if self.compact else 10)
            status, finger, x, y = struct.unpack_from("<BBHH", data, pos)
            if self.compact:
                pressed = status != 0
            else:
                width, height = struct.unpack_from("<HH", data, pos + 6)
                pressed = width > 0 or height > 0
            batch.append(TouchUpdate(x, y, finger, pressed))
        self.pending.extend(batch)
        self.remaining -= take
        # An early lift is observable immediately, but must never consume the
        # first-frame baseline before a complete snapshot has arrived.
        if self.remaining and self.committed and any(not u.is_pressed for u in batch):
            self.tracker.handle_releases(batch)
            frames.append(self._frame())
        if not self.remaining:
            self.tracker.handle_frame(self.pending)
            self.pending.clear()
            self.committed = True
            frames.append(self._frame())
        return frames


NPRO_GUID = UUID("7F2A9C41-5E3B-4D8A-9F16-3C7E5B2D9A48")
_DEVICES = {
    (0x2E3C, 0x5751): ("npro_winusb", 1, (0,)),
    (0x2E3C, 0x5752): ("npro_winusb", 2, (0,)),
    (0x3356, 0x3003): ("pdx_touch", 0, (0, 1)),
    (0x227D, 0x0103): ("fl_touch", 0, (0,)),
}
_TOUCH_PIPES = {("pdx_touch", 0): 0x81, ("pdx_touch", 1): 0x82, ("fl_touch", 0): 0x81}


@dataclass(frozen=True)
class WinUsbDevice(hid.HIDDevice):
    interface: int | None = None  # no MI suffix: verify bInterfaceNumber on open


def identify_device(path):
    match = re.search(r"vid_([0-9a-f]{4})&pid_([0-9a-f]{4})(?![0-9a-f])", path, re.I)
    if not match:
        return None
    vid, pid = (int(field, 16) for field in match.groups())
    spec = _DEVICES.get((vid, pid))
    if not spec:
        return None
    profile, player, valid = spec
    mi = re.search(r"&mi_([0-9a-f]{2})(?![0-9a-f])", path, re.I)
    interface = int(mi[1], 16) if mi else None
    if interface is not None and interface not in valid:
        return None
    return WinUsbDevice(path, vid, pid, profile, player, interface=interface)


_U8, _U16, _U32, _PTR = c.c_ubyte, c.c_uint16, c.c_uint32, c.c_void_p


class _SetupPacket(c.Structure):
    _pack_ = 1
    _fields_ = [("type", _U8), ("request", _U8), ("value", _U16), ("index", _U16), ("length", _U16)]


class _InterfaceDescriptor(c.Structure):
    _fields_ = [(name, _U8) for name in
                ("length", "type", "number", "alternate", "endpoints", "cls", "sub", "protocol", "string")]


class _Pipe(c.Structure):
    _fields_ = [("type", c.c_int32), ("id", _U8), ("packet_size", _U16), ("interval", _U8)]


@lru_cache(maxsize=1)
def _api():
    # Reuse the pointer-width-safe kernel32 and SetupAPI declarations.
    api = SimpleNamespace(**vars(hid._api()))
    usb = c.WinDLL("winusb.dll", use_last_error=True)
    setup = c.WinDLL("setupapi.dll", use_last_error=True)
    registry = c.WinDLL("advapi32.dll", use_last_error=True)
    p, d, b, w = _PTR, _U32, _U8, c.c_wchar_p
    pd, pp, info = c.POINTER(d), c.POINTER(p), c.POINTER(hid._Interface)
    transfer = [c.POINTER(b), d, pd, c.POINTER(hid._Overlapped)]
    for dll, name, args in (
        (setup, "SetupDiEnumDeviceInfo", [p, d, info]),
        (setup, "SetupDiGetDeviceInstanceIdW", [p, info, w, d, pd]),
        (setup, "SetupDiGetCustomDevicePropertyW", [p, info, w, d, pd, p, d, pd]),
        (registry, "RegGetValueW", [p, w, w, d, pd, p, pd]),
        (usb, "WinUsb_Initialize", [p, pp]),
        (usb, "WinUsb_GetAssociatedInterface", [p, b, pp]),
        (usb, "WinUsb_QueryInterfaceSettings", [p, b, c.POINTER(_InterfaceDescriptor)]),
        (usb, "WinUsb_QueryPipe", [p, b, b, c.POINTER(_Pipe)]),
        (usb, "WinUsb_SetPipePolicy", [p, b, d, d, p]),
        (usb, "WinUsb_ControlTransfer", [p, _SetupPacket, *transfer]),
        (usb, "WinUsb_ReadPipe", [p, b, *transfer]),
        (usb, "WinUsb_WritePipe", [p, b, *transfer]),
        (usb, "WinUsb_AbortPipe", [p, b]),
        (usb, "WinUsb_Free", [p]),
    ):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = c.c_int32, args
        setattr(api, name, fn)
    return api


def _registered_guids(api):
    # Touch interfaces have driver-assigned GUIDs, not a universal WinUSB GUID.
    # Read only present, matching USB devnodes; RegGetValue opens no owned key.
    devices = api.SetupDiGetClassDevsW(None, "USB", None, 0x06)  # PRESENT | ALLCLASSES
    hid._check(devices != hid._INVALID)
    guids = {}
    try:
        index = 0
        while True:
            info = hid._Interface(size=c.sizeof(hid._Interface))
            if not api.SetupDiEnumDeviceInfo(devices, index, c.byref(info)):
                if c.get_last_error() == 259:
                    break
                hid._check(False)
            index += 1
            instance = c.create_unicode_buffer(256)
            if not api.SetupDiGetDeviceInstanceIdW(devices, c.byref(info), instance, len(instance), None):
                continue
            device = identify_device(instance.value)
            if not device:
                continue
            service = c.create_unicode_buffer(64)
            if not api.SetupDiGetDeviceRegistryPropertyW(devices, c.byref(info), 4, None, service,
                                                       c.sizeof(service), None):
                continue
            if service.value.casefold() != "winusb":
                continue
            if device.profile == "npro_winusb":
                friendly = c.create_unicode_buffer(256)
                if not (api.SetupDiGetDeviceRegistryPropertyW(
                        devices, c.byref(info), 12, None, friendly, c.sizeof(friendly), None)
                        and friendly.value.casefold().startswith("norondx game")):
                    continue
            key = rf"SYSTEM\CurrentControlSet\Enum\{instance.value}\Device Parameters"
            for name in ("DeviceInterfaceGUIDs", "DeviceInterfaceGUID"):
                buf = c.create_unicode_buffer(4096)
                length = _U32()
                if not (api.SetupDiGetCustomDevicePropertyW(
                        devices, c.byref(info), name, 0, None, buf, c.sizeof(buf), c.byref(length))
                        and length.value):
                    # HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ | RRF_RT_REG_MULTI_SZ
                    length.value = c.sizeof(buf)
                    if api.RegGetValueW(_PTR(-2147483646), key, name, 0x22, None, buf, c.byref(length)):
                        continue
                values = buf[:length.value // c.sizeof(c.c_wchar)]
                for value in re.findall(r"\{[^{}]+\}", values) or values.split("\0"):
                    if value:
                        try:
                            guids.setdefault(UUID(value.strip()), set()).add(device.profile)
                        except ValueError:
                            continue
    finally:
        if not api.SetupDiDestroyDeviceInfoList(devices):
            raise hid._CleanupError("SetupDiDestroyDeviceInfoList failed")
    return guids


def _enumerate():
    if sys.platform != "win32":
        return []
    api = _api()
    found = {}
    registered = _registered_guids(api)
    registered.setdefault(NPRO_GUID, set()).add("npro_winusb")
    for guid in sorted(registered, key=lambda g: (g != NPRO_GUID, g)):
        raw = (_U32 * 4).from_buffer_copy(guid.bytes_le)
        for device in hid.enumerate_interfaces(api, raw, identify_device):
            if device.profile not in registered[guid]:
                continue
            # A driver can publish multiple GUIDs for the same interface.
            key = device.path.casefold().rsplit("#{", 1)[0]
            found.setdefault(key, device)
    return sorted(found.values(), key=lambda d: d.path.casefold())


def scan_supported_devices():
    return [d.describe() for d in _enumerate()]


class WinUsbTransport:
    """The reader owns open/read/close. Output uses the matching Bulk OUT pipe."""

    def __init__(self, device):
        self.device = device
        self.api = _api()
        self._file = self._usb = self._pipe = None
        self._out_pipe = None
        self._interfaces = []
        self._lock = threading.Lock()

    def open(self):
        api = self.api
        handle = api.CreateFileW(self.device.path, 0xC0000000, 0, None, 3, 0x40000000, None)
        hid._check(handle != hid._INVALID)
        self._file = handle
        usb = _PTR()
        hid._check(api.WinUsb_Initialize(handle, c.byref(usb)))
        if not usb.value:
            raise OSError("WinUsb_Initialize returned a null interface")
        self._interfaces.append(usb.value)
        self._usb, number, pipe = self._resolve_pipe(usb.value)
        timeout = _U32(100)
        if self._out_pipe is not None:
            if not api.WinUsb_SetPipePolicy(self._usb, self._out_pipe, 3, c.sizeof(timeout), c.byref(timeout)):
                self._out_pipe = None  # Don't sacrifice working input for optional output.
        hid._check(api.WinUsb_SetPipePolicy(self._usb, pipe, 3, c.sizeof(timeout), c.byref(timeout)))
        self._buf = (_U8 * (256 if self.device.profile == "npro_winusb" else 64))()
        self.device = replace(self.device, interface=number)
        with self._lock:
            self._pipe = pipe
        return self.device

    def _probe(self, interface):
        # The second argument is the alternate *setting*, not bInterfaceNumber.
        desc = _InterfaceDescriptor()
        hid._check(self.api.WinUsb_QueryInterfaceSettings(interface, 0, c.byref(desc)))
        d = self.device
        if desc.number not in _DEVICES[d.vid, d.pid][2]:
            return None
        incoming = outgoing = None
        for i in range(desc.endpoints):
            pipe = _Pipe()
            hid._check(self.api.WinUsb_QueryPipe(interface, 0, i, c.byref(pipe)))
            if d.profile == "npro_winusb":
                if pipe.type == 2:
                    if incoming is None and 0x81 <= pipe.id <= 0x8F:
                        incoming = pipe.id
                    elif outgoing is None and 1 <= pipe.id <= 15:
                        outgoing = pipe.id
                continue
            elif pipe.type not in (2, 3) or pipe.id != _TOUCH_PIPES[d.profile, desc.number]:
                continue
            return interface, desc.number, pipe.id
        if incoming is not None:
            self._out_pipe = outgoing
            return interface, desc.number, incoming
        return None

    def _resolve_pipe(self, primary):
        match = self._probe(primary)
        d = self.device
        if match and d.interface not in (None, match[1]):
            match = None
        # A composite function can expose both interfaces through one path.
        # Prefer the new PDX endpoint on unsuffixed paths; keep AT32 as fallback.
        if match and not (d.profile == "pdx_touch" and d.interface is None and match[1] == 0):
            return match
        for index in range(255):
            associated = _PTR()
            if not self.api.WinUsb_GetAssociatedInterface(primary, index, c.byref(associated)):
                if c.get_last_error() == 259:  # ERROR_NO_MORE_ITEMS
                    break
                hid._check(False)
            if not associated.value:
                raise OSError("WinUSB returned a null associated interface")
            self._interfaces.append(associated.value)
            candidate = self._probe(associated.value)
            # MI_00 may identify a whole function (IAD), not just its
            # first interface. If it lacks EP81, accept a verified 1/EP82.
            if not candidate or (d.interface == 1 and candidate[1] != 1):
                continue
            if d.profile != "pdx_touch" or candidate[1] == 1 or d.interface == 0:
                return candidate
            match = candidate
        if match:
            return match
        raise OSError("Expected WinUSB IN pipe not found")

    def control(self, request_type, request, value, index, payload):
        incoming = bool(request_type & 0x80)
        if not incoming:
            payload = memoryview(payload).tobytes()
        size = payload if incoming else len(payload)
        if not isinstance(size, int) or not 0 <= size <= 4096:
            raise ValueError("Invalid WinUSB control transfer length")
        packet = _SetupPacket(request_type, request, value, index, size)
        buf = (_U8 * size)() if incoming else (_U8 * size).from_buffer_copy(payload)
        transferred = _U32()
        interface = self._interfaces[0] if request_type & 31 == 0 else self._usb
        hid._check(self.api.WinUsb_ControlTransfer(interface, packet, buf, size, c.byref(transferred), None))
        if transferred.value > size:
            raise OSError("Invalid WinUSB control transfer count")
        return bytes(buf[:transferred.value]) if incoming else transferred.value

    def write_pipe(self, data):
        if self._out_pipe is None or self._usb is None:
            return False
        buf = (_U8 * len(data)).from_buffer_copy(data)
        transferred = _U32()
        hid._check(self.api.WinUsb_WritePipe(self._usb, self._out_pipe, buf, len(buf),
                                             c.byref(transferred), None))
        if transferred.value != len(buf):
            raise OSError("Incomplete NPro LED write")
        return True

    def read(self, cancel):
        transferred = _U32()
        if not self.api.WinUsb_ReadPipe(self._usb, self._pipe, self._buf, len(self._buf),
                                       c.byref(transferred), None):
            error = c.get_last_error()
            if cancel.is_set():
                return None
            if error == 121:  # ERROR_SEM_TIMEOUT: no report, not a disconnect
                return b""
            raise c.WinError(error)
        if transferred.value > len(self._buf):
            raise OSError("Invalid WinUSB read count")
        return bytes(self._buf[:transferred.value])

    def interrupt(self):
        with self._lock:
            if self._pipe is not None:
                hid._check(self.api.WinUsb_AbortPipe(self._usb, self._pipe))

    def close(self):
        # Called in the reader's finally after the last synchronous I/O has
        # returned, including failed initialization. Never free under a read.
        with self._lock:
            interfaces, handle = self._interfaces, self._file
            self._interfaces = []
            self._pipe = self._usb = self._file = None
            self._out_pipe = None
        failed = []
        cleanup = [(usb, self.api.WinUsb_Free) for usb in reversed(interfaces)]
        cleanup.append((handle, self.api.CloseHandle))
        for value, fn in cleanup:
            if value is not None:
                try:
                    hid._check(fn(value))
                except Exception as exc:
                    failed.append(str(exc))
        if failed:
            raise hid._CleanupError("WinUSB close failed: " + "; ".join(failed))


class _WinUsbReader(hid._Reader):
    """Keep synchronous AbortPipe off the deadline-bound handoff thread."""

    def interrupt(self):
        self.cancel.set()

    def listen(self, decode, transport):
        def read_loop():
            try:
                super(_WinUsbReader, self).listen(decode, transport)
            except Exception as exc:
                self.service._error(exc, fatal=isinstance(exc, hid._CleanupError))
            finally:
                self.cancel.set()

        reader = threading.Thread(target=read_loop, name="WinUSBPipe", daemon=True)
        reader.start()
        try:
            self.cancel.wait()
            abort = getattr(transport, "interrupt", None)
            if abort:
                abort()
        finally:
            # The owner closes both handles only after all native I/O has
            # returned. A stalled abort/read keeps release_sync unconfirmed.
            reader.join()


class CabinetWinUsbService(hid.CabinetHIDService):
    """Use the HID supervisor's cancellation, join, settle and fatal-close latch."""

    kind = "WinUSB"
    profiles = frozenset(spec[0] for spec in _DEVICES.values())
    reader_type = _WinUsbReader

    def send_npro_led(self, data):
        return self._send_output("npro_winusb", "write_pipe", data)

    def __init__(self, transport_factory=None, enumerate_devices=None):
        super().__init__(transport_factory or WinUsbTransport, enumerate_devices or _enumerate)

    def _candidates(self):
        # Single-screen installs remain plug-and-play. With explicit bindings,
        # never guess by enumeration order, even when one screen is unplugged.
        paths = {path.casefold(): int(player) for player, path in self._config["touch_paths"].items() if path}
        for d in self._enumerate():
            if not paths or d.profile == "npro_winusb":
                yield d
            elif d.path.casefold() in paths:
                yield replace(d, player=paths[d.path.casefold()])

    def _decoder(self, device, transport):
        if device.profile == "npro_winusb":
            decoder = NProDecoder()
        elif device.profile == "fl_touch":
            decoder = TouchDecoder("fl_touch", layout=initialize_fl_touch(transport.control))
        elif device.profile == "pdx_touch" and device.interface in (0, 1):
            decoder = TouchDecoder("pdx_touch", device.interface)
        else:
            raise OSError("Unsupported WinUSB interface")
        return lambda data: ((0, frame) for frame in decoder.feed(data))
