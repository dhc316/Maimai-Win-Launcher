"""Windows desktop entry point. Run with --headless for a loopback API only."""

import argparse
import atexit
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import signal
import socket
import sys
import threading
import time
from contextlib import nullcontext
from ctypes import wintypes
from pathlib import Path

import uvicorn

from backend import win32_ops
from backend.autostart import ConfiguredAutostart
from backend.cabinet_io import CabinetIOListener
from backend.cabinet_keys import CabinetKeyListener
from backend.config import ConfigManager
from backend.hotkeys import HotkeyManager
from backend.server import create_app
from backend.touch_serial import TouchSerialListener
from backend.window_guard import WindowGuardService


BASE_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
HOST = "127.0.0.1"
TASKBAR_TITLE = "Maimai-Win-Launcher Taskbar"
DESKTOP_TITLE = "Maimai-Win-Launcher Desktop"
SWP_NOOWNERZORDER = 0x0200
PLACEMENT_FLAGS = win32_ops.SWP_NOZORDER | win32_ops.SWP_NOACTIVATE | SWP_NOOWNERZORDER
log = logging.getLogger("backend.launcher")


class SingleInstanceLock:
    """Keep the session-local mutex alive until launcher cleanup finishes."""

    CURRENT = r"Local\MaimaiWinLauncher_SingleInstance"
    LEGACY = r"Local\MaimaiCabDock_SingleInstance"

    def __init__(self, name=CURRENT):
        self.name = name
        self._handles = []

    def __enter__(self):
        if sys.platform != "win32":
            return True

        kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        create = kernel32.CreateMutexW
        create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        create.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        self._close = kernel32.CloseHandle
        # An old logon task can still start the previous binary. Hold both
        # names until shutdown; custom names remain isolated for tests.
        names = (self.name, self.LEGACY) if self.name == self.CURRENT else (self.name,)
        try:
            for name in names:
                ctypes.set_last_error(0)
                handle = create(None, False, name)
                error = ctypes.get_last_error()
                if not handle:
                    raise ctypes.WinError(error)
                self._handles.append(handle)
                if error == 183:  # ERROR_ALREADY_EXISTS
                    return False
            return True
        except BaseException:
            self._release()
            raise

    def _release(self):
        while self._handles:
            if not self._close(self._handles.pop()):
                log.warning("Mutex close failed: %s", ctypes.get_last_error())

    def __exit__(self, exc_type, exc_value, traceback):
        self._release()


def bind_localhost(preferred=18920):
    # Pass the bound socket to uvicorn rather than releasing a probed port.
    for port in (preferred, 0):
        sock = socket.socket()
        try:
            sock.bind((HOST, port))
            return sock
        except OSError:
            sock.close()
            if not port:
                raise
            log.warning("Cannot bind %s:%d; using a free port", HOST, port)


def wait_for_api(server, thread, port, shutdown):
    deadline = time.monotonic() + 10
    while not shutdown.is_set():
        if not thread.is_alive() or time.monotonic() >= deadline:
            raise RuntimeError(f"Could not start local API on {HOST}:{port}")
        if server.started:
            try:
                with socket.create_connection((HOST, port), timeout=0.25):
                    return True
            except OSError:
                pass
        shutdown.wait(0.02)
    return False


