"""HDX / maimai DX serial touch input. Only the worker owns the COM handle."""

import ctypes as c
import logging
import re
import sys
import threading
import time
from collections.abc import Callable

from .config import DEFAULT_CONFIG

log = logging.getLogger(__name__)

TOUCH_ZONES = (
    "A1", "A2", "A3", "A4", "A5",
    "A6", "A7", "A8", "B1", "B2",
    "B3", "B4", "B5", "B6", "B7",
    "B8", "C1", "C2", "D1", "D2",
    "D3", "D4", "D5", "D6", "D7",
    "D8", "E1", "E2", "E3", "E4",
    "E5", "E6", "E7", "E8",
)
_ZONE_MASK = (1 << len(TOUCH_ZONES)) - 1


def parse_touch_frames(buf: bytearray) -> list[int]:
    """Consume complete packets and junk, retaining only a possible split packet."""
    frames = []
    pos = 0
    while (pos := buf.find(b"(", pos)) != -1:
        if len(buf) - pos < 9:
            break
        # HDX raw 5-bit values and mai_pico's 0x40-prefixed encoding.
        # A stray opening delimiter inside a damaged packet belongs to the
        # next packet; do not turn punctuation/noise into phantom presses.
        if buf[pos + 8] != 0x29 or any(b & 0xA0 for b in buf[pos+1:pos+8]):
            pos += 1
            continue
        mask = 0
        for offset in range(7, 0, -1):
            mask = (mask << 5) | (buf[pos + offset] & 0x1F)
        frames.append(mask & _ZONE_MASK)
        pos += 9
    if pos == -1:
        buf.clear()
    else:
        del buf[:pos]
    return frames


def mask_to_zones(mask: int) -> list[str]:
    return [name for i, name in enumerate(TOUCH_ZONES) if mask & (1 << i)]


def list_serial_ports() -> list[str]:
    if sys.platform != "win32":
        return []
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            ports = set()
            for i in range(winreg.QueryInfoKey(key)[1]):
                value = winreg.EnumValue(key, i)[1]
                if isinstance(value, str) and re.fullmatch(r"COM[0-9]+", value, re.I):
                    ports.add(value.upper())
        return sorted(ports, key=lambda port: int(port[3:]))
    except OSError:
        return []


_DWORD = c.c_uint32
_HANDLE = c.c_void_p


class DCB(c.Structure):
    _fields_ = [
        ("DCBlength", _DWORD), ("BaudRate", _DWORD),
        ("fBinary", _DWORD, 1), ("fParity", _DWORD, 1),
        ("fOutxCtsFlow", _DWORD, 1), ("fOutxDsrFlow", _DWORD, 1),
        ("fDtrControl", _DWORD, 2), ("fDsrSensitivity", _DWORD, 1),
        ("fTXContinueOnXoff", _DWORD, 1), ("fOutX", _DWORD, 1),
        ("fInX", _DWORD, 1), ("fErrorChar", _DWORD, 1),
        ("fNull", _DWORD, 1), ("fRtsControl", _DWORD, 2),
        ("fAbortOnError", _DWORD, 1), ("fDummy2", _DWORD, 17),
        ("wReserved", c.c_uint16), ("XonLim", c.c_uint16), ("XoffLim", c.c_uint16),
        ("ByteSize", c.c_ubyte), ("Parity", c.c_ubyte), ("StopBits", c.c_ubyte),
        ("XonChar", c.c_char), ("XoffChar", c.c_char), ("ErrorChar", c.c_char),
        ("EofChar", c.c_char), ("EvtChar", c.c_char), ("wReserved1", c.c_uint16),
    ]


class COMMTIMEOUTS(c.Structure):
    _fields_ = [
        ("ReadIntervalTimeout", _DWORD),
        ("ReadTotalTimeoutMultiplier", _DWORD),
        ("ReadTotalTimeoutConstant", _DWORD),
        ("WriteTotalTimeoutMultiplier", _DWORD),
        ("WriteTotalTimeoutConstant", _DWORD),
    ]


