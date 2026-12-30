"""Windows cabinet HID input. Only a reader thread opens or closes its device."""

import ctypes as c
import logging
import re
import sys
import threading
import time
from dataclasses import dataclass, replace
from functools import lru_cache
from time import perf_counter  # monotonic QPC, not Windows' coarse GetTickCount64

from .config import DEFAULT_CONFIG
from .touch_serial import mask_to_zones

log = logging.getLogger(__name__)
RING_KEYS = ("w", "e", "d", "c", "x", "z", "a", "q")
# Player 0 means both IO4 banks, or unknown until the mmlio Feature query.
_DEVICES = {
    (0x0CA3, 0x0021): ("sega_io4", 0),
    (0x0E8F, 0x1224): ("maimoller", 0),
    (0x2E3C, 0x5750): ("adx_hid", 1),
    (0x2E3C, 0x5767): ("adx_hid", 1),
    (0x2E4C, 0x5750): ("adx_hid", 2),
    (0x2E3C, 0x5768): ("adx_hid", 2),
    (0x2E3C, 0x5751): ("npro_dx", 1),
    (0x2E3C, 0x5752): ("npro_dx", 2),
}


@dataclass(frozen=True)
class HIDFrame:
    buttons: int                     # bit 0 = w, ... bit 7 = q
    select: bool
    touch: int = 0                   # packed in touch_serial.TOUCH_ZONES order
    system: int = 0                  # mmlio COIN, SERVICE, TEST, SELECT


def decode_sega_io4(report: bytes, bank: int = 0) -> HIDFrame | None:
    if bank not in (0, 1) or len(report) < 63:
        return None
    i = (29 if len(report) >= 64 else 28) + 2 * bank
    sw = report[i] | (report[i + 1] << 8)
    buttons = sum(1 << k for k, bit in enumerate((2, 3, 0, 15, 14, 13, 12, 11))
                  if not sw & (1 << bit))
    return HIDFrame(buttons, bool(sw & (0x10 if bank else 2)))


def decode_maimoller(report: bytes) -> HIDFrame | None:
    p = report[1:] if len(report) >= 8 else report
    if len(p) < 7:
        return None
    touch = p[0] | p[1] << 8 | (p[2] & 3) << 16 | p[3] << 18 | p[4] << 26
    return HIDFrame(p[5], bool(p[6] & 8), touch, p[6] & 15)


def decode_adx_hid(report: bytes, *, has_report_id: bool | None = None) -> HIDFrame | None:
    # 14 bytes can also be an explicitly stripped payload. A zero first byte
    # is not evidence of stripping: Windows uses zero for an unnumbered ID.
    offset = int(len(report) >= 14 if has_report_id is None else has_report_id)
    if len(report) < offset + 10:
        return None
    buttons = sum(1 << k for k, i in enumerate((4, 3, 2, 1, 8, 7, 6, 5))
                  if report[offset + i])
    return HIDFrame(buttons, bool(report[offset + 9]))


def decode_npro_dx(report: bytes) -> HIDFrame | None:
    offset = int(len(report) >= 9 and report[0] == 0)
    if len(report) < offset + 8:
        return None
    touch = int.from_bytes(report[offset:offset + 6], "little") & ((1 << 34) - 1)
    return HIDFrame(report[offset + 6], bool(report[offset + 7] & 1), touch)


_DECODERS = {"maimoller": decode_maimoller, "adx_hid": decode_adx_hid, "npro_dx": decode_npro_dx}


@dataclass(frozen=True)
class HIDDevice:
    path: str
    vid: int
    pid: int
    profile: str
    player: int
    container: str = ""

    def describe(self):
        return dict(path=self.path, vid=self.vid, pid=self.pid, profile=self.profile, player=self.player)


def identify_device(path: str, container: str = "") -> HIDDevice | None:
    match = re.search(r"vid_([0-9a-f]{4})&pid_([0-9a-f]{4})(?![0-9a-f])", path, re.I)
    if match:
        vid, pid = (int(x, 16) for x in match.groups())
        profile = _DEVICES.get((vid, pid))
        if profile:
            return HIDDevice(path, vid, pid, *profile, container)
    return None