class DesktopBridge:
    """Serialize native window operations from the guard and API worker threads."""

    def __init__(self, webview, url):
        self.webview = webview
        self.url = url
        self._lock = threading.RLock()
        self.taskbar = self.desktop = self.panel = self.calibration = None
        self.zones = None
        self.ready = False
        self.expanded = False
        self.visible = self.desktop_visible = True
        self._rects = {}
        self._desktop_hwnds = []
        self._last_foreground = None
        self._needs_desktop_lower = False
        self._last_lower_attempt = 0.0
        self.panel_tab = None  # None means closed, even if the window is cached.
        self._pending_calibration = None
        self._picker_lock = threading.Lock()

    def create_hud(self, service, *, defer_updates=False):
        self.service = service
        # The guard calls us under its lock. Never acquire it inside _lock.
        zones = service.get_zones()
        with self._lock:
            if self.zones is None:
                self.zones = zones
                self.visible = service.hud_visible and not getattr(service, "fullscreen_yielding", False)
                self.desktop_visible = service.desktop_visible
                self.expanded = service.hud_expanded
            self.taskbar = self.webview.create_window(
                title=TASKBAR_TITLE, url=self.url + "/taskbar", frameless=True, on_top=True,
                easy_drag=False, resizable=False, shadow=False, min_size=(160, 20),
                background_color="#f4f7fb", hidden=not self.visible,
                **self._hud_rect())
            self.ready = not defer_updates
            self.taskbar.events.closed += lambda: self._shell_closed("taskbar")
            self.taskbar.events.shown += self._style_taskbar

    def create_desktop(self):
        with self._lock:
            rect = self.zones["absolute"].get("desktop_full")
            if rect is None:  # Legacy HUD-only geometry.
                return
            self.desktop = self.webview.create_window(
                title=DESKTOP_TITLE, url=self.url + "/desktop", frameless=True, on_top=False,
                easy_drag=False, resizable=False, shadow=False, background_color="#000000",
                hidden=not self.desktop_visible, **rect)
            self.desktop.events.closed += lambda: self._shell_closed("desktop")
            self.desktop.events.shown += self.keep_desktop_bottom

    def _shell_closed(self, name):
        # Either persistent window closing must release the native desktop.
        with self._lock:
            if getattr(self, name) is None:
                return
            setattr(self, name, None)
            self.ready = False
        if self.service.on_quit:
            self.service.on_quit()

    @staticmethod
    def _style_taskbar():
        for hwnd in win32_ops.find_hwnds_by_title_and_pid(TASKBAR_TITLE):
            win32_ops.set_hwnd_toolwindow(hwnd, True)

    def keep_desktop_bottom(self):
        with self._lock:
            if not self.desktop or not self.desktop_visible:
                return
            self._last_lower_attempt = time.monotonic()
            self._desktop_hwnds = win32_ops.find_hwnds_by_title_and_pid(DESKTOP_TITLE)
            self._needs_desktop_lower = not self._desktop_hwnds
            for hwnd in self._desktop_hwnds:
                win32_ops.set_hwnd_toolwindow(hwnd, True)
                if win32_ops.has_visible_app_below(hwnd):
                    if not win32_ops.send_window_to_bottom(hwnd):
                        self._needs_desktop_lower = True

    def check_desktop_focus(self):
        with self._lock:
            if not (self.ready and self.desktop and self.desktop_visible):
                return
            foreground = win32_ops.get_foreground_hwnd()
            changed = foreground != self._last_foreground
            self._last_foreground = foreground
            focused = changed and (not self._desktop_hwnds or foreground in self._desktop_hwnds)
            if focused and not self._needs_desktop_lower:
                self.keep_desktop_bottom()
                return

            # Z order can change without a focus transition. Rate-limit both
            # retries and probes, and revalidate title/PID before moving HWNDs.
            now = time.monotonic()
            if now - self._last_lower_attempt >= 0.5:
                self._last_lower_attempt = now
                if self._needs_desktop_lower or any(
                        win32_ops.has_visible_app_below(hwnd) for hwnd in self._desktop_hwnds):
                    self.keep_desktop_bottom()

    def activate(self):
        with self._lock:
            if self.taskbar is None:
                return
            self.ready = True
            # Visibility may have changed since the hidden windows were created.
            self.desktop_visibility(self.desktop_visible)
            self.visibility(self.visible)
            self.geometry(self.zones, self.expanded)
            if self.panel_tab is not None:
                self.open_panel(self.zones, self.panel_tab)
            if self._pending_calibration:
                self.open_calibration(self._pending_calibration)

    @staticmethod
    def _window_hwnd(window):
        # WinForms exposes an IntPtr; some webview versions expose hwnd directly.
        # Do not coerce arbitrary proxies (including mocks) to integer handles.
        hwnd = getattr(window, "hwnd", None)
        if type(hwnd) is int and hwnd:
            return hwnd
        native = getattr(window, "native", None)
        hwnd = getattr(native, "hwnd", None)
        if type(hwnd) is int and hwnd:
            return hwnd
        handle = getattr(native, "Handle", None)
        hwnd = handle.ToInt64() if hasattr(handle, "ToInt64") else handle
        if type(hwnd) is int and hwnd:
            return hwnd
        # Older backends may only expose the title. Never guess between matches.
        title = getattr(window, "title", None)
        if isinstance(title, str) and title:
            matches = win32_ops.find_hwnds_by_title_and_pid(title)
            if len(matches) == 1:
                return matches[0]
        return None

    @classmethod
    def _place_native(cls, window, rect):
        try:
            hwnd = cls._window_hwnd(window)
            if type(hwnd) is int and hwnd and win32_ops._u:
                return bool(win32_ops._u.SetWindowPos(
                    hwnd, 0, rect["x"], rect["y"], rect["width"], rect["height"], PLACEMENT_FLAGS))
        except Exception:
            log.debug("Native window placement unavailable", exc_info=True)
        return False

    def _place(self, name, rect):
        self._rects[name] = rect.copy()
        # pywebview move/resize can implicitly show a hidden WinForms window.
        if ((name == "taskbar" and not self.visible)
                or (name == "desktop" and not self.desktop_visible)
                or (name == "panel" and self.panel_tab is None)):
            return
        window = getattr(self, name)
        if self._place_native(window, rect):
            return
        window.resize(rect["width"], rect["height"])
        window.move(rect["x"], rect["y"])

    def _hud_rect(self):
        return self.zones["absolute"]["top_full" if self.expanded else "dock_bar"]

    @staticmethod
    def _panel_rect(zones):
        rect = zones["absolute"]["circle_square"]
        bounds = zones["absolute"]["canvas" if zones.get("is_dual_screen") else "desktop_full"]
        width = min(rect["width"], bounds["width"])
        height = min(rect["height"], bounds["height"])
        x = max(bounds["x"], min(rect["x"], bounds["x"] + bounds["width"] - width))
        y = max(bounds["y"], min(rect["y"], bounds["y"] + bounds["height"] - height))
        return dict(x=x, y=y, width=width, height=height)

    def geometry(self, zones, expanded):
        with self._lock:
            self.zones = zones
            self.expand(expanded)
            if not self.ready:
                return
            if self.desktop:
                self._place("desktop", zones["absolute"]["desktop_full"])
                self.keep_desktop_bottom()
            if self.panel and self.panel_tab is not None:
                self._place("panel", self._panel_rect(zones))

    def expand(self, expanded):
        with self._lock:
            self.expanded = expanded
            if self.ready:
                self._place("taskbar", self._hud_rect())

    def visibility(self, visible):
        with self._lock:
            was_visible = self.visible
            if self.ready:
                self.taskbar.show() if visible else self.taskbar.hide()
            self.visible = visible
            if self.ready and visible:
                if not was_visible and "taskbar" in self._rects:
                    self._place("taskbar", self._rects["taskbar"])
                self._style_taskbar()

    def desktop_visibility(self, visible):
        with self._lock:
            was_visible = self.desktop_visible
            if self.ready and self.desktop:
                self.desktop.show() if visible else self.desktop.hide()
            self.desktop_visible = visible
            if not visible:
                self._last_foreground = None
            elif self.ready and self.desktop:
                if not was_visible and "desktop" in self._rects:
                    self._place("desktop", self._rects["desktop"])
                self.keep_desktop_bottom()

    def open_panel(self, zones, tab="start"):
        with self._lock:
            self.panel_tab = tab
            if not self.ready:
                return
            rect = self._panel_rect(zones)
            if self.panel is None:
                self.panel = self.webview.create_window(
                    title="Maimai-Win-Launcher Panel", url=self.url + "/panel", frameless=True,
                    on_top=True, easy_drag=False, resizable=False, shadow=True,
                    background_color="#f8fafc", min_size=(1, 1), **rect)
                self._track_popup(self.panel, "panel", self.service.close_panel, rect)
            else:
                self.panel.show()
                self._place("panel", rect)
            try:
                # Avoid waiting for page load under the guard lock. A newly
                # loaded panel also receives the tab via status and events.
                if self.panel.events.loaded.is_set():
                    self.panel.evaluate_js(
                        f"window.__setPanelTab && window.__setPanelTab({json.dumps(tab)})")
            except Exception:
                log.debug("Panel tab will sync via status", exc_info=True)

    def close_panel(self):
        with self._lock:
            self.panel_tab = None
            if self.ready and self.panel:
                self.panel.hide()

    def _track_popup(self, window, name, notify_closed, rect):
        self._rects[name] = rect.copy()

        def shown():
            # The native handle may only become available after creation.
            with self._lock:
                if getattr(self, name) is window and (name != "panel" or self.panel_tab is not None):
                    self._place_native(window, self._rects[name])

        def closed():
            # Guard -> bridge, as in API callbacks. Ignore late events from a
            # previous instance and detach before the guard calls back into us.
            with self.service._lock:
                with self._lock:
                    if getattr(self, name) is not window:
                        return
                    setattr(self, name, None)
                notify_closed()

        window.events.shown += shown
        window.events.closed += closed
        if window.events.shown.is_set():
            shown()

    def open_calibration(self, zones):
        with self._lock:
            if not self.ready:
                self._pending_calibration = zones
                return
            self._pending_calibration = None
            rect = zones["absolute"]["canvas"]
            if self.calibration:
                self.calibration.show()
                self._place("calibration", rect)
                return
            self.calibration = self.webview.create_window(
                title="Maimai-Win-Launcher Calibration", url=self.url + "/calibration",
                frameless=True, on_top=True, easy_drag=False, resizable=False, shadow=False,
                **rect)
            self._track_popup(self.calibration, "calibration", self.service.close_calibration, rect)

    def close_calibration(self):
        with self._lock:
            self._pending_calibration = None
            window, self.calibration = self.calibration, None
        if window:
            self._destroy_window(window)

    def pick_file(self, title, file_types):
        with self._picker_lock:
            try:
                return self._pick_file(title, file_types)
            except Exception:
                log.exception("File picker unavailable")
                return None

    def _pick_file(self, title, file_types):
        with self._lock:
            owner = self.panel if self.panel_tab is not None else self.taskbar
            if not self.ready:
                owner = None
        # Never hold the bridge lock for the duration of a modal dialog.
        if owner:
            try:
                dialogs = getattr(self.webview, "FileDialog", None)
                mode = dialogs.OPEN if dialogs is not None else self.webview.OPEN_DIALOG
                result = owner.create_file_dialog(mode, allow_multiple=False,
                                                  file_types=tuple(file_types or ()))
                if isinstance(result, str):
                    return result or None
                return result[0] if result else None
            except Exception:
                log.warning("Native picker failed; trying Tk", exc_info=True)
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        try:
            root.withdraw()
            root.attributes("-topmost", True)
            filters = []
            for pattern in file_types or ():
                label, _, glob = pattern.rpartition("(")
                if glob.endswith(")"):
                    filters.append((label.strip(), tuple(glob[:-1].split(";"))))
            return filedialog.askopenfilename(parent=root, title=title, filetypes=filters) or None
        finally:
            root.destroy()

    @staticmethod
    def _destroy_window(window):
        try:
            window.destroy()
        except Exception:
            log.warning("Window already closed or unavailable", exc_info=True)

    def destroy(self):
        with self._lock:
            self.ready = False
            self._pending_calibration = self.panel_tab = None
            self._rects.clear()
            windows = self.calibration, self.panel, self.desktop, self.taskbar
            self.calibration = self.panel = self.desktop = self.taskbar = None
        for window in windows:
            if window:
                self._destroy_window(window)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Maimai-Win-Launcher")
    parser.add_argument("--port", type=int, default=18920,
                        help="Preferred localhost port (default: 18920; 0: automatic)")
    parser.add_argument("--config", type=Path, default=BASE_DIR / "config.json",
                        help="Configuration path (default: project config.json)")
    parser.add_argument("--headless", action="store_true", help="Serve API without pywebview")
    parser.add_argument("--allow-multiple", action="store_true",
                        help="Bypass the single-instance lock for isolated testing")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    lock = nullcontext(True) if args.allow_multiple else SingleInstanceLock()
    with lock as acquired:
        if not acquired:
            log.warning("Maimai-Win-Launcher is already running in this session; exiting.")
            return 0
        return _run(args)


