"""Register global shortcuts on a dedicated Windows message thread."""
import ctypes as c
from ctypes import wintypes as w
import sys
import threading
from collections.abc import Callable

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 1, 2, 4, 8, 0x4000
WM_QUIT, WM_HOTKEY = 0x12, 0x312
_MODS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT,
         "win": MOD_WIN, "norepeat": MOD_NOREPEAT}
_KEYS = {"space": 32, "tab": 9, "home": 36, "end": 35, "escape": 27, "esc": 27}
_KEYS.update({f"f{i}": 0x6F + i for i in range(1, 13)})
_KEYS.update({k.lower(): ord(k) for k in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})

_user = None
if sys.platform == "win32":
    _user = c.WinDLL("user32", use_last_error=True)
    _tid = c.WinDLL("kernel32").GetCurrentThreadId
    _tid.argtypes, _tid.restype = [], w.DWORD
    _user.RegisterHotKey.argtypes = [w.HWND, c.c_int, w.UINT, w.UINT]
    _user.UnregisterHotKey.argtypes = [w.HWND, c.c_int]
    _user.PostThreadMessageW.argtypes = [w.DWORD, w.UINT, w.WPARAM, w.LPARAM]
    _user.GetMessageW.argtypes = [c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT]
    _user.PeekMessageW.argtypes = [*_user.GetMessageW.argtypes, w.UINT]


def parse_hotkey(combo: str) -> tuple[int, int]:
    if not isinstance(combo, str):
        raise ValueError("Expected a hotkey string")
    *mods, key = [part.strip().lower() for part in combo.split("+")]
    if key not in _KEYS or len(set(mods)) != len(mods):
        raise ValueError(f"Invalid hotkey: {combo}")
    mask = MOD_NOREPEAT
    for mod in mods:
        if mod not in _MODS:
            raise ValueError(f"Unknown modifier: {mod}")
        mask |= _MODS[mod]
    return mask, _KEYS[key]


class HotkeyManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._thread = None
        self._callback = None
        self._status = {}

    def start(self, bindings: dict[str, str], callback: Callable[[str], None]) -> dict[str, bool]:
        with self._lock:
            self.stop()
            self._callback = callback
            self._status = dict.fromkeys(bindings, False)
            if _user is not None and bindings:
                ready = threading.Event()
                self._thread = threading.Thread(
                    target=self._listen, args=(bindings.copy(), callback, ready),
                    daemon=True, name="CabDockHotkeys")
                self._thread.start()
                ready.wait()
            return self.get_status()

    def reload(self, bindings: dict[str, str]) -> dict[str, bool]:
        with self._lock:
            if self._callback is None:
                raise RuntimeError("Call start before reload")
            return self.start(bindings, self._callback)

    def get_status(self) -> dict[str, bool]:
        with self._lock:
            return self._status.copy()

    def stop(self) -> None:
        with self._lock:
            thread = self._thread
            if thread and thread.is_alive():
                if not _user.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0):
                    if thread.is_alive():
                        raise c.WinError(c.get_last_error())
                thread.join()
            self._thread = None
            self._status = {}

    def _listen(self, bindings, callback, ready):
        registered = {}
        try:
            self._thread_id = _tid()
            msg = w.MSG()
            # Ensure the queue exists before exposing the thread to stop().
            _user.PeekMessageW(c.byref(msg), None, 0, 0, 0)
            for idx, (action, combo) in enumerate(bindings.items(), 1):
                try:
                    mask, vk = parse_hotkey(combo)
                except ValueError:
                    continue
                if _user.RegisterHotKey(None, idx, mask, vk):
                    registered[idx] = action
                    self._status[action] = True
            ready.set()
            while _user.GetMessageW(c.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in registered:
                    # Callbacks may themselves stop/reload the message thread.
                    threading.Thread(target=callback, args=(registered[msg.wParam],),
                                     daemon=True).start()
        finally:
            for idx in registered:
                _user.UnregisterHotKey(None, idx)
            self._status = dict.fromkeys(bindings, False)
            ready.set()