_DWORD = c.c_uint32
_HANDLE = c.c_void_p
_INVALID = _HANDLE(-1).value


class _Interface(c.Structure):
    # SP_DEVICE_INTERFACE_DATA and SP_DEVINFO_DATA share this layout.
    _fields_ = [("size", _DWORD), ("guid", c.c_ubyte * 16), ("flags", _DWORD),
                ("reserved", c.c_size_t)]


class _Attributes(c.Structure):
    _fields_ = [("size", _DWORD), ("vid", c.c_ushort), ("pid", c.c_ushort),
                ("version", c.c_ushort)]


class _Caps(c.Structure):
    _fields_ = [("usage", c.c_ushort), ("page", c.c_ushort), ("input", c.c_ushort),
                ("output", c.c_ushort), ("feature", c.c_ushort), ("rest", c.c_ushort * 27)]


class _Overlapped(c.Structure):
    _fields_ = [("internal", c.c_size_t), ("high", c.c_size_t),
                ("offset", _DWORD), ("offset_high", _DWORD), ("event", _HANDLE)]


@lru_cache(maxsize=1)
def _api():
    from types import SimpleNamespace

    api = SimpleNamespace()
    kernel = c.WinDLL("kernel32.dll", use_last_error=True)
    hid = c.WinDLL("hid.dll", use_last_error=True)
    setup = c.WinDLL("setupapi.dll", use_last_error=True)
    P, D, B, U, W = c.c_void_p, _DWORD, c.c_int32, c.c_ubyte, c.c_wchar_p
    pd, info, pov = c.POINTER(D), c.POINTER(_Interface), c.POINTER(_Overlapped)
    for dll, name, result, args in (
        (hid, "HidD_GetHidGuid", None, [P]),
        (hid, "HidD_GetAttributes", U, [P, c.POINTER(_Attributes)]),
        (hid, "HidD_GetPreparsedData", U, [P, c.POINTER(P)]),
        (hid, "HidD_FreePreparsedData", U, [P]),
        (hid, "HidP_GetCaps", B, [P, c.POINTER(_Caps)]),
        (hid, "HidD_GetFeature", U, [P, P, D]),
        (setup, "SetupDiGetClassDevsW", P, [P, W, P, D]),
        (setup, "SetupDiEnumDeviceInterfaces", B, [P, info, P, D, info]),
        (setup, "SetupDiGetDeviceInterfaceDetailW", B, [P, info, P, D, pd, info]),
        (setup, "SetupDiGetDeviceRegistryPropertyW", B, [P, info, D, pd, P, D, pd]),
        (setup, "SetupDiDestroyDeviceInfoList", B, [P]),
        (kernel, "CreateFileW", P, [W, D, D, P, D, D, P]),
        (kernel, "CreateEventW", P, [P, B, B, W]),
        (kernel, "SetEvent", B, [P]),
        (kernel, "ResetEvent", B, [P]),
        (kernel, "ReadFile", B, [P, P, D, pd, pov]),
        (kernel, "WriteFile", B, [P, P, D, pd, pov]),
        (kernel, "WaitForMultipleObjects", D, [D, c.POINTER(P), B, D]),
        (kernel, "CancelIoEx", B, [P, pov]),
        (kernel, "GetOverlappedResult", B, [P, pov, pd, B]),
        (kernel, "CloseHandle", B, [P]),
    ):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, args
        setattr(api, name, fn)
    return api


class _CleanupError(OSError):
    """A failed cleanup must never be treated as a transient disconnect."""


def _check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


def _enumerate() -> list[HIDDevice]:
    """SetupAPI only: even a scan during play never opens a HID file."""
    if sys.platform != "win32":
        return []
    api = _api()
    guid = (_DWORD * 4)()
    api.HidD_GetHidGuid(guid)
    return enumerate_interfaces(api, guid, identify_device)