def _kernel32():
    if sys.platform != "win32":
        raise OSError("Win32 serial ports require Windows")
    dll = c.WinDLL("kernel32", use_last_error=True)
    dll.CreateFileW.argtypes = [c.c_wchar_p, _DWORD, _DWORD, c.c_void_p,
                                _DWORD, _DWORD, _HANDLE]
    dll.CreateFileW.restype = _HANDLE
    io_args = [_HANDLE, c.c_void_p, _DWORD, c.POINTER(_DWORD), c.c_void_p]
    for func, args in (
        (dll.SetCommState, [_HANDLE, c.POINTER(DCB)]),
        (dll.SetCommTimeouts, [_HANDLE, c.POINTER(COMMTIMEOUTS)]),
        (dll.ReadFile, io_args), (dll.WriteFile, io_args),
        (dll.PurgeComm, [_HANDLE, _DWORD]), (dll.CloseHandle, [_HANDLE]),
    ):
        func.argtypes = args
        func.restype = c.c_int32
    return dll


def _check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


class Win32SerialTransport:
    def __init__(self, port: str, baudrate: int):
        self.port = port
        self.baudrate = baudrate
        self._handle = None
        self._api = None
        # None until a close is attempted (including rollback inside open).
        self.close_confirmed = None

    @property
    def is_open(self) -> bool:
        return self._handle is not None

    def open(self):
        if self.is_open:
            return
        if not re.fullmatch(r"COM[1-9][0-9]{0,2}", self.port, re.I):
            raise ValueError("Invalid COM port")
        self.close_confirmed = None
        self._api = _kernel32()
        # GENERIC_READ | GENERIC_WRITE, exclusive, OPEN_EXISTING, synchronous.
        handle = self._api.CreateFileW("\\\\.\\" + self.port, 0xC0000000, 0, None, 3, 0, None)
        _check(handle != _HANDLE(-1).value)
        self._handle = handle
        try:
            # Zeroed flow-control flags; distinct XON/XOFF chars required by SetCommState.
            state = DCB(DCBlength=c.sizeof(DCB), BaudRate=self.baudrate,
                        fBinary=1, fDtrControl=1, fRtsControl=1,
                        ByteSize=8, Parity=0, StopBits=0, XonChar=b"\x11", XoffChar=b"\x13")
            _check(self._api.SetCommState(handle, c.byref(state)))
            timeouts = COMMTIMEOUTS(10, 0, 40, 0, 100)
            _check(self._api.SetCommTimeouts(handle, c.byref(timeouts)))
        except Exception:
            self.close()
            raise

    def _require_handle(self):
        if not self.is_open:
            raise OSError("Serial port is closed")
        return self._handle

    def write(self, data: bytes):
        handle = self._require_handle()
        written = _DWORD()
        _check(self._api.WriteFile(handle, data, len(data), c.byref(written), None))
        if written.value != len(data):
            raise TimeoutError("Incomplete serial write")

    def read(self, size: int) -> bytes:
        handle = self._require_handle()
        buf = c.create_string_buffer(size)
        received = _DWORD()
        _check(self._api.ReadFile(handle, buf, size, c.byref(received), None))
        return buf.raw[:received.value]

    def purge(self):
        handle = self._require_handle()
        _check(self._api.PurgeComm(handle, 0x000C))  # PURGE_TXCLEAR | PURGE_RXCLEAR

    def discard_input(self):
        _check(self._api.PurgeComm(self._require_handle(), 0x0008))  # PURGE_RXCLEAR

    def close(self):
        if self.is_open:
            self.close_confirmed = False
            try:
                _check(self._api.CloseHandle(self._handle))
                self.close_confirmed = True
            finally:
                self._handle = None


