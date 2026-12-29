"""Poll WinMM joystick button levels without opening an exclusive device handle."""

import ctypes
import logging
import os
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)
_RING_KEYS = ("w", "e", "d", "c", "x", "z", "a", "q")
_JOY_RETURNBUTTONS = 0x80


class _JOYINFOEX(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in (
        "dwSize", "dwFlags", "dwXpos", "dwYpos", "dwZpos", "dwRpos", "dwUpos",
        "dwVpos", "dwButtons", "dwButtonNumber", "dwPOV", "dwReserved1", "dwReserved2",
    )]


def _winmm_reader():
    if os.name != "nt":
        return None
    try:
        get_pos = ctypes.WinDLL("winmm").joyGetPosEx
    except (OSError, AttributeError):
        return None
    get_pos.argtypes = (ctypes.c_uint, ctypes.POINTER(_JOYINFOEX))
    get_pos.restype = ctypes.c_uint

    def read(joy_id: int) -> int | None:
        info = _JOYINFOEX(dwSize=ctypes.sizeof(_JOYINFOEX), dwFlags=_JOY_RETURNBUTTONS)
        if get_pos(joy_id, ctypes.byref(info)) != 0:
            return None
        return info.dwButtons

    return read


class CabinetIOListener:
    """joy_reader(id) returns a button mask, or None for a disconnected device."""

    def __init__(self, poll_interval: float = 0.008,
                 joy_reader: Callable[[int], int | None] | None = None):
        if poll_interval <= 0:
            raise ValueError("Polling interval must be positive")
        self._interval = poll_interval
        self._read = joy_reader if joy_reader is not None else _winmm_reader()
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._enabled = False
        self._bindings = {}
        self._pressed = {}

    def start(self, bindings: dict[str, str], should_capture: Callable[[], bool],
              on_button: Callable[[str, str], None], *, enabled: bool = True) -> None:
        self.stop()
        self.reload(bindings, enabled=enabled)
        if self._read is None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(should_capture, on_button),
                                        name="CabinetIO", daemon=True)
        self._thread.start()

    def reload(self, bindings: dict[str, str], *, enabled: bool = True) -> None:
        with self._lock:
            self._bindings = dict(bindings)
            self._enabled = enabled
            if not enabled:
                self._pressed.clear()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join()
        with self._lock:
            self._pressed.clear()

    def _idle(self) -> float:
        with self._lock:
            self._pressed.clear()
        return 0.04

    def _poll(self, should_capture, on_button) -> float:
        with self._lock:
            bindings = self._bindings
            enabled = self._enabled
        # Guard callbacks can take the same guard lock as a config reload.
        # Never invoke them with the listener lock held.
        if not enabled or self._read is None or not should_capture():
            return self._idle()

        current = {}
        for joy_id in range(16):
            if self._stop.is_set() or bindings is not self._bindings:
                return self._interval
            mask = self._read(joy_id)
            if mask is not None:
                current[joy_id] = mask
        with self._lock:
            if bindings is not self._bindings:
                return self._interval
            previous, self._pressed = self._pressed, current

        for joy_id, pressed in current.items():
            # First sample after startup, resume or reconnect is a baseline.
            edges = pressed & ~previous.get(joy_id, pressed)
            if not edges:
                continue
            for bit, key in enumerate(_RING_KEYS):
                if not (edges & (1 << bit)) or key not in bindings:
                    continue
                if not should_capture():
                    return self._idle()
                if self._stop.is_set() or bindings is not self._bindings:
                    return self._interval
                on_button(key, bindings[key])
        return self._interval

    def _run(self, should_capture, on_button):
        while not self._stop.is_set():
            try:
                delay = self._poll(should_capture, on_button)
            except Exception:
                log.exception("Cabinet IO polling failed")
                delay = self._idle()
            self._stop.wait(delay)
