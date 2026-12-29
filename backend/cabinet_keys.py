"""Cabinet ring input with optional Windows key suppression and polling fallback."""

import ctypes as c
from ctypes import wintypes as w
import logging
from queue import Empty, SimpleQueue
import sys
import threading
import time
from collections.abc import Callable

from . import win32_ops

log = logging.getLogger(__name__)
WH_KEYBOARD_LL, WM_QUIT = 13, 0x12
_WM_RELOAD = 0x8000  # WM_APP, private to the hook thread
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
LLKHF_INJECTED, LLKHF_ALTDOWN = 0x10, 0x20
_TYPING_KEYS = {8, 32, *range(0x30, 0x3A), *range(0x41, 0x5B),
                *range(0xBA, 0xC1), *range(0xDB, 0xE0), 0xE2}
VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x11, 0x12, 0x5B, 0x5C
_MODIFIERS = (0x10, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN, *range(0xA0, 0xA6))
_SIDED_MODIFIERS = (VK_LWIN, VK_RWIN, *range(0xA0, 0xA6))
_KEYS = {"enter": 13, "escape": 27, "space": 32,
         "left": 37, "up": 38, "right": 39, "down": 40}
_KEYS.update({f"f{i}": 0x6F + i for i in range(1, 13)})
_KEYS.update({k.lower(): ord(k) for k in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})