class TouchSerialListener:
    """The factory takes (port, baudrate) and returns an unopened transport."""

    def __init__(self, transport_factory=None, settle_delay: float = 0.12,
                 debounce_ms: float = 35.0, retry_interval: float = 2.0,
                 clock=time.monotonic, *, baseline_first_frame=False):
        self._factory = transport_factory or Win32SerialTransport
        self._settle = max(0.0, settle_delay)
        self._debounce = debounce_ms / 1000
        self._retry = retry_interval
        self._clock = clock
        self._cv = threading.Condition()
        self._thread = None
        # Non-None from BEFORE open until AFTER close and USB-CDC settling.
        self._session = None
        self._stopping = False
        self._config = DEFAULT_CONFIG["touch_sensor"].copy()
        self._connected = False
        self._close_failed = False
        self._halt_failed = False
        self._released = False
        self._reason = ""
        self._error = ""
        self._active = 0
        self._baseline_first_frame = baseline_first_frame
        self._last_frame_port = None

    def start(self, config: dict, should_emit: Callable[[], bool],
              on_touch: Callable[[dict], None]):
        if self._thread is not None:
            self.stop()
            if self._thread is not None:
                raise RuntimeError("Serial worker still active")
        with self._cv:
            self._config = DEFAULT_CONFIG["touch_sensor"].copy()
            self.reload(config)
            self._stopping = self._released = False
            self._reason = ""
            self._thread = threading.Thread(target=self._run, args=(should_emit, on_touch),
                                            name="TouchSerial", daemon=True)
            self._thread.start()

    def reload(self, config: dict):
        """Accept either the touch_sensor section or a full application config."""
        with self._cv:
            old = self._config
            new = {**old, **config.get("touch_sensor", config)}
            new["port"] = new["port"].upper()
            self._config = new
            changed = (old["port"], old["baudrate"]) != (new["port"], new["baudrate"])
            session = self._session
            if changed or not new["enabled"]:
                self._active = 0
                if session is not None:
                    session.set()
            self._cv.notify_all()
            if session is not None and session.is_set() and not self._on_worker() and not self._released:
                # The worker owns the old session until cleanup completes.
                # Never hold the guard's handoff lock indefinitely on a driver.
                if not self._cv.wait_for(lambda: self._session is not session, timeout=2.0):
                    self._error = "Serial reconfiguration timed out"

    def _on_worker(self):
        return threading.current_thread() is self._thread

    def release_sync(self, timeout: float = 2.0, reason: str = "") -> bool:
        """Only True authorizes handoff. A timeout leaves reconnect inhibited."""
        with self._cv:
            self._released = True
            self._reason = reason
            self._active = 0
            if self._session is not None:
                self._session.set()
            self._cv.notify_all()
            if self._on_worker():
                return False  # A callback cannot wait for its own worker.
            done = self._cv.wait_for(lambda: self._session is None or not self._released,
                                     timeout=timeout)
            return (done and self._released and not self._connected
                    and not self._close_failed and not self._halt_failed)

    def resume(self):
        with self._cv:
            self._released = False
            self._reason = ""
            self._cv.notify_all()

    def stop(self, timeout=2.0):
        with self._cv:
            self._stopping = True
            thread = self._thread
            self._cv.notify_all()
        deadline = time.perf_counter() + timeout
        released = self.release_sync(timeout=timeout, reason="stop")
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0, deadline - time.perf_counter()))
            with self._cv:
                if thread.is_alive():
                    self._error = "Serial shutdown timed out"
                    return False
                if self._thread is thread:
                    self._thread = None
        return released

    def get_status(self) -> dict:
        with self._cv:
            return {
                "enabled": self._config["enabled"], "port": self._config["port"],
                "baudrate": self._config["baudrate"], "connected": self._connected,
                "released": (self._released and self._session is None and not self._connected
                             and not self._close_failed and not self._halt_failed),
                "release_reason": self._reason,
                "last_error": self._error, "active_zones": mask_to_zones(self._active),
            }

    def _run(self, should_emit, on_touch):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._stopping or (
                    not self._released and not self._close_failed
                    and self._config["enabled"] and self._config["port"]))
                if self._stopping:
                    return
                config = self._config
                self._session = cancel = threading.Event()

            transport = None
            try:
                transport = self._factory(config["port"], config["baudrate"])
                if not cancel.is_set():
                    transport.open()
                    with self._cv:
                        self._connected = True
                        self._halt_failed = False
                        self._error = ""
                    if not cancel.is_set():
                        # Passive mode still needs a clean RX queue. A failed
                        # purge invalidates this session, not just the handshake.
                        transport.purge()
                        if config["send_stat_on_open"]:
                            self._handshake(transport, cancel)
                    self._listen(transport, cancel, should_emit, on_touch, config["port"])
            except Exception as exc:
                with self._cv:
                    self._error = str(exc)
            finally:
                if transport is not None:
                    self._disconnect(transport)
                with self._cv:
                    self._session = None
                    self._cv.notify_all()
                    if not cancel.is_set() and not self._stopping:
                        self._cv.wait(self._retry)

    def _best_effort(self, operation, *args) -> bool:
        try:
            operation(*args)
            return True
        except Exception as exc:
            with self._cv:
                self._error = str(exc)
            return False

    def _handshake(self, transport, cancel):
        if cancel.is_set():
            return
        for command in (b"{HALT}", b"{RSET}", b"{STAT}"):
            if cancel.is_set():
                return
            self._best_effort(transport.write, command)
            if command != b"{STAT}":
                cancel.wait(0.020)

    def _disconnect(self, transport):
        with self._cv:
            self._active = 0
            halt = self._config["send_halt_on_close"]
            connected = self._connected
        try:
            opened = transport.is_open
            if opened and halt:
                if not self._best_effort(transport.write, b"{HALT}"):
                    with self._cv:
                        self._halt_failed = True
            transport.close()
            # A failed Win32 setup can already have called CloseHandle. Don't
            # mistake a cleared Python handle for a successful OS close.
            confirmed = getattr(transport, "close_confirmed", None)
            if transport.is_open or confirmed is False:
                raise OSError("Serial port closure not confirmed")
        except Exception as exc:
            # Do not claim a safe handoff or start another session on uncertain closure.
            with self._cv:
                self._close_failed = True
                self._error = str(exc)
            return
        with self._cv:
            self._connected = False
        if self._settle and (opened or connected or confirmed is True):
            time.sleep(self._settle)

    def _debounced(self, previous, mask, last_edge, now):
        changes = previous ^ mask
        while changes:
            bit = changes & -changes
            changes ^= bit
            if bit not in last_edge or now - last_edge[bit] >= self._debounce:
                previous ^= bit
                last_edge[bit] = now
        return previous

    def _listen(self, transport, cancel, should_emit, on_touch, port):
        # Legacy consumers expect a press on a fresh device. A reconnect to
        # a previously sampled port must never replay a held contact.
        baseline_pending = self._baseline_first_frame or self._last_frame_port == port
        buf = bytearray()
        last_edge = {}
        latest = 0
        last_frame = last_data = self._clock()
        while not cancel.is_set():
            # Don't wait for a batch of frames before timestamping the first edge.
            data = transport.read(9)
            if cancel.is_set():
                return
            now = self._clock()
            if now - last_data > 0.25:
                buf.clear()
            if data:
                last_data = now
            buf.extend(data)
            frames = parse_touch_frames(buf)
            if frames:
                last_frame = now
            elif self._config["send_stat_on_open"] and now - last_frame >= 5:
                raise TimeoutError("No valid serial touch frames; reconnecting")
            # On a read timeout reconsider a suppressed edge even if no new
            # packet arrived. A short bounce back to the old mask cancels it.
            for mask in frames or (latest,):
                if cancel.is_set():
                    return
                if not should_emit():
                    buf.clear()
                    last_edge.clear()
                    latest = 0
                    with self._cv:
                        self._active = 0
                    break
                latest = mask
                now = self._clock()
                with self._cv:
                    if cancel.is_set():
                        return
                    if frames:
                        self._last_frame_port = port
                        if baseline_pending:  # Not a timeout or partial packet.
                            self._active = mask
                            baseline_pending = False
                            continue
                    previous = self._active
                    self._active = active = self._debounced(previous, mask, last_edge, now)
                if active != previous and not cancel.is_set():
                    try:
                        on_touch({"type": "touch_event",
                                  "pressed": mask_to_zones(active & ~previous),
                                  "released": mask_to_zones(previous & ~active),
                                  "active": mask_to_zones(active)})
                    except Exception:
                        log.exception("Touch callback failed")
            if not data:
                cancel.wait(0.001)