def _run(args):
    config_path = args.config.expanduser().resolve()
    if getattr(sys, "frozen", False):
        # A windowed PyInstaller process normally has no stderr.
        try:
            handler = RotatingFileHandler(config_path.with_name("Maimai-Win-Launcher.log"),
                                          maxBytes=512 * 1024, backupCount=1, encoding="utf-8")
            handler.setFormatter(logging.Formatter(
                "%(asctime)s pid=%(process)d %(name)s %(levelname)s %(message)s"))
            handler.setLevel(logging.WARNING)
            logging.getLogger("backend").addHandler(handler)
        except OSError:
            log.warning("Cannot open backend diagnostic log", exc_info=True)
    win32_ops.enable_dpi_awareness()
    if not args.headless:
        import webview

    with bind_localhost(args.port) as sock:
        port = sock.getsockname()[1]
        url = f"http://{HOST}:{port}"
        bridge = None if args.headless else DesktopBridge(webview, url)
        shutdown = threading.Event()
        callbacks = {}
        if bridge:
            callbacks = dict(on_hud_expand=bridge.expand, on_hud_visibility=bridge.visibility,
                             on_hud_geometry_change=bridge.geometry,
                             on_desktop_visibility=bridge.desktop_visibility,
                             on_panel_open=bridge.open_panel,
                             on_panel_close=bridge.close_panel,
                             on_keep_desktop_bottom=bridge.keep_desktop_bottom,
                             on_calibration_open=bridge.open_calibration,
                             on_calibration_close=bridge.close_calibration,
                             on_pick_file=bridge.pick_file)
        # The guard excludes this PID even before the shell HWNDs exist.
        service = WindowGuardService(ConfigManager(config_path),
                                     autostart=ConfiguredAutostart(config_path),
                                     hotkey_manager=HotkeyManager(), on_quit=shutdown.set,
                                     cabinet_key_listener=CabinetKeyListener(),
                                     cabinet_io_listener=CabinetIOListener(),
                                     touch_listener=TouchSerialListener(baseline_first_frame=True),
                                     **callbacks)
        # The server resolves bundled pages relative to its module. In a
        # one-file build only persistent config and logs belong beside the exe.
        api = create_app(service)
        server = uvicorn.Server(uvicorn.Config(api, host=HOST, port=port,
                                               log_config=None, access_log=False,
                                               timeout_graceful_shutdown=3))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]},
                                  daemon=True, name="MaimaiWinLauncherAPI")

        def request_stop(signum, frame):
            shutdown.set()

        def watch_shutdown():
            try:
                if bridge:
                    bridge.activate()
                while not shutdown.wait(0.25):
                    if not thread.is_alive():
                        shutdown.set()
                    elif bridge:
                        bridge.check_desktop_focus()
            finally:
                server.should_exit = True
                if bridge:
                    try:
                        service.stop()
                    finally:
                        bridge.destroy()

        atexit.register(service.stop)
        previous = {}
        try:
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, request_stop)
            service.start()
            thread.start()
            if not wait_for_api(server, thread, port, shutdown):
                return
            if bridge:
                bridge.create_hud(service, defer_updates=True)
                bridge.create_desktop()
                webview.start(watch_shutdown)
            else:
                print(url, flush=True)
                watch_shutdown()
        finally:
            shutdown.set()
            server.should_exit = True
            try:
                service.stop()
                # Keep an exit retry for either shell operation, even a partial hide.
                if not service.recovery_pending:
                    atexit.unregister(service.stop)
            finally:
                try:
                    if thread.is_alive():
                        thread.join(timeout=5)
                finally:
                    for sig, handler in previous.items():
                        signal.signal(sig, handler)


if __name__ == "__main__":
    main()