class _KeyboardEvent(c.Structure):
    _fields_ = [("vkCode", w.DWORD), ("scanCode", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", c.c_size_t)]


_user = None
if sys.platform == "win32":
    _user = c.WinDLL("user32", use_last_error=True)
    _kernel = c.WinDLL("kernel32")
    _hook_proc = c.WINFUNCTYPE(c.c_ssize_t, c.c_int, w.WPARAM, w.LPARAM)
    _bind = win32_ops._bind
    _bind(_kernel, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)
    _bind(_user, "SetWindowsHookExW", w.HANDLE, c.c_int, _hook_proc, w.HMODULE, w.DWORD)
    _bind(_user, "UnhookWindowsHookEx", w.BOOL, w.HANDLE)
    _bind(_user, "CallNextHookEx", c.c_ssize_t, w.HANDLE, c.c_int, w.WPARAM, w.LPARAM)
    _bind(_user, "PostThreadMessageW", w.BOOL, w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
    _bind(_user, "PeekMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
    _bind(_user, "GetMessageW", c.c_int, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
    _bind(_user, "TranslateMessage", w.BOOL, c.POINTER(w.MSG))
    _bind(_user, "DispatchMessageW", c.c_ssize_t, c.POINTER(w.MSG))


def key_to_vk(key: str) -> int:
    if isinstance(key, str) and key.isascii():
        vk = _KEYS.get(key.strip().lower())
        if vk is not None:
            return vk
    raise ValueError(f"Unsupported cabinet key: {key!r}")


class CabinetKeyListener:
    def __init__(self, poll_interval: float = 0.015,
                 is_vk_down: Callable[[int], bool] | None = None):
        if poll_interval <= 0:
            raise ValueError("Polling interval must be positive")
        self._interval = poll_interval
        self._native = is_vk_down is None and _user is not None
        self._down = win32_ops.is_vk_down if is_vk_down is None else is_vk_down
        self._stop = threading.Event()
        self._thread = None
        self._dispatcher = None
        self._hook_tid = None
        self._lock = threading.Lock()
        self._bindings = {}
        self._pressed = set()
        self._swallowed = set()
        self._swallow_keys = True
        self._typing_yield_until = 0.0
        self._capture = (False, False, 0.0)
        self._modifiers = set()
        self._held = set()

    def reload(self, bindings: dict[str, str], swallow_keys: bool = True):
        self._set_bindings(bindings, swallow_keys, initial=False)
        if not swallow_keys:
            self._wake_hook(_WM_RELOAD)

    def _set_bindings(self, bindings: dict[str, str], swallow_keys: bool, *, initial: bool):
        compiled = {}
        for key, action in bindings.items():
            try:
                compiled[key_to_vk(key)] = (key, action)
            except ValueError:
                log.warning("Ignoring unsupported cabinet key %r", key)
        with self._lock:
            previous = set() if initial else self._bindings.keys()
            current = compiled.keys()
            # Preserve pending edges on retained keys; baseline only new keys.
            held = {vk for vk in current - previous if self._down(vk)}
            self._pressed = (self._pressed & previous & current) | held
            self._bindings = compiled
            self._swallow_keys = swallow_keys
            if initial:
                self._held = held.copy()
                self._swallowed.clear()
                self._typing_yield_until = 0.0

    def start(self, bindings: dict[str, str], should_capture: Callable[[], bool],
              on_press: Callable[[str, str], None],
              is_own_foreground: Callable[[], bool] | None = None,
              swallow_keys: bool = True):
        """Capture and foreground predicates are sampled outside the hook callback."""
        self.stop()
        self._set_bindings(bindings, swallow_keys, initial=True)
        self._stop.clear()
        self._dispatcher = None
        self._thread = threading.Thread(
            target=self._run, args=(should_capture, on_press, is_own_foreground),
            name="CabinetKeys", daemon=True)
        self._thread.start()

    def _wake_hook(self, message):
        tid = self._hook_tid
        if tid is not None and not _user.PostThreadMessageW(tid, message, 0, 0):
            if self._hook_tid == tid:
                raise c.WinError(c.get_last_error())

    def stop(self):
        self._stop.set()
        self._wake_hook(WM_QUIT)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join()
        if self._dispatcher and self._dispatcher is not threading.current_thread():
            self._dispatcher.join()
        self._swallowed.clear()
        self._held.clear()
        self._pressed.clear()
        self._modifiers.clear()
        self._capture = (False, False, 0.0)

    def _handle_ll_event(self, msg: int, vk: int, flags: int,
                         should_capture: Callable[[], bool],
                         is_own_foreground: Callable[[], bool] | None,
                         now: float | None = None, *, native=False) -> tuple[bool, tuple[str, str] | None]:
        if flags & LLKHF_INJECTED or msg not in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
            return False, None
        keyup = msg in (WM_KEYUP, WM_SYSKEYUP)
        if vk in _MODIFIERS:
            if keyup:
                self._modifiers.discard(vk)
            else:
                self._modifiers.add(vk)
            return False, None
        # Ownership is fixed at the physical down edge. Reload, modifier
        # changes and lost capture must not split a down/repeat/up sequence.
        if keyup:
            self._held.discard(vk)
            swallowed = vk in self._swallowed
            self._swallowed.discard(vk)
            return swallowed and (native or should_capture()), None
        if vk in self._held:
            return vk in self._swallowed, None
        if native:
            self._held.add(vk)
        binding = self._bindings.get(vk)
        if binding is None and vk not in _TYPING_KEYS:
            return False, None
        now = time.monotonic() if now is None else now
        if native:
            capture, own, expires = self._capture
            if now >= expires:
                return False, None
            modified = self._modifiers or flags & LLKHF_ALTDOWN
        else:
            capture = should_capture()
            own = is_own_foreground is None or is_own_foreground()
            modified = self._modifiers or self._modified(flags)
        if not capture or modified:
            return False, None
        if binding is None:
            if not own:
                self._typing_yield_until = now + 5.0
            return False, None
        if not own and now < self._typing_yield_until:
            return False, None
        self._held.add(vk)
        swallow = self._swallow_keys
        if swallow:
            self._swallowed.add(vk)
        return swallow, binding

    def _modified(self, flags=0):
        return bool(flags & LLKHF_ALTDOWN) or any(self._down(vk) for vk in _MODIFIERS)

    def _poll(self, should_capture, on_press):
        with self._lock:
            bindings = self._bindings
            pressed = {vk for vk in bindings if self._down(vk)}
            edges = pressed - self._pressed
            self._pressed = pressed
        if not edges or self._modified():
            return
        for vk, (key, action) in bindings.items():
            if vk in edges and should_capture() and bindings is self._bindings:
                on_press(key, action)

    def _sample_capture(self, should_capture, is_own_foreground):
        started = time.monotonic()
        try:
            capture = should_capture()
            own = is_own_foreground is None or (capture and is_own_foreground())
            self._capture = (capture, own, started + 0.100)
        except Exception:
            self._capture = (False, False, 0.0)
            log.exception("Cannot sample cabinet capture")

    def _dispatch(self, events, on_press, should_capture, is_own_foreground):
        while not self._stop.is_set():
            try:
                edge = events.get(timeout=self._interval)
            except Empty:
                if self._hook_tid is not None:
                    self._sample_capture(should_capture, is_own_foreground)
                continue
            if edge is None or self._stop.is_set():
                return
            try:
                if edge == _WM_RELOAD:
                    self._wake_hook(_WM_RELOAD)
                else:
                    bindings, vk, binding = edge
                    if should_capture() and bindings is self._bindings and bindings.get(vk) == binding:
                        on_press(*binding)
            except Exception:
                log.exception("Cabinet button dispatch failed")

    def _listen(self, events, should_capture, on_press, is_own_foreground):
        self._sample_capture(should_capture, is_own_foreground)
        self._modifiers = {vk for vk in _SIDED_MODIFIERS if self._down(vk)}
        self._held = {vk for vk in self._bindings if self._down(vk)}

        @_hook_proc
        def callback(code, msg, data):
            if code == 0 and data and not self._stop.is_set():
                try:
                    key = _KeyboardEvent.from_address(data)
                    bindings = self._bindings
                    swallow, edge = self._handle_ll_event(
                        msg, key.vkCode, key.flags, None, None, native=True)
                    if edge is not None:
                        events.put((bindings, key.vkCode, edge))
                    if swallow and not self._swallow_keys and not self._swallowed:
                        events.put(_WM_RELOAD)
                    if swallow:
                        return 1
                except Exception:
                    # Fail open; never perform logging I/O from the keyboard hook.
                    pass
            return _user.CallNextHookEx(None, code, msg, data)

        msg = w.MSG()
        # Create the message queue before publishing the ID to stop()/reload().
        _user.PeekMessageW(c.byref(msg), None, 0, 0, 0)
        hook = _user.SetWindowsHookExW(WH_KEYBOARD_LL, callback, _kernel.GetModuleHandleW(None), 0)
        if not hook:
            raise c.WinError(c.get_last_error())
        try:
            if self._dispatcher is None:
                self._dispatcher = threading.Thread(
                    target=self._dispatch, args=(events, on_press, should_capture, is_own_foreground),
                    name="CabinetKeyDispatch", daemon=True)
                self._dispatcher.start()
            self._hook_tid = threading.get_native_id()
            while not self._stop.is_set() and (self._swallow_keys or self._swallowed):
                result = _user.GetMessageW(c.byref(msg), None, 0, 0)
                if result == -1:
                    raise c.WinError(c.get_last_error())
                if not result:
                    self._stop.set()
                    break
                if msg.message == _WM_RELOAD:
                    continue
                _user.TranslateMessage(c.byref(msg))
                _user.DispatchMessageW(c.byref(msg))
        finally:
            self._hook_tid = None
            _user.UnhookWindowsHookEx(hook)
            with self._lock:
                self._pressed = self._held.intersection(self._bindings)
            self._swallowed.clear()

    def _run(self, should_capture, on_press, is_own_foreground):
        events = SimpleQueue()
        use_hook = self._native
        try:
            while not self._stop.is_set():
                if use_hook and self._swallow_keys:
                    try:
                        self._listen(events, should_capture, on_press, is_own_foreground)
                    except OSError:
                        log.warning("Keyboard hook unavailable; using polling", exc_info=True)
                        use_hook = False
                    continue
                if self._stop.wait(self._interval):
                    break
                if use_hook and self._swallow_keys:
                    continue
                try:
                    self._poll(should_capture, on_press)
                except Exception:
                    log.exception("Cabinet key polling failed")
        finally:
            events.put(None)