def enumerate_interfaces(api, guid, identify):
    """Shared SetupAPI walk. Never retain a device list across a scan."""
    devices = api.SetupDiGetClassDevsW(guid, None, None, 0x12)  # PRESENT | DEVICEINTERFACE
    _check(devices != _INVALID)
    found = []
    try:
        index = 0
        while True:
            iface = _Interface(size=c.sizeof(_Interface))
            if not api.SetupDiEnumDeviceInterfaces(devices, None, guid, index, c.byref(iface)):
                if c.get_last_error() == 259:  # ERROR_NO_MORE_ITEMS
                    break
                _check(False)
            index += 1
            size = _DWORD()
            detail = api.SetupDiGetDeviceInterfaceDetailW
            if not detail(devices, c.byref(iface), None, 0, c.byref(size), None):
                error = c.get_last_error()
                if error not in (122, 1167, 433):  # insufficient buffer, unplugged
                    raise c.WinError(error)
            if size.value < 6:
                continue  # may have been unplugged
            buf = c.create_string_buffer(size.value)
            _DWORD.from_buffer(buf).value = 8 if c.sizeof(_HANDLE) == 8 else 6
            info = _Interface(size=c.sizeof(_Interface))
            if not detail(devices, c.byref(iface), buf, len(buf), None, c.byref(info)):
                continue
            # DevicePath starts at +4 even when sizeof(detail) is 8.
            path = c.wstring_at(c.addressof(buf) + 4, (len(buf) - 4) // c.sizeof(c.c_wchar))
            device = identify(path.partition("\0")[0])
            if device is None:
                continue
            if device.profile == "maimoller":
                # SPDRP_BASE_CONTAINERID groups composite interfaces, not players.
                container = c.create_unicode_buffer(64)
                if api.SetupDiGetDeviceRegistryPropertyW(devices, c.byref(info), 0x24, None,
                                                        container, c.sizeof(container), None):
                    device = replace(device, container=container.value)
            found.append(device)
    finally:
        if not api.SetupDiDestroyDeviceInfoList(devices):
            raise _CleanupError("SetupDiDestroyDeviceInfoList failed")
    return found


def _priority(device):
    path = device.path.casefold()
    return (device.profile == "maimoller" and "mi_00" not in path, path)


def scan_supported_devices() -> list[dict]:
    return [d.describe() for d in sorted(_enumerate(), key=_priority)]


class Win32HIDTransport:
    """One outstanding read; output uses a separate OVERLAPPED on the same handle."""

    def __init__(self, device: HIDDevice):
        self.device = device
        self._api = _api()
        self._lock = threading.Lock()
        self._file = self._done = self._wake = None

    def open(self) -> HIDDevice:
        api = self._api
        for access in (0xC0000000, 0x80000000):  # GENERIC_READ | WRITE, READ
            handle = api.CreateFileW(self.device.path, access, 3, None, 3, 0x40000000, None)
            if handle != _INVALID:
                self._file = handle
                break
            if access == 0x80000000 or c.get_last_error() != 5:
                _check(False)
        attrs = _Attributes(size=c.sizeof(_Attributes))
        _check(api.HidD_GetAttributes(handle, c.byref(attrs)))
        if (attrs.vid, attrs.pid) != (self.device.vid, self.device.pid):
            raise OSError("HID identity changed")
        data, caps = _HANDLE(), _Caps()
        _check(api.HidD_GetPreparsedData(handle, c.byref(data)))
        try:
            if api.HidP_GetCaps(data, c.byref(caps)) != 0x110000:
                raise OSError("HidP_GetCaps failed")
        finally:
            if not api.HidD_FreePreparsedData(data):
                raise _CleanupError("HidD_FreePreparsedData failed")
        # Reject unrelated top-level collections on composite HID devices.
        minimum = {"sega_io4": 63, "maimoller": 8, "adx_hid": 14, "npro_dx": 8}
        if caps.input < minimum[self.device.profile]:
            raise OSError("HID input report too short for device profile")
        if self.device.profile == "maimoller":
            self._writable = access == 0xC0000000 and caps.output == 64
            feature = (c.c_ubyte * max(33, caps.feature))(1)
            _check(api.HidD_GetFeature(handle, feature, len(feature)))
            if feature[0] != 1:
                raise OSError("Unexpected mmlio feature ID")
            self.device = replace(self.device, player=2 if feature[4] == 2 else 1)
        self._buf = c.create_string_buffer(caps.input)
        self._done = api.CreateEventW(None, True, False, None)
        _check(self._done)
        with self._lock:
            self._wake = api.CreateEventW(None, True, False, None)
            _check(self._wake)
        self._events = (_HANDLE * 2)(self._wake, self._done)
        return self.device

    def interrupt(self):
        with self._lock:
            if self._wake:
                _check(self._api.SetEvent(self._wake))

    def read(self, cancel: threading.Event) -> bytes | None:
        api, handle = self._api, self._file
        ov, size = _Overlapped(event=self._done), _DWORD()
        _check(api.ResetEvent(self._done))
        if not api.ReadFile(handle, self._buf, len(self._buf), c.byref(size), c.byref(ov)):
            if c.get_last_error() != 997:  # ERROR_IO_PENDING
                _check(False)
            pending = True
            try:
                while not cancel.is_set():
                    wait = api.WaitForMultipleObjects(2, self._events, False, 100)
                    if wait == 1:
                        pending = False
                        break
                    if wait == 0:
                        return None
                    if wait != 258:  # WAIT_TIMEOUT: fallback if SetEvent failed
                        _check(False)
                if pending:
                    return None
            finally:
                if pending:
                    # Cancellation is asynchronous. Keep the OVERLAPPED, buffer
                    # and both handles alive until completion (including races).
                    cancelled = api.CancelIoEx(handle, c.byref(ov))
                    error = 0 if cancelled else c.get_last_error()
                    drained = api.GetOverlappedResult(handle, c.byref(ov), c.byref(size), True)
                    if not drained and c.get_last_error() not in (995, 1167):
                        _check(False)
                    if not cancelled and error != 1168:  # ERROR_NOT_FOUND: completion won
                        raise c.WinError(error)
        _check(api.GetOverlappedResult(handle, c.byref(ov), c.byref(size), False))
        if not size.value:
            raise OSError("HID disconnected")
        if size.value > len(self._buf):
            raise OSError("Invalid HID read count")
        return self._buf.raw[:size.value]

    def write_output(self, report):
        if not getattr(self, "_writable", False):
            return False
        if len(report) != 64 or report[0] != 1:
            raise ValueError("Invalid Maimoller report")
        api, handle = self._api, self._file
        event = api.CreateEventW(None, True, False, None)
        _check(event)
        try:
            ov, size = _Overlapped(event=event), _DWORD()
            buf = c.create_string_buffer(report, len(report))
            if not api.WriteFile(handle, buf, len(buf), c.byref(size), c.byref(ov)):
                if c.get_last_error() != 997:
                    _check(False)
                if api.WaitForMultipleObjects(1, (_HANDLE * 1)(event), False, 100) != 0:
                    api.CancelIoEx(handle, c.byref(ov))
                    # A cancellation request is not a completion notification.
                    api.GetOverlappedResult(handle, c.byref(ov), c.byref(size), True)
                    raise TimeoutError("Maimoller output timeout")
            _check(api.GetOverlappedResult(handle, c.byref(ov), c.byref(size), False))
            if size.value != len(buf):
                raise OSError("Incomplete Maimoller output")
            return True
        finally:
            _check(api.CloseHandle(event))

    def close(self):
        with self._lock:
            handles = self._file, self._done, self._wake
            self._file = self._done = self._wake = None
        failed = []
        for handle in handles:
            if handle:
                try:
                    _check(self._api.CloseHandle(handle))
                except Exception as exc:
                    failed.append(str(exc))
        if failed:
            raise _CleanupError("CloseHandle: " + "; ".join(failed))


class _Reader:
    """One physical device, with possible alternative mmlio interfaces."""

    def __init__(self, service, choices):
        self.service = service
        self.choices = choices
        self.cancel = threading.Event()
        self.filtered = False
        self.transport = None
        self.thread = threading.Thread(target=self.run, name=f"Cabinet{service.kind}Reader", daemon=True)

    def interrupt(self):
        with self.service._state:
            if self.cancel.is_set():
                return
            self.cancel.set()
            wake = getattr(self.transport, "interrupt", None)
        if wake:
            try:
                wake()
            except Exception as exc:
                self.service._error(exc)

    def run(self):
        s = self.service
        settle = s._config["release_settle_ms"] / 1000
        for candidate in self.choices:
            if self.cancel.is_set() or s._cancel.is_set():
                return
            transport = None
            connected = False
            try:
                transport = self.transport = s._factory(candidate)
                if self.cancel.is_set():
                    return
                device = transport.open()
                if self.cancel.is_set() or s._cancel.is_set():
                    return
                if device.player and s._config["player"] not in (0, device.player):
                    # A valid Feature for the other player is not an open
                    # failure. Don't keep probing it every hotplug interval.
                    self.filtered = True
                    return
                decode = s._decoder(device, transport)
                if self.cancel.is_set() or s._cancel.is_set():
                    return
                with s._state:
                    s._connected[device.path] = device
                    connected = True
                    if not s._failed:
                        s._last_error = ""
                self.source = device.profile
                with s._output_lock:
                    s._outputs[device.path] = (device.profile, transport)
                self.listen(decode, transport)
                return
            except Exception as exc:
                s._error(exc, fatal=isinstance(exc, _CleanupError))
                if connected:
                    return  # retry a disconnected device on the next scan
            finally:
                if transport is not None:
                    if connected:
                        with s._output_lock:
                            s._outputs.pop(device.path, None)
                    try:
                        if (transport.close() is False or getattr(transport, "is_open", False)
                                or getattr(transport, "close_confirmed", None) is False):
                            raise _CleanupError(f"{s.kind} closure not confirmed")
                    except Exception as exc:
                        s._error(exc, fatal=True)
                    finally:
                        self.transport = None
                        with s._state:
                            if connected:
                                s._connected.pop(device.path, None)
                            deadline = perf_counter() + settle
                            s._settle_until = max(s._settle_until, deadline)

    def listen(self, decode, transport):
        s = self.service
        source = (self.source,) if s._with_source else ()
        # Every connection starts with a fresh decoder and edge baseline.
        previous = {}
        while not self.cancel.is_set() and not s._cancel.is_set():
            report = transport.read(self.cancel)
            if report is None:
                return
            for bank, frame in decode(report):
                if self.cancel.is_set() or s._cancel.is_set():
                    return
                if frame is None:
                    continue
                old = previous.get(bank)
                previous[bank] = frame
                if old is None or old == frame:
                    continue
                try:
                    bindings = s._bindings
                    edges = frame.buttons & ~old.buttons
                    for bit, key in enumerate(RING_KEYS):
                        if edges & (1 << bit) and key in bindings:
                            if self.cancel.is_set() or s._cancel.is_set():
                                return
                            s._on_button(key, bindings[key], *source)
                    if self.cancel.is_set() or s._cancel.is_set():
                        return
                    if frame.select and not old.select:
                        s._on_button("select", "back", *source)
                    pressed = frame.touch & ~old.touch
                    if (pressed or (source and frame.touch != old.touch)) and not (
                            self.cancel.is_set() or s._cancel.is_set()):
                        s._on_touch(mask_to_zones(pressed), mask_to_zones(frame.touch), *source)
                except Exception:
                    log.exception("%s callback failed", s.kind)


class CabinetHIDService:
    """Serialize lifecycle operations independently of status and input callbacks.

    enumerate_devices returns HIDDevice objects. transport_factory(device) creates
    an unopened transport: open() -> resolved HIDDevice, read(cancel) -> bytes
    or None, optional thread-safe interrupt(), close() even after failed open.
    """

    kind = "HID"
    profiles = frozenset(spec[0] for spec in _DEVICES.values())
    reader_type = _Reader

    def _decoder(self, device, transport):
        if device.profile == "sega_io4":
            player = self._config["player"]
            banks = (0, 1) if not player else (player - 1,)
            return lambda report: ((bank, decode_sega_io4(report, bank)) for bank in banks)
        if device.profile == "npro_dx" and isinstance(transport, Win32HIDTransport):
            # ReadFile includes a report ID (possibly nonzero). Unlike raw
            # eight-byte WinUSB frames this is not a touch byte.
            return lambda data: ((0, decode_npro_dx(data[1:9] if len(data) >= 9 else data)),)
        decode = _DECODERS[device.profile]
        return lambda report: ((0, decode(report)),)

    def __init__(self, transport_factory=None, enumerate_devices=None):
        self._factory = transport_factory or Win32HIDTransport
        self._enumerate = enumerate_devices or _enumerate
        self._config = dict(DEFAULT_CONFIG["hid_input"], profiles=dict.fromkeys(self.profiles, True))
        self._bindings = DEFAULT_CONFIG["cabinet_buttons"]["bindings"]
        self._control = threading.RLock()
        self._state = threading.Lock()
        self._thread = None
        self._cancel = threading.Event()
        self._started = False
        self._connected = {}
        self._output_lock = threading.Lock()
        self._outputs = {}
        self._with_source = False
        self._readers = {}
        self._failed = False
        self._settle_until = 0.0
        self._released = True
        self._reason = self._last_error = ""

    def scan_supported_devices(self) -> list[dict]:
        # Do not probe with CreateFileW during a launch or a play session.
        try:
            devices = sorted(self._enumerate(), key=_priority)
        except _CleanupError as exc:
            self._error(exc, fatal=True)
            raise
        with self._state:
            return [self._connected.get(d.path, d).describe() for d in devices]

    def get_status(self) -> dict:
        with self._state:
            return dict(enabled=self._config["enabled"], connected=bool(self._connected),
                        connected_devices=[d.describe() for d in self._connected.values()],
                        released=self._released, release_reason=self._reason, last_error=self._last_error)

    def _error(self, exc, *, fatal=False):
        with self._state:
            if not self._failed:
                self._last_error = str(exc)
            if fatal:
                self._failed = True
                self._released = False
                self._cancel.set()

    def _send_output(self, profile, method, data):
        # Readers unpublish before close. Never hold _state across native I/O.
        errors = []
        sent = False
        with self._output_lock:
            if self._cancel.is_set():
                return False
            for name, transport in self._outputs.values():
                write = getattr(transport, method, None)
                if name == profile and write:
                    try:
                        if write(data) is not False:
                            sent = True
                    except OSError as exc:
                        errors.append(str(exc))
        if errors:
            raise OSError("; ".join(errors))
        return sent

    def send_maimoller_led(self, report):
        return self._send_output("maimoller", "write_output", report)

    def start(self, config, bindings, on_button, on_touch, *, paused=False, with_source=False):
        with self._control:
            if self._thread and not self._drain("restart"):
                raise RuntimeError(f"{self.kind} worker still active")
            self._started = True
            self._with_source = with_source
            self._on_button, self._on_touch = on_button, on_touch
            self.reload(config, bindings)
            if paused or not self._config["enabled"]:
                self._drain("startup_yield")
            else:
                self.resume()

    def reload(self, config, bindings=None) -> bool:
        with self._control:
            new = {**self._config, **config}
            profiles = {**self._config["profiles"], **config.get("profiles", {})}
            new["profiles"] = {k: profiles[k] for k in self.profiles}
            if bindings is not None:
                self._bindings = dict(bindings)
            if new == self._config:
                return True
            running = self._thread is not None and not self._cancel.is_set()
            drained = not running or self._drain("config_change")
            with self._state:
                self._config = new
            if drained and running and new["enabled"]:
                return self.resume()
            return drained

    def _drain(self, reason):
        # Internal lifecycle transitions must also accommodate a configured
        # settle interval longer than release_sync's default caller budget.
        return self.release_sync(reason, timeout=1.5 + self._config["release_settle_ms"] / 1000)

    def release_sync(self, reason: str, timeout: float = 1.5) -> bool:
        """Timeout inhibits reconnect; only a complete drain and settle permits launch."""
        deadline = perf_counter() + max(timeout, 0)
        if not self._control.acquire(timeout=max(timeout, 0)):
            return False
        try:
            with self._state:
                self._reason = reason
                self._released = False
                self._cancel.set()
                readers = list(self._readers.values())
            # A slow SetupAPI scan must not postpone cancellation of readers
            # already holding handles. Never join while holding _state.
            for reader in readers:
                reader.interrupt()
            thread = self._thread
            if thread is not None:
                thread.join(max(0, deadline - perf_counter()))
                if thread.is_alive():
                    self._error(TimeoutError(f"{self.kind} shutdown timed out"))
                    return False
                self._thread = None
            if self._failed:
                return False
            # Windows timers can wake slightly early. Never round a short
            # sleep up to a confirmed handoff, or start another full delay.
            until = min(deadline, self._settle_until)
            while (remaining := until - perf_counter()) > 0:
                time.sleep(remaining)
            if self._settle_until > deadline or (timeout > 0 and perf_counter() > deadline):
                self._error(TimeoutError(f"{self.kind} settle timed out"))
                return False
            with self._state:
                if self._failed:
                    return False
                self._released = True
                if self._last_error in (f"{self.kind} shutdown timed out", f"{self.kind} settle timed out"):
                    self._last_error = ""
                return True
        finally:
            self._control.release()

    def resume(self) -> bool:
        with self._control:
            if self._failed:
                return False
            if not self._started or not self._config["enabled"]:
                return True
            if self._thread and not self._cancel.is_set() and self._thread.is_alive():
                return True
            if self._thread or self._settle_until > perf_counter():
                if not self._drain(self._reason):
                    return False
            with self._state:
                if self._failed:
                    return False
                self._cancel.clear()
                self._released = False
                self._reason = self._last_error = ""
            thread = threading.Thread(target=self._watch, name=f"Cabinet{self.kind}", daemon=True)
            thread.start()
            self._thread = thread
            return True

    def stop(self) -> bool:
        with self._control:
            self._started = False
            return self._drain("stop")

    def _candidates(self):
        return self._enumerate()

    def _groups(self):
        groups = {}
        config = self._config
        for d in sorted(self._candidates(), key=_priority):
            if not config["profiles"].get(d.profile):
                continue
            if d.player and config["player"] not in (0, d.player):
                continue
            # Never collapse two identical IO4s by VID/PID.
            key = d.container if d.profile == "maimoller" and d.container else d.path
            groups.setdefault(key, []).append(d)
        return groups

    def _watch(self):
        # Joining this supervisor covers enumeration, every in-flight open
        # (including synchronous HidD_GetFeature), read, and rollback/close.
        readers = self._readers
        try:
            while not self._cancel.is_set():
                try:
                    groups = self._groups()
                except Exception as exc:
                    self._error(exc, fatal=isinstance(exc, _CleanupError))
                    groups = {}
                for key, reader in list(readers.items()):
                    if not reader.thread.is_alive():
                        if reader.filtered and reader.choices == groups.get(key):
                            continue
                        reader.thread.join()
                        with self._state:
                            del readers[key]
                    elif reader.choices != groups.get(key) and not reader.cancel.is_set():
                        reader.interrupt()
                for key, choices in groups.items():
                    if key not in readers:
                        reader = self.reader_type(self, choices)
                        with self._state:
                            if self._cancel.is_set():
                                break
                            reader.thread.start()
                            readers[key] = reader
                self._cancel.wait(self._config["hotplug_interval_ms"] / 1000)
        finally:
            for reader in readers.values():
                reader.interrupt()
            for reader in readers.values():
                reader.thread.join()
            with self._state:
                readers.clear()
