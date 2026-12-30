"""Maimai-Win-Launcher window management. Desktop effects go through injected adapters."""

import json
import logging
import os
import threading
import time
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import psutil

from . import autostart as startup_ops, geometry, icon_extract, touch_serial, win32_ops as native
from .config import MAX_DESKTOP_APPS, ConfigManager, executable_name
from .geometry import Rect
from .hid_input import CabinetHIDService, RING_KEYS
from .led_output import CabinetLEDService
from .sys_monitor import SystemMonitor
from .updater import APP_VERSION
from .winusb_input import CabinetWinUsbService

log = logging.getLogger(__name__)
DEFAULT_CIRCLE = "circle_4_3"
CIRCLE_TARGETS = (DEFAULT_CIRCLE, "circle_square", "circle_wide")
TARGETS = ("top", *CIRCLE_TARGETS)
PANEL_TABS = ("start", "windows", "appearance", "settings", "hwtest")
WALLPAPER_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
ICON_EXTENSIONS = WALLPAPER_EXTENSIONS | {".ico", ".svg"}


def _unique_names(names) -> list[str]:
    unique = {}
    for name in names:
        if name and name.strip():
            name = name.strip()
            unique.setdefault(name.casefold(), name)
    return list(unique.values())


def _effective_game_processes(config) -> list[str]:
    names = list(config.get("game_processes", []))
    for game in config.get("games", []):
        names.extend((game.get("watch_process"), executable_name(game.get("path", ""))))
    return _unique_names(names)


def _effective_whitelist_processes(config) -> set[str]:
    names = [*config.get("whitelist_processes", []), *_effective_game_processes(config)]
    return {name.strip().casefold() for name in names if name.strip()}


def _valid_area(area):
    return (isinstance(area, dict)
            and all(type(area.get(k)) is int for k in ("x", "y", "width", "height"))
            and area["width"] > 0 and area["height"] > 0)


def _fits_monitor(area, monitor):
    r = Rect.from_dict(area)
    return (monitor["left"] <= r.x < r.right <= monitor["left"] + monitor["width"]
            and monitor["top"] <= r.y < r.bottom <= monitor["top"] + monitor["height"])


class LaunchConflictError(RuntimeError):
    """A game already owns or is acquiring the cabinet."""

    detail = "游戏已在启动或运行中，请勿重复启动"


class WindowGuardService:
    def __init__(self, config_manager: ConfigManager, win32_ops=native,
                 autostart=startup_ops, hotkey_manager=None, *,
                 cabinet_key_listener=None, cabinet_io_listener=None, touch_listener=None, hid_service=None,
                 winusb_service=None, led_service=None, sys_monitor=None,
                 on_hud_expand=None, on_hud_visibility=None, on_hud_geometry_change=None,
                 on_desktop_visibility=None, on_panel_open=None, on_panel_close=None,
                 on_keep_desktop_bottom=None,
                 on_calibration_open=None, on_calibration_close=None, on_pick_file=None,
                 on_quit=None, poll_interval=0.35, process_interval=1.0,
                 fullscreen_release_polls: int = 2):
        if min(poll_interval, process_interval) <= 0:
            raise ValueError("Polling intervals must be positive")
        if type(fullscreen_release_polls) is not int or fullscreen_release_polls < 1:
            raise ValueError("fullscreen_release_polls must be a positive integer")
        self.config_manager = config_manager
        self.sys_monitor = sys_monitor if sys_monitor is not None else SystemMonitor()
        self._recovery_path = config_manager.config_path.with_name("recovery_state.json")
        self._journal_state = None
        self._journal_blocked = False
        self._retry_restore_at = None
        self._retry_taskbar_at = None
        self.ops = win32_ops
        self.autostart = autostart
        self.hotkeys = hotkey_manager
        self.cabinet_key_listener = cabinet_key_listener
        self.cabinet_io_listener = cabinet_io_listener
        self.touch_listener = touch_listener
        self._lifecycle = threading.RLock()
        self._touch_lock = threading.RLock()
        # Present while yielded; None means release still needs confirmation.
        self._input_releases = {}
        self._input_failures = {}
        self._reloading_usb = False
        self._emergency_yield = False
        self._handing_off = False
        self.on_hud_expand = on_hud_expand
        self.on_hud_visibility = on_hud_visibility
        self.on_hud_geometry_change = on_hud_geometry_change
        self.on_desktop_visibility = on_desktop_visibility
        self.on_panel_open = on_panel_open
        self.on_panel_close = on_panel_close
        self.on_keep_desktop_bottom = on_keep_desktop_bottom
        self.on_calibration_open = on_calibration_open
        self.on_calibration_close = on_calibration_close
        self.on_pick_file = on_pick_file
        self.on_quit = on_quit
        self.poll_interval = poll_interval
        self.process_interval = process_interval
        self._lock = threading.RLock()
        self._last_button_emit: dict[tuple[str, str], tuple[float, str]] = {}
        self._stop = threading.Event()
        self._thread = None
        self._listeners = set()
        self._listeners_lock = threading.Lock()
        self._app_hwnds = set()
        self._last_move = {}
        self._occluded = {}
        self.config = config_manager.load()
        self.hid_service = hid_service if hid_service is not None else CabinetHIDService()
        if hid_service is None:
            self.hid_service.reload(self._channel_config("hid", self.config["hid_input"]))
        self.winusb_service = winusb_service if winusb_service is not None else CabinetWinUsbService()
        if winusb_service is None:
            self.winusb_service.reload(self._channel_config("winusb", self.config["hid_input"]))
        self.led_service = led_service if led_service is not None else CabinetLEDService(
            self.hid_service, self.winusb_service, config=self.config["led_output"])
        self.mode = self.config["mode"]
        self._previous_mode = None
        self.sinmai_running = False
        self._game_exit_streak = 0
        self.sinmai_pids = []
        self.active_game_names = []
        self._launch_deadline = None
        self._launch_watch = ""
        self._launch_seen = set()
        self.fullscreen_release_polls = fullscreen_release_polls
        self._fullscreen_misses = 0
        self.fullscreen_yielding = False
        self._shell_yield_applied = False
        self.hud_expanded = self.calibration_open = False
        self.hud_visible = self._mode_visibility()
        self.panel_open = False
        self.hardware_test_active = False
        self.panel_tab = "start"
        self.desktop_visible = self.mode != "play"
        self.native_taskbar_hidden = False
        self.original_work_area = None
        self._original_monitor = None
        self._locked_area = None
        self._monitor = self._select_monitor()
        self._zones = geometry.compute_zones(self.config, self._monitor, self.hud_visible)

    def subscribe(self, fn):
        with self._listeners_lock:
            self._listeners.add(fn)

    def unsubscribe(self, fn):
        with self._listeners_lock:
            self._listeners.discard(fn)

    def _notify(self, message=""):
        # Listeners only enqueue invalidations. Snapshots are taken by consumers.
        event = {"type": "state_update"}
        if message:
            event["toast"] = {"level": "info", "message": message}
        self._broadcast(event)

    def list_serial_ports(self) -> list[str]:
        return touch_serial.list_serial_ports()

    def scan_hid_devices(self) -> list[dict]:
        return self.hid_service.scan_supported_devices() + self.winusb_service.scan_supported_devices()

    def _usb_services(self):
        return (("hid", self.hid_service), ("winusb", self.winusb_service))

    @staticmethod
    def _channel_config(name, config):
        profiles = CabinetHIDService.profiles if name == "hid" else CabinetWinUsbService.profiles
        enabled = config["enabled"] and any(config["profiles"][p] for p in profiles)
        channel = dict(config, enabled=enabled)
        if name == "hid":
            channel.pop("touch_paths", None)
        return channel

    def _input_status(self, touch):
        snapshots = [service.get_status() for _, service in self._usb_services()]
        # An absent or incomplete status must never confirm a handoff.
        usb = [status if isinstance(status, dict) else {} for status in snapshots]
        released = (all(isinstance(s, dict) and s.get("released") is True and not s.get("connected")
                        and not s.get("connected_devices")
                        for s in [touch, *usb])
                    and all(self._input_releases.get(k, "") is not None for k in ("serial", "hid", "winusb")))

        errors = [s.get("last_error") for s in usb]
        reasons = [s.get("release_reason") for s in usb if s.get("enabled", True) or not s.get("released")]
        for name, (reason, error) in self._input_failures.items():
            reasons.append(reason)
            errors.append(error)
            if name == "serial" and isinstance(touch, dict):
                errors.append(touch.get("last_error"))
        def merged(values):
            return "; ".join(dict.fromkeys(v for v in values if v))

        return dict(enabled=self.config["hid_input"]["enabled"],
                    connected=any(s.get("connected") or s.get("connected_devices") for s in usb),
                    connected_devices=[d for s in usb for d in s.get("connected_devices") or ()],
                    released=released, release_reason=merged(reasons), last_error=merged(errors))

    def _launch_pending(self) -> bool:
        # Only a process scan can safely end the handoff.
        return self._launch_deadline is not None

    def _yield_reason(self) -> str:
        if self._stop.is_set():
            return "stopped"
        if self._emergency_yield:
            return "emergency_yield"
        if self._handing_off:
            return "handing_off"
        if self.game_running:
            return "game_running"
        if self._launch_pending():
            return "launch_pending"
        if self.fullscreen_yielding:
            return "fullscreen_yielding"
        if self.mode != "debug":
            return "play_mode" if self.mode == "play" else "paused"
        return ""

    def _can_hold_inputs(self) -> bool:
        return not self._yield_reason()

    def _input_block_reason(self) -> str:
        # The panel can consume cabinet events without yielding the ports.
        reason = self._yield_reason()
        if reason:
            return reason
        if self.calibration_open:
            return "calibration_open"
        if self.panel_open:
            return "panel_open"
        return "" if self.config["cabinet_buttons"].get("enabled", True) else "disabled"

    def _should_hold_touch_port(self) -> bool:
        sensor = self.config["touch_sensor"]
        return self._can_hold_inputs() and sensor["enabled"] and bool(sensor["port"])

    def _should_hold_hid(self) -> bool:
        config = self.config["hid_input"]
        return self._can_hold_inputs() and config["enabled"] and any(config["profiles"].values())

    def _hid_button(self, key, action, source="sega_io4"):
        with self._lock:
            if (self._reloading_usb or not self._should_hold_hid() or not self.should_capture_cabinet_keys()
                    or not self.config["cabinet_buttons"]["io_hid_enabled"]):
                return
        self.emit_cabinet_button(key, action, source)

    def _hid_touch(self, pressed, active, source="maimoller"):
        with self._lock:
            if self._reloading_usb or not self._should_hold_hid() or self.calibration_open:
                return
            if not pressed and not (self.panel_open and self.hardware_test_active):
                return  # Preserve the legacy USB press-only stream outside diagnostics.
        self.emit_touch_event(dict(type="touch_event", pressed=pressed, active=active, source=source))

    def should_emit_touch(self) -> bool:
        with self._lock:
            return self._should_hold_touch_port() and not self.calibration_open

    def emit_touch_event(self, event: dict):
        with self._lock:
            if not self._can_hold_inputs() or self.calibration_open:
                return
            source = event.setdefault("source", "serial")
            if self.panel_open and self.hardware_test_active:
                event = dict(type="hw_test_event", kind="touch", source=source, ts=time.time(),
                             pressed=list(event.get("pressed") or ()),
                             active=list(event.get("active", event.get("zones")) or ()))
            elif self.panel_open:
                pressed = list(event.get("pressed") or ())
                if any(zone in ("D2", "E2", "A8", "A5") for zone in pressed):
                    self.close_panel()
                    return
                event = {"type": "panel_touch", "pressed": pressed,
                         "zones": list(event.get("zones", event.get("active")) or ()),
                         "source": source, "ts": event.get("ts", time.time())}
        self._broadcast(event)

    @contextmanager
    def _touch_transition(self, reason=""):
        # Serialize ownership decisions with launch, but leave _lock available
        # to input workers while waiting for their handles to close.
        with self._touch_lock:
            try:
                with self._lock:
                    old = self.config
                    try:
                        yield
                    finally:
                        changed = (self.config["hid_input"] != old["hid_input"]
                                   or self.config["cabinet_buttons"]["bindings"] != old["cabinet_buttons"]["bindings"])
                        self._reloading_usb = changed and not self._stop.is_set()
            finally:
                if not self._stop.is_set():
                    with self._lock:
                        sensor = self.config["touch_sensor"]
                        hid = self.config["hid_input"]
                        bindings = self.config["cabinet_buttons"]["bindings"]
                        hold = self._should_hold_touch_port()
                        hold_hid = self._should_hold_hid()
                        led = self.config["led_output"]
                        hold_led = self._can_hold_inputs() and led["enabled"]
                        if not self._can_hold_inputs():
                            self.hardware_test_active = False
                        if self._emergency_yield:
                            reason = "emergency_recover"
                        elif self.fullscreen_yielding:
                            reason = "fullscreen_yielding"
                        elif self._launch_pending():
                            reason = "game_launch"
                        elif self.game_running and not reason:
                            reason = "game_detected"
                        elif self.mode == "play":
                            reason = "play_mode"
                    try:
                        led_changed = led != old["led_output"]
                        self._release_touch(reason or ("config_change" if changed or led_changed else "inactive"),
                                            serial=not hold, hid=not hold_hid,
                                            led=not hold_led or changed or led_changed)
                        if led_changed:
                            self.led_service.reload(led)
                        if self.touch_listener and sensor != old["touch_sensor"]:
                            self.touch_listener.reload(sensor)
                        for name, service in self._usb_services():
                            channel = self._channel_config(name, hid)
                            if changed and service.reload(channel, bindings) is False:
                                self._mark_release(name, None, ("config_change", f"{service.kind} reload failed"))
                            was_disabled = not self._channel_config(name, old["hid_input"])["enabled"]
                            if (hold_hid and channel["enabled"] and not self._stop.is_set()
                                    and (name in self._input_releases or was_disabled)):
                                if service.resume() is not False:
                                    self._mark_release(name, "")
                                else:
                                    self._mark_release(name, None, ("resume", f"{service.kind} resume failed"))
                        if hold and "serial" in self._input_releases and not self._stop.is_set():
                            self.touch_listener.resume()
                            self._mark_release("serial", "")
                        if hold_led and "led" in self._input_releases and not self._stop.is_set():
                            if self.led_service.resume() is not False:
                                self._mark_release("led", "")
                            else:
                                self._mark_release("led", None, ("resume", "LED resume failed"))
                    finally:
                        with self._lock:
                            self._reloading_usb = False

    def _mark_release(self, name, reason, failure=None):
        # Status snapshots take _lock, never _touch_lock (workers call back
        # during drain). Publish the result and its diagnostic atomically.
        with self._lock:
            if reason == "":
                self._input_releases.pop(name, None)
            else:
                self._input_releases[name] = reason
            if failure:
                self._input_failures[name] = failure
            else:
                self._input_failures.pop(name, None)

    def _release_touch(self, reason, *, required=False, serial=True, hid=True, led=True):
        # Never short-circuit the other device's cleanup, even on an exception.
        failures = []
        for name, listener, label in (
            ("led", self.led_service if led else None, "LED"),
            ("serial", self.touch_listener if serial else None, "触摸串口"),
            ("hid", self.hid_service if hid else None, "HID"),
            ("winusb", self.winusb_service if hid else None, "WinUSB"),
        ):
            if listener is None or (not required and self._input_releases.get(name) == reason):
                continue
            self._mark_release(name, None)
            error = f"{label} release not confirmed"
            try:
                options = {}
                # Leave at least 300 ms for cancellation even at the top of
                # the configurable 0..2000 ms USB settle range.
                if name in ("hid", "winusb") and self.config["hid_input"]["release_settle_ms"] > 1200:
                    options["timeout"] = 1.5 + self.config["hid_input"]["release_settle_ms"] / 1000
                if listener.release_sync(reason=reason, **options) is True:
                    self._mark_release(name, reason)
                    continue
            except Exception as exc:
                error = f"{label}: {exc}"
                log.exception("%s release failed: %s", name, reason)
            self._mark_release(name, None, (reason, error))
            failures.append(label)
        if failures:
            if required:
                raise RuntimeError("、".join(failures) + "未能安全释放，已取消游戏启动")
            log.warning("Input release not confirmed: %s (%s)", failures, reason)

    @staticmethod
    def _own_window(owner: dict) -> bool:
        return bool(owner["hwnd"]) and (owner["pid"] == os.getpid()
                                        or owner["class_name"] in {"Progman", "WorkerW", "Shell_TrayWnd"})

    def is_own_foreground(self) -> bool:
        return self._own_window(self.ops.get_foreground_window_owner())

    def _effective_swallow_keys(self) -> bool:
        return bool(self.config["cabinet_buttons"].get("swallow_keys", True)) and not self.panel_open

    def _reload_cabinet_keys(self):
        if self.cabinet_key_listener and self._thread and not self._stop.is_set():
            self.cabinet_key_listener.reload(self.config["cabinet_buttons"]["bindings"],
                                             swallow_keys=self._effective_swallow_keys())

    def should_capture_cabinet_keys(self) -> bool:
        with self._lock:
            if (not self._can_hold_inputs() or self.calibration_open
                    or not self.config["cabinet_buttons"].get("enabled", True)):
                return False
            owner = self.ops.get_foreground_window_owner()
            if not owner["hwnd"] or owner["class_name"] == "#32770":
                return False
            return (self.config["cabinet_buttons"].get("global_in_debug", True)
                    or self._own_window(owner))

    def should_capture_cabinet_io(self) -> bool:
        with self._lock:
            # WinMM may expose the same physical buttons as a joystick.
            return (not self._emergency_yield and not self.hid_service.get_status()["connected"]
                    and not any(d.get("profile") == "npro_winusb" for d in
                                self.winusb_service.get_status().get("connected_devices", []))
                    and bool(self.config["cabinet_buttons"].get("io_hid_enabled", True))
                    and self.should_capture_cabinet_keys())

    def _winmm_button(self, key, action):
        self.emit_cabinet_button(key, action, "winmm")

    def emit_cabinet_button(self, key: str, action: str, source="keyboard"):
        with self._lock:
            if not self._can_hold_inputs() or self.calibration_open:
                return
            if not (self.panel_open and self.hardware_test_active):
                now = time.monotonic()
                identity = (key, action)
                previous = self._last_button_emit.get(identity)
                if previous is not None:
                    last_time, last_source = previous
                    interval = 0.06 if source == last_source else 0.15
                    if now < last_time + interval:
                        return
                self._last_button_emit[identity] = (now, source)
            button = RING_KEYS.index(key) + 1 if key in RING_KEYS else 0
            if button:
                self.led_service.flash_button(button)
            event = dict(type="panel_button" if self.panel_open else "cabinet_button",
                         key=key, action=action, source=source, ts=time.time())
            if self.panel_open and self.hardware_test_active:
                event.update(type="hw_test_event", kind="button", button=button)
        self._broadcast(event)

    def set_hardware_test_mode(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("enabled must be boolean")
        with self._lock:
            self.hardware_test_active = (enabled and self.panel_open and self.panel_tab == "hwtest"
                                         and self._can_hold_inputs())
            self._notify()
        return self.get_status()

    def test_led(self, effect):
        with self._lock:
            if not self._can_hold_inputs():
                raise ValueError("Cabinet hardware is released")
            self.led_service.test(effect)
            return {"ok": True}

    def _broadcast(self, event):
        with self._listeners_lock:
            listeners = tuple(self._listeners)
        for fn in listeners:
            try:
                fn(event)
            except Exception:
                log.exception("State listener failed")

    def register_app_hwnd(self, hwnd: int):
        with self._lock:
            self._app_hwnds.add(hwnd)

    def unregister_app_hwnd(self, hwnd: int):
        with self._lock:
            self._app_hwnds.discard(hwnd)

    def start(self):
        with self._lifecycle:
            try:
                with self._touch_lock:
                    self._start()
            except BaseException:
                self.stop()
                raise

    def _start(self):
        if isinstance(self.autostart, startup_ops.ConfiguredAutostart):
            try:
                self.get_autostart()
            except OSError:
                log.warning("Unable to query startup registration", exc_info=True)
        with ExitStack() as startup:
            with self._lock:
                if self._thread and self._thread.is_alive():
                    return
                self._recover_stale_state()
                self._last_button_emit.clear()
                self._stop.clear()
                self._reloading_usb = False
                self._emergency_yield = False
                if self.hotkeys:
                    self.hotkeys.start(self.config["hotkeys"], self.handle_hotkey)
                # Never apply a temporary debug lock over an already running game.
                initial_mode = self.mode
                self._scan_processes()
                if self.mode == initial_mode:  # Mode transitions already refreshed the shell.
                    self._refresh_geometry(reset_visibility=True)
                self._thread = threading.Thread(target=self._run, name="WindowGuard", daemon=True)
                buttons = self.config["cabinet_buttons"]
                if self.cabinet_key_listener:
                    self.cabinet_key_listener.start(buttons["bindings"],
                                                    self.should_capture_cabinet_keys,
                                                    self.emit_cabinet_button,
                                                    is_own_foreground=self.is_own_foreground,
                                                    swallow_keys=self._effective_swallow_keys())
                if self.cabinet_io_listener:
                    self.cabinet_io_listener.start(buttons["bindings"],
                                                   self.should_capture_cabinet_io,
                                                   self._winmm_button,
                                                   enabled=bool(buttons.get("io_hid_enabled", True)))
                sensor = self.config["touch_sensor"]
                hold = self._should_hold_touch_port()
                hold_hid = self._should_hold_hid()
                self._input_releases.clear()
                self._input_failures.clear()
            for name, service in self._usb_services():
                channel = self._channel_config(name, self.config["hid_input"])
                service.start(channel, buttons["bindings"], self._hid_button, self._hid_touch,
                              paused=not hold_hid or not channel["enabled"], with_source=True)
            self.led_service.start(self.config["led_output"], paused=not self._can_hold_inputs())
            if not hold_hid:
                self._release_touch("startup_yield", serial=False, led=False)
            if self.touch_listener:
                if not hold:
                    self._release_touch("startup_yield", hid=False, led=False)
                # start() clears _released. Never give its new worker an
                # enabled config until the release latch is back in place.
                self.touch_listener.start(sensor if hold else dict(sensor, enabled=False),
                                          self.should_emit_touch, self.emit_touch_event)
                if not hold:
                    self._mark_release("serial", "")
                    self._release_touch("startup_yield", hid=False, led=False)
                    self.touch_listener.reload(sensor)
            if not self._can_hold_inputs():
                self._mark_release("led", "startup_yield")
            self._thread.start()

    def stop(self):
        with self._lifecycle:
            self._stop_and_join()

    def _stop_and_join(self):
        self._stop.set()
        thread = self._thread
        try:
            # Join the key worker only after releasing the lock used by its callbacks.
            with ExitStack() as cleanup:
                cleanup.enter_context(self._touch_lock)
                if self.touch_listener:
                    cleanup.callback(self.touch_listener.stop)
                for _, service in self._usb_services():
                    cleanup.callback(service.stop)
                cleanup.callback(self._release_touch, "stop")
                if self.cabinet_key_listener:
                    cleanup.callback(self.cabinet_key_listener.stop)
                if self.cabinet_io_listener:
                    cleanup.callback(self.cabinet_io_listener.stop)
                cleanup.enter_context(self._lock)
                self._last_button_emit.clear()
                self.hardware_test_active = False
                if self.hotkeys:
                    cleanup.callback(self.hotkeys.stop)
                if self._taskbar_restore_pending:
                    cleanup.callback(self._set_native_taskbar_visible, True)
                self.restore_work_area()
        except OSError:
            log.exception("Guard cleanup failed; keeping any outstanding recovery state")
        finally:
            if thread and thread.is_alive() and thread is not threading.current_thread():
                thread.join()

    def quit(self):
        try:
            self.stop()
        finally:
            if self.on_quit:
                self.on_quit()

    def _run(self):
        next_scan = time.monotonic() + self.process_interval
        next_guard = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            try:
                with self._touch_transition():
                    if self._stop.is_set():
                        break
                    if now >= next_scan:
                        next_scan = now + self.process_interval
                        self._scan_processes()
                        if self._retry_taskbar_at is not None and now >= self._retry_taskbar_at:
                            self._set_native_taskbar_visible(True)
                        if self._select_monitor() != self._monitor:
                            self._refresh_geometry()
                            self._notify()
                        elif self._retry_restore_at is not None and now >= self._retry_restore_at:
                            # Explorer or a detached display may have returned. Do
                            # not retry a denied operation on every guard poll.
                            if self.restore_work_area():
                                self._refresh_geometry(sync_taskbar=True)
                                self._notify()
                    if now >= next_guard:
                        next_guard = now + self.poll_interval
                        self._guard_windows_locked()
            except Exception:
                log.exception("Window guard poll failed")
            self._stop.wait(max(0, min(next_scan, next_guard) - time.monotonic()))

    @property
    def game_running(self) -> bool:
        return self.sinmai_running

    def _begin_launch(self, pid: int, path: str, watch_process: str):
        # Establish the grace period before any mode/geometry callback can fail.
        self._launch_deadline = time.monotonic() + 25
        executable = executable_name(path).casefold()
        self._launch_watch = watch_process.strip().casefold() or executable
        # Popen supplies the first observation only for a direct game launch.
        # Shortcuts (PID 0) and separate launchers must not seed a child PID.
        direct = pid and executable and executable == self._launch_watch
        self._launch_seen = {pid} if direct else set()

    def _check_processes(self):
        with self._touch_transition():
            self._scan_processes()

    def _scan_processes(self):
        with self._lock:
            targets = _effective_game_processes(self.config)
            if self._launch_watch:
                targets = _unique_names([*targets, self._launch_watch])
            processes = self.ops.find_running_processes(targets)
            pids = sorted(p["pid"] for p in processes)
            names = sorted(_unique_names(p.get("name") for p in processes), key=str.casefold)
            pending = self._launch_deadline is not None
            if pending:
                # Require consecutive observations of the same watched PID.
                watched = {p["pid"] for p in processes if not self._launch_watch
                           or (p.get("name") or "").casefold() == self._launch_watch}
                if time.monotonic() >= self._launch_deadline or self._launch_seen & watched:
                    self._launch_deadline = None
                    self._launch_seen.clear()
                else:
                    self._launch_seen = watched
            launch_finished = pending and self._launch_deadline is None
            # Preserve the last snapshot and ownership across one empty poll.
            # Still update launch observations above so a gap breaks PID continuity.
            if self.game_running and not pids:
                self._game_exit_streak += 1
                if self._game_exit_streak < 2:
                    return
            self._game_exit_streak = 0
            if not pids and not self._launch_pending():
                self._launch_watch = ""
            if (not launch_finished and self.game_running == bool(pids)
                    and pids == self.sinmai_pids and names == self.active_game_names):
                return
            running = self.sinmai_running or pending
            previous_names, self.active_game_names = self.active_game_names, names
            self.sinmai_pids = pids
            self.sinmai_running = bool(pids)
            message = ""
            if self.config["auto_play_mode_on_sinmai"] and running != bool(pids):
                if pids and self.mode != "play":
                    self._enter_auto_play_locked()
                    message = f"检测到 {'、'.join(names) or '游戏'} 运行，已自动切入游玩模式"
                elif not pids and self._previous_mode and self._launch_deadline is None:
                    self.mode, self._previous_mode = self._previous_mode, None
                    self._refresh_geometry(reset_visibility=True)
                    label = "调试" if self.mode == "debug" else "暂停"
                    message = f"{'、'.join(previous_names) or '游戏'} 已退出，已恢复{label}模式"
            self._notify(message)

    def _enter_auto_play(self):
        with self._touch_transition("play_mode"):
            self._enter_auto_play_locked()

    def _enter_auto_play_locked(self):
        # Automatic play is transient: do not persist it across a crash or restart.
        if self.mode != "play":
            self._previous_mode, self.mode = self.mode, "play"
            self._refresh_geometry(reset_visibility=True)

    def _is_fullscreen_window(self, row: dict) -> bool:
        rect = row["rect"]
        return (not row["is_minimized"] and row.get("is_visible", True)
                and (not row["is_maximized"] or rect["height"] >= self._monitor["height"] - 6)
                and native.rect_covers_monitor(rect, self._monitor, 6))

    def _has_fullscreen_window(self, rows=None) -> bool:
        if rows is None:
            rows = self._external_windows(include_untitled=True)
        # EnumWindows captures the foreground handle once for the whole snapshot.
        return any(row["is_foreground"] and self._is_fullscreen_window(row) for row in rows)

    def _set_fullscreen_yielding(self, yielding: bool):
        if self._shell_yield_applied == yielding and self.fullscreen_yielding == yielding:
            return
        # Leave geometry, the work-area lock and the requested HUD state intact.
        self.fullscreen_yielding = yielding
        self._shell_yield_applied = None  # Retry partially completed callbacks next poll.
        self.desktop_visible = not yielding
        if yielding and self.panel_open:
            self._close_panel()
        if yielding and self.on_hud_visibility:
            self.on_hud_visibility(False)
        if self.on_desktop_visibility:
            self.on_desktop_visibility(self.desktop_visible)
        if not yielding and self.on_hud_visibility:
            self.on_hud_visibility(self.hud_visible)
        self._shell_yield_applied = yielding
        self._notify()

    def _guard_windows(self):
        with self._touch_transition():
            self._guard_windows_locked()

    def _guard_windows_locked(self):
        with self._lock:
            if self.mode != "debug" or self._stop.is_set():
                return
            # Observe before filtering the whitelist, even with auto-move disabled.
            rows = self._external_windows(include_untitled=True)
            fullscreen = self._has_fullscreen_window(rows)
            if fullscreen or not self.fullscreen_yielding:
                self._fullscreen_misses = 0
            else:
                self._fullscreen_misses += 1
                fullscreen = self._fullscreen_misses < self.fullscreen_release_polls
            self._set_fullscreen_yielding(fullscreen)
            if self.fullscreen_yielding:
                return
            if not self.config["auto_guard_enabled"] or self.ops.is_left_mouse_down():
                return
            now = time.monotonic()
            target = self._target(self.config["default_target_zone"])
            pending = {}
            moved = False
            for win in self._managed_windows(rows):
                if not self._auto_move_candidate(win):
                    continue
                hwnd = win["hwnd"]
                rect = Rect.from_dict(win["rect"])
                signature = (win["pid"], rect)
                if self._occluded.get(hwnd) == signature:
                    pending[hwnd] = signature
                    continue
                if now - self._last_move.get(hwnd, -float("inf")) < 1:
                    continue
                if self._move(hwnd, geometry.fit_rect_into_zone(rect, target), False):
                    pending[hwnd] = signature
                    moved = True
            self._occluded = pending
            self._last_move = {h: t for h, t in self._last_move.items() if now - t < 1}
            if moved:
                self._notify()

    def get_monitors(self) -> dict:
        with self._lock:
            monitors = self.ops.enumerate_monitors()
            selected = self.config["monitor_index"]
            if not any(m["index"] == selected for m in monitors):
                selected = monitors[0]["index"] if monitors else 0
            return {"monitors": monitors, "selected_index": selected}

    def _select_monitor(self):
        data = self.get_monitors()
        for m in data["monitors"]:
            if m["index"] == data["selected_index"]:
                # rcWork changes as a result of our own lock, not a display change.
                return {k: v for k, v in m.items() if not k.startswith("work_")
                        and k not in ("right", "bottom")}
        return dict(index=0, left=0, top=0, name="", is_primary=False, **self.config["screen"])

    def get_zones(self) -> dict:
        with self._lock:
            return deepcopy(self._zones)

    @property
    def work_area_locked(self):
        return self._locked_area is not None

    @property
    def work_area_zone(self):
        return self.config.get("work_area_zone", DEFAULT_CIRCLE)

    @property
    def _taskbar_restore_pending(self):
        # A failed hide can still have affected a secondary taskbar.
        return self.native_taskbar_hidden or bool(
            self._journal_state and self._journal_state["native_taskbar_hidden"])

    @property
    def recovery_pending(self):
        return (self.original_work_area is not None or self._taskbar_restore_pending
                or self._journal_state is not None)

    def _write_recovery_state(self, original, hidden):
        path = self._recovery_path
        if original is None and not hidden:
            if self._journal_state is not None:
                path.unlink(missing_ok=True)
                self._journal_state = None
            return
        state = dict(pid=os.getpid(), original_work_area=original, native_taskbar_hidden=hidden)
        if original is not None and self._original_monitor is not None:
            state["original_monitor"] = self._original_monitor
        if state == self._journal_state and path.exists():
            return
        stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                json.dump(state, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
            self._journal_state = state
        finally:
            temp.unlink(missing_ok=True)

    def _recover_stale_state(self):
        self._journal_blocked = False
        try:
            state = json.loads(self._recovery_path.read_text(encoding="utf-8"))
            if not isinstance(state, dict) or type(state.get("pid")) is not int:
                raise ValueError("Missing recovery owner")
            pid = state["pid"]
            # psutil's Windows PID lookup converts through a signed C long.
            if not 0 < pid <= 0x7FFFFFFF:
                raise ValueError("Invalid recovery owner")
            live_owner = pid != os.getpid() and psutil.pid_exists(pid)
        except FileNotFoundError:
            return
        except (OSError, ValueError, OverflowError, RecursionError, psutil.Error):
            # Can't establish ownership. Never overwrite an unreadable journal.
            self._journal_blocked = True
            log.exception("Cannot read %s; disabling shell changes", self._recovery_path)
            return
        if live_owner:
            raise RuntimeError("Another running guard owns the recovery journal")
        original = state.get("original_work_area")
        if original is not None and not _valid_area(original):
            log.warning("Ignoring invalid recovery work area: %r", original)
            original = None
        # Adopt the old backup before either repair. A failed repair must never
        # become the baseline for a new lock, including after a monitor change.
        self._journal_state = dict(state, native_taskbar_hidden=state.get("native_taskbar_hidden") is True)
        self.original_work_area = original
        self._original_monitor = None
        saved = state.get("original_monitor")
        if (original is not None and isinstance(saved, dict)
                and all(type(saved.get(k)) is int for k in ("index", "left", "top", "width", "height"))
                and _fits_monitor(original, saved)):
            self._original_monitor = saved
        if self._taskbar_restore_pending:
            self._set_native_taskbar_visible(True)
        self.restore_work_area()

    def _read_work_area(self, monitor):
        try:
            if monitor["is_primary"]:
                return self.ops.get_primary_work_area()
            # SPI_GETWORKAREA only returns the primary display. Refresh rcWork.
            for m in self.ops.enumerate_monitors():
                if (m["index"] == monitor["index"] and m.get("name") == monitor.get("name")
                        and not m["is_primary"] and "work_left" in m):
                    return dict(x=m["work_left"], y=m["work_top"],
                                width=m["work_right"] - m["work_left"],
                                height=m["work_bottom"] - m["work_top"])
        except OSError:
            log.exception("Cannot query work area for %r", monitor)
        return None

    def _try_set_work_area(self, area):
        try:
            return self.ops.set_work_area(area)
        except OSError:
            log.exception("Work area change failed: %r", area)
            return False

    def _save_recovery(self, original, hidden):
        try:
            self._write_recovery_state(original, hidden)
            return True
        except OSError:
            log.exception("Cannot update recovery journal %s", self._recovery_path)
            return False

    def _monitor_shrank(self, original, monitor):
        saved = self._original_monitor
        if saved is None:
            # Legacy journals lack display bounds. Only infer an origin when
            # the old work area starts exactly at the selected display origin.
            saved = dict(index=self.config["monitor_index"], left=original["x"], top=original["y"],
                         width=original["width"], height=original["height"])
        return (all(monitor[k] == saved[k] for k in ("index", "left", "top"))
                and (monitor["width"] < saved["width"] or monitor["height"] < saved["height"]))

    def restore_work_area(self) -> bool:
        with self._lock:
            original = self.original_work_area
            if original is not None:
                try:
                    monitors = self.ops.enumerate_monitors()
                except OSError:
                    log.exception("Cannot enumerate monitors during recovery")
                    monitors = []
                monitor = next((m for m in monitors if _fits_monitor(original, m)), None)
                current = None
                shrank = monitor is None and any(self._monitor_shrank(original, m) for m in monitors)
                if shrank:
                    log.warning("Discarding incompatible work area after resolution change: %r", original)
                if monitor is not None:
                    # A failed first lock or a stale journal may need no repair.
                    if self._locked_area is None:
                        current = self._read_work_area(monitor)
                    if current != original:
                        current = (original if self._try_set_work_area(original)
                                   else self._read_work_area(monitor))
                if not shrank and current != original:
                    if current != self._locked_area:
                        self._locked_area = None
                    self._retry_restore_at = time.monotonic() + 30
                    log.warning("Work area recovery pending: original=%r current=%r; "
                                "retaining %s", original, current, self._recovery_path)
                    self._save_recovery(original, self._taskbar_restore_pending)
                    return False
                self._locked_area = self.original_work_area = None
                self._original_monitor = None
                self._retry_restore_at = None
            self._save_recovery(None, self._taskbar_restore_pending)
            return True

    def _should_lock(self):
        return (not self._stop.is_set() and self.mode == "debug"
                and self.config["work_area_lock_enabled"])

    def _sync_work_area(self, *, force=False):
        if self._journal_blocked or self._retry_restore_at is not None or not self._should_lock():
            return
        area = self._zones["absolute"][self.work_area_zone]
        if not _fits_monitor(area, self._monitor):
            log.warning("Work area target outside selected monitor: %r", area)
            return
        if not force and self._locked_area == area:
            return
        original = self.original_work_area
        if original is None:
            original = self._read_work_area(self._monitor)
            if not _valid_area(original) or not _fits_monitor(original, self._monitor):
                log.warning("No applicable work area backup: %r; skipping lock", original)
                return
            original = original.copy()
            self._original_monitor = {key: self._monitor[key]
                                      for key in ("index", "left", "top", "width", "height")}
        if not self._save_recovery(original, self._taskbar_restore_pending):
            return
        self.original_work_area = original
        if not self._try_set_work_area(area):
            log.warning("Work area lock rejected: target=%r; checking original", area)
            self.restore_work_area()
            return
        self._locked_area = area.copy()

    def _mode_visibility(self):
        return not (self.mode == "play" and self.config["dock_bar"]["auto_hide_in_play"])

    def _set_native_taskbar_visible(self, visible: bool):
        setter = getattr(self.ops, "set_native_taskbar_visible", None)
        if setter is None or self._journal_blocked:
            return
        if not visible and not self._save_recovery(self.original_work_area, True):
            return
        if visible and self._taskbar_restore_pending:
            self._retry_taskbar_at = time.monotonic() + 5
        try:
            updated = setter(visible)
        except Exception:
            # Explorer may be unavailable. Do not block the other recovery steps.
            log.exception("Native taskbar visibility change failed")
            return
        if updated is False:
            log.warning("Could not set native taskbar visibility to %s", visible)
        else:
            self._retry_taskbar_at = None
            self.native_taskbar_hidden = not visible
            if visible:
                self._save_recovery(self.original_work_area, False)

    def _refresh_geometry(self, *, reset_visibility=False, visible=None, sync_taskbar=False):
        hide_native = (self.mode == "debug" and not self._stop.is_set()
                       and self.config.get("hide_native_taskbar", False))
        sync_taskbar = sync_taskbar or reset_visibility
        # Restore the shell before any display queries or UI callbacks can fail.
        if sync_taskbar and not hide_native:
            self._set_native_taskbar_visible(True)
        # An enumeration failure must not strand a lock when leaving debug.
        if not self._should_lock():
            self.restore_work_area()
        monitor = self._select_monitor()
        if monitor != self._monitor:
            self.restore_work_area()
            self._monitor = monitor
        previous = self.hud_visible
        if reset_visibility:
            visible = self._mode_visibility()
        if visible is not None:
            self.hud_visible = visible
        self._zones = geometry.compute_zones(self.config, monitor, self.hud_visible)
        self._occluded.clear()
        self._sync_work_area()
        if reset_visibility:
            # Avoid showing the shell for a tick when entering debug mid-game.
            self._fullscreen_misses = 0
            self._shell_yield_applied = None
            self.fullscreen_yielding = self.mode == "debug" and self._has_fullscreen_window()
            self.desktop_visible = self.mode != "play" and not self.fullscreen_yielding
            if not self.desktop_visible and self.panel_open:
                self._close_panel()
            if self.on_desktop_visibility:
                self.on_desktop_visibility(self.desktop_visible)
        if self.on_hud_geometry_change:
            self.on_hud_geometry_change(self.get_zones(), self.hud_expanded)
        hud_changed = not self.fullscreen_yielding and previous != self.hud_visible
        if self.on_hud_visibility and (reset_visibility or hud_changed):
            self.on_hud_visibility(self.hud_visible and not self.fullscreen_yielding)
        if reset_visibility:
            self._shell_yield_applied = self.fullscreen_yielding
        if self.calibration_open and self.on_calibration_open:
            self.on_calibration_open(self.get_zones())
        if self._retry_restore_at is not None or (self._should_lock() and not self.work_area_locked):
            if self._taskbar_restore_pending:
                self._set_native_taskbar_visible(True)
        elif sync_taskbar and hide_native:
            self._set_native_taskbar_visible(False)

    def _external_windows(self, *, include_untitled=False):
        pid = os.getpid()
        rows = self.ops.list_top_level_windows(exclude_pids={pid},
                                              exclude_hwnds=self._app_hwnds.copy(),
                                              include_untitled=include_untitled)
        return [row for row in rows if row["pid"] != pid and row["hwnd"] not in self._app_hwnds]

    def _managed_windows(self, rows):
        ignored = _effective_whitelist_processes(self.config)
        for row in rows:
            if not row["title"].strip() or row["process_name"].casefold() in ignored:
                continue
            if row["is_minimized"]:
                zone, hidden = "minimized", False
            else:
                zone, hidden = geometry.classify_window_zone(
                    Rect.from_dict(row["rect"]), self._zones)
            yield dict(row, zone=zone, is_occluded=hidden)

    def _auto_move_candidate(self, win):
        if win["is_minimized"] or not win["is_occluded"]:
            return False
        rect = Rect.from_dict(win["rect"])
        m = self._monitor
        return (max(rect.x, m["left"]) < min(rect.right, m["left"] + m["width"])
                and max(rect.y, m["top"]) < min(rect.bottom, m["top"] + m["height"]))

    def get_windows(self) -> list[dict]:
        with self._lock:
            return list(self._managed_windows(self._external_windows()))

    def get_config(self):
        with self._lock:
            return deepcopy(dict(self.config, mode=self.mode))

    def _status(self, windows):
        block_reason = self._input_block_reason()
        sensor = self.config["touch_sensor"]
        touch = self.touch_listener.get_status() if self.touch_listener else dict(
            enabled=sensor["enabled"], port=sensor["port"], baudrate=sensor["baudrate"],
            connected=False, released=True, release_reason="", last_error="", active_zones=[])
        return dict(mode=self.mode, sinmai_running=self.sinmai_running, version=APP_VERSION,
                    input_capture_allowed=not block_reason, input_block_reason=block_reason,
                    is_dual_screen=self._zones["is_dual_screen"],
                    display_preset=self._zones["display_preset"],
                    dual_primary_side=self._zones["primary_side"],
                    hardware_test_active=self.hardware_test_active, led_output=self.led_service.get_status(),
                    touch_sensor=touch, hid_input=self._input_status(touch),
                    game_running=self.game_running, active_game_names=self.active_game_names.copy(),
                    sinmai_pids=self.sinmai_pids.copy(),
                    auto_guard_enabled=self.config["auto_guard_enabled"],
                    work_area_locked=self.work_area_locked, hud_expanded=self.hud_expanded,
                    fullscreen_yielding=self.fullscreen_yielding,
                    hud_visible=self.hud_visible and not self.fullscreen_yielding,
                    calibration_open=self.calibration_open,
                    panel_open=self.panel_open, panel_tab=self.panel_tab,
                    native_taskbar_hidden=self.native_taskbar_hidden,
                    desktop_visible=self.desktop_visible, work_area_zone=self.work_area_zone,
                    autostart_enabled=(self.autostart.snapshot() if isinstance(
                        self.autostart, startup_ops.ConfiguredAutostart) else self.get_autostart())["enabled"],
                    occluded_count=sum(w["is_occluded"] for w in windows),
                    window_count=len(windows), zones=self.get_zones(), config=self.get_config(),
                    hotkeys_status=self.hotkeys.get_status() if self.hotkeys else {})

    def get_status(self) -> dict:
        return self.state_update()["status"]

    def state_update(self):
        with self._lock:
            windows = self.get_windows()
            status = self._status(windows)
        # Do not hold the window/desktop lock across an OS counter read.
        status["system_metrics"] = self.sys_monitor.snapshot()
        return dict(type="state_update", status=status, windows=windows)

    def _apply_config(self, config, *, reset_mode=False, sync_taskbar=False, reason=""):
        old, self.config = self.config, config
        if reset_mode or (self._previous_mode and not config["auto_play_mode_on_sinmai"]):
            self._previous_mode = None
            self.mode = config["mode"]
            reset_mode = True
        changed_hide = old["dock_bar"]["auto_hide_in_play"] != config["dock_bar"]["auto_hide_in_play"]
        self._refresh_geometry(reset_visibility=reset_mode or (changed_hide and self.mode == "play"),
                               sync_taskbar=sync_taskbar)
        if (self.hotkeys and self._thread and not self._stop.is_set()
                and old["hotkeys"] != config["hotkeys"]):
            self.hotkeys.reload(config["hotkeys"])
        buttons = config["cabinet_buttons"]
        if self._thread and not self._stop.is_set() and old["cabinet_buttons"] != buttons:
            self._reload_cabinet_keys()
            if self.cabinet_io_listener:
                self.cabinet_io_listener.reload(buttons["bindings"],
                                                enabled=bool(buttons.get("io_hid_enabled", True)))
        self._notify(reason)

    def _check_geometry_bounds(self, patch):
        # Validate partial edits against the configured canvas before saving.
        # The physical monitor may differ and is handled by compute_zones.
        def merged(key):
            fields = patch.get(key, {})
            if not isinstance(fields, dict) or any(type(v) is not int for v in fields.values()):
                raise ValueError(f"Expected integer geometry fields in {key}")
            return self.config[key] | fields

        screen = merged("screen")
        top = Rect.from_dict(merged("top_zone"))
        circle = merged("bottom_circle")
        width, height = screen["width"], screen["height"]
        if top.x < 0 or top.y < 0 or top.right > width or top.bottom > height:
            raise ValueError("top_zone exceeds screen bounds")
        r = circle["radius"]
        if not (r <= circle["cx"] <= width - r and r <= circle["cy"] <= height - r):
            raise ValueError("bottom_circle exceeds screen bounds")

    def update_config(self, patch: dict) -> dict:
        with self._touch_transition():
            circle = patch.get("bottom_circle")
            if isinstance(circle, dict) and circle.keys() - {"cx", "cy", "radius", "margin"}:
                raise ValueError("Invalid bottom_circle fields")
            if patch.keys() & {"screen", "top_zone", "bottom_circle"}:
                self._check_geometry_bounds(patch)
            self._apply_config(self.config_manager.update(patch), reset_mode="mode" in patch,
                               sync_taskbar="hide_native_taskbar" in patch)
            # Saving the settings form always posts both input sections.
            # Only an explicit mode selection may end emergency yield.
            if "mode" in patch:
                self._emergency_yield = False
        return self.get_status()

    def reset_config(self, keep_paths: bool = True) -> dict:
        with self._touch_transition():
            self._apply_config(self.config_manager.reset(keep_paths), reset_mode=True)
            self._emergency_yield = False
        return self.get_status()

    def set_mode(self, mode: str, reason: str = "") -> dict:
        with self._touch_transition("play_mode" if mode == "play" else ""):
            self._apply_config(self.config_manager.update({"mode": mode}),
                               reset_mode=True, reason=reason)
            self._emergency_yield = False
        return self.get_status()

    def set_work_area_locked(self, locked: bool) -> dict:
        return self.update_config({"work_area_lock_enabled": locked})

    def _target(self, zone):
        if not isinstance(zone, str):
            raise ValueError(f"Invalid target zone: {zone}")
        if zone.startswith("secondary_") and not self._zones["is_dual_screen"]:
            raise ValueError("Secondary screen zone requires dual-screen mode")
        if zone.removeprefix("secondary_") not in TARGETS:
            raise ValueError(f"Invalid target zone: {zone}")
        return Rect.from_dict(self._zones["absolute"][zone])

    def _window(self, hwnd):
        for win in self.get_windows():
            if win["hwnd"] == hwnd:
                return win
        raise LookupError(f"No managed window: {hwnd}")

    def _move(self, hwnd, rect, activate):
        self._last_move[hwnd] = time.monotonic()
        return self.ops.move_window_to_rect(hwnd, rect.to_dict(), unmaximize=True, activate=activate)

    def move_window(self, hwnd: int, zone: str, activate: bool = True) -> dict:
        with self._lock:
            target = self._target(zone)
            rect = Rect.from_dict(self._window(hwnd)["rect"])
            fitted = geometry.fit_rect_into_zone(rect, target)
            ok = self._move(hwnd, fitted, activate)
            self._notify()
            return {"ok": ok, "rect": fitted.to_dict()}

    def focus_window(self, hwnd: int) -> bool:
        with self._lock:
            win = self._window(hwnd)
            if win["is_minimized"]:
                self.ops.focus_window(hwnd)  # Restore before reading the real bounds.
                win = self._window(hwnd)
            if win["is_occluded"]:
                target = self._target(self.config["default_target_zone"])
                rect = geometry.fit_rect_into_zone(Rect.from_dict(win["rect"]), target)
                self._move(hwnd, rect, False)
            ok = self.ops.focus_window(hwnd)
            self._notify()
            return ok

    def minimize_window(self, hwnd: int) -> bool:
        with self._lock:
            self._window(hwnd)
            ok = self.ops.minimize_window(hwnd)
            self._notify()
            return ok

    def close_window(self, hwnd: int) -> bool:
        with self._lock:
            self._window(hwnd)
            ok = self.ops.close_window(hwnd)
            self._notify()
            return ok

    def gather_all_windows(self, zone: str = DEFAULT_CIRCLE, tile: bool = False,
                           only_occluded: bool = False) -> dict:
        with self._lock:
            target = self._target(zone)
            windows = [w for w in self.get_windows() if not only_occluded or self._auto_move_candidate(w)]
            rects = (geometry.tile_rects_in_zone(len(windows), target) if tile else
                     [geometry.fit_rect_into_zone(Rect.from_dict(w["rect"]), target)
                      for w in windows])
            moved = sum(bool(self._move(w["hwnd"], rect, False)) for w, rect in zip(windows, rects))
            self._notify()
            return {"ok": True, "moved": moved, "attempted_count": len(windows),
                    "moved_count": moved, "failed_count": len(windows) - moved}

    gather_windows = gather_all_windows

    def move_foreground_to_zone(self, zone: str) -> dict:
        return self.move_window(self.ops.get_foreground_hwnd(), zone)

    def apply_circle_preset(self, zone: str, apply_to_active: bool = True) -> dict:
        if zone not in CIRCLE_TARGETS:
            raise ValueError(f"Invalid circle preset: {zone}")
        with self._lock:
            self.config = self.config_manager.update({
                "default_target_zone": zone, "work_area_zone": zone,
            })
            # The preset selects an existing rectangle. Reassert it even if
            # Windows reset the work area while the same preset was selected.
            self._occluded.clear()
            self._sync_work_area(force=True)
            if apply_to_active:
                # EnumWindows supplies Z order even when the dock owns the foreground.
                for win in self.get_windows():
                    if not win["is_minimized"]:
                        rect = Rect.from_dict(win["rect"])
                        fitted = geometry.fit_rect_into_zone(rect, self._target(zone))
                        self._move(win["hwnd"], fitted, True)
                        break
            self._notify()
        return self.get_status()

    def show_desktop(self) -> dict:
        with self._lock:
            count = sum(1 for win in self.get_windows()
                        if not win["is_minimized"] and self.ops.minimize_window(win["hwnd"]))
            if self.on_keep_desktop_bottom:
                self.on_keep_desktop_bottom()
            self._notify()
            return {"ok": True, "minimized_count": count}

    def emergency_recover(self) -> dict:
        with self._touch_lock:
            with self._lock:
                self._emergency_yield = True
                self.hardware_test_active = False
            self._release_touch("emergency_recover")
            return self._recover_desktop()

    def _recover_desktop(self) -> dict:
        with self._lock:
            try:
                self.restore_work_area()
                self._apply_config(self.config_manager.update({
                    "mode": "debug", "work_area_lock_enabled": False,
                    "hide_native_taskbar": False}), reset_mode=True)
            except BaseException:
                # Even a failed work area restore or config write must release Explorer.
                self._set_native_taskbar_visible(True)
                raise
            self.gather_all_windows(only_occluded=True)
        return self.get_status()

    def get_games(self) -> list[dict]:
        with self._lock:
            return deepcopy(self.config["games"])

    def _games_changed(self, games: list[dict]) -> list[dict]:
        self.config["games"] = games
        self._notify()
        return deepcopy(games)

    def add_game(self, data: dict) -> list[dict]:
        with self._lock:
            return self._games_changed(self.config_manager.add_game(data))

    def update_game(self, game_id: str, patch: dict) -> list[dict]:
        with self._lock:
            return self._games_changed(self.config_manager.update_game(game_id, patch))

    def remove_game(self, game_id: str) -> list[dict]:
        with self._lock:
            return self._games_changed(self.config_manager.remove_game(game_id))

    def _game(self, game_id: str) -> dict:
        for game in self.config["games"]:
            if game["id"] == game_id:
                return game
        raise KeyError(game_id)

    def _check_launch_conflict(self):
        if self._handing_off or self._launch_pending() or self.game_running:
            raise LaunchConflictError(LaunchConflictError.detail)

    @contextmanager
    def _game_handoff(self, game=True):
        if not game:
            yield
            return
        # Suppress input from all devices before draining the first one.
        # The caller holds _touch_lock until launch has been registered.
        with self._lock:
            self._check_launch_conflict()
            self._handing_off = True
            self.hardware_test_active = False
        try:
            self._release_touch("game_launch", required=True)
            yield
        finally:
            with self._lock:
                self._handing_off = False

    @contextmanager
    def _launch_ready(self, game_id=None):
        # Reject a request arriving while another thread drains hardware,
        # even if that launch ultimately fails and never arms its deadline.
        self._check_launch_conflict()
        # Keep poll/config/resume excluded from validation through _begin_launch.
        with self._touch_lock:
            with self._lock:
                if self._stop.is_set():
                    raise RuntimeError("Guard is stopping")
                self._check_launch_conflict()
                sinmai = game_id is None
                game = self.config["sinmai"] if sinmai else self._game(game_id)
                raw = game.get("exe_path" if sinmai else "path", "").strip()
                if raw:
                    native.validate_launch(raw, game.get("args", ""), game.get("working_dir", ""))
                path = os.path.expandvars(raw)
                if not path or not Path(path).expanduser().is_file():
                    raise ValueError("Sinmai.exe 路径为空或不存在" if sinmai
                                     else "游戏启动路径为空或文件不存在")
            with self._game_handoff(), self._lock:
                if self._stop.is_set():
                    raise RuntimeError("Guard is stopping")
                yield game, path

    def launch_game(self, game_id: str) -> dict:
        with self._launch_ready(game_id) as (game, path):
            if self.panel_open:
                self.close_panel()
            pid = self.ops.launch_program(path, game.get("args", ""), game.get("working_dir", ""),
                                          run_as_admin=bool(game.get("run_as_admin", False)))
            self._begin_launch(pid, path, game.get("watch_process", ""))
            if self.config["auto_play_mode_on_sinmai"]:
                self._enter_auto_play_locked()
            self._notify()
            return {"ok": True, "pid": pid, "game_id": game_id}

    def get_game_cover_path(self, game_id: str) -> Path | None:
        with self._lock:
            raw = self._game(game_id).get("cover_path", "")
        return self._image_path(raw)

    def launch_sinmai(self) -> dict:
        with self._launch_ready() as (game, path):
            pid = self.ops.launch_program(path, game["args"], game["working_dir"])
            self._begin_launch(pid, path, "Sinmai.exe")
            message = ""
            if self.config["auto_play_mode_on_sinmai"]:
                if pid and not self.sinmai_running and self.mode != "play":
                    message = "检测到 Sinmai.exe 运行，已自动切入游玩模式"
                self._enter_auto_play_locked()
                if pid and pid not in self.sinmai_pids:
                    self.sinmai_pids.append(pid)
                    self.sinmai_running = True
                    self.active_game_names = _unique_names([*self.active_game_names, "Sinmai.exe"])
            self._notify(message)
            return {"ok": True, "pid": pid}

    def _game_watch_for_app(self, path: str, resolved: str) -> str | None:
        """None denotes an ordinary app. Keep the original link for ShellExecute."""
        def identity(raw):
            return os.path.normcase(os.path.abspath(os.path.expanduser(os.path.expandvars(raw.strip()))))

        targets = {identity(path)}
        if resolved:
            targets.add(identity(resolved))
        exe = executable_name(os.path.expandvars(resolved or path))
        for game in self.config["games"]:
            if game.get("path") and identity(game["path"]) in targets:
                return game.get("watch_process") or exe
        legacy = self.config["sinmai"]["exe_path"]
        if legacy and identity(legacy) in targets:
            return "Sinmai.exe"
        if exe and exe.casefold() in {name.casefold() for name in _effective_game_processes(self.config)}:
            return exe
        return None

    def _launch_app(self, path, args, cwd, *, close_panel=False, **options):
        """A pinned/desktop shortcut can point at the very same game."""
        native.validate_launch(path, args, cwd)
        resolved = (self.ops.resolve_shortcut_target(path)
                    if os.path.expandvars(path.strip()).lower().endswith(".lnk") else "")
        if self._handing_off:
            with self._lock:
                if self._game_watch_for_app(path, resolved) is not None:
                    self._check_launch_conflict()
        with self._touch_lock:
            with self._lock:
                if self._stop.is_set():
                    raise RuntimeError("Guard is stopping")
                watch = self._game_watch_for_app(path, resolved)
                if watch is not None:
                    self._check_launch_conflict()
                if close_panel and self.panel_open:
                    self.close_panel()
            with self._game_handoff(watch is not None):
                if self._stop.is_set():
                    raise RuntimeError("Guard is stopping")
                pid = self.ops.launch_program(path, args, cwd, **options)
                if watch is not None:
                    with self._lock:
                        self._begin_launch(pid, path, watch)
                        if self.config["auto_play_mode_on_sinmai"]:
                            self._enter_auto_play_locked()
                        self._notify()
                return pid

    def launch_shortcut(self, shortcut_id: str | None = None, path: str | None = None,
                        args: str = "", working_dir: str = "") -> dict:
        if shortcut_id is not None:
            if not shortcut_id.strip() or path is not None or args or working_dir:
                raise ValueError("Provide a shortcut id or a direct launch, not both")
            item = next((s for s in self.get_config()["shortcuts"] if s["id"] == shortcut_id), None)
            if item is None:
                raise LookupError(f"Unknown shortcut: {shortcut_id}")
            path, args, working_dir = item["path"], item.get("args", ""), item.get("working_dir", "")
        if not path or not all(isinstance(v, str) for v in (path, args, working_dir)):
            raise ValueError("Expected shortcut id or path and string arguments")
        self._launch_app(path, args, working_dir)
        return {"ok": True}

    def add_shortcut(self, data: dict) -> list[dict]:
        with self._lock:
            self.config["shortcuts"] = self.config_manager.add_shortcut(data)
            self._notify()
            return deepcopy(self.config["shortcuts"])

    def remove_shortcut(self, shortcut_id: str) -> list[dict]:
        with self._lock:
            self.config["shortcuts"] = self.config_manager.remove_shortcut(shortcut_id)
            self._notify()
            return deepcopy(self.config["shortcuts"])

    def get_desktop_apps(self) -> list[dict]:
        with self._lock:
            return deepcopy(self.config["desktop_apps"])

    def _desktop_apps_changed(self, apps: list[dict]) -> list[dict]:
        self.config["desktop_apps"] = apps
        self._notify()
        return deepcopy(apps)

    def add_desktop_app(self, data: dict) -> list[dict]:
        with self._lock:
            return self._desktop_apps_changed(self.config_manager.add_desktop_app(data))

    def update_desktop_app(self, app_id: str, patch: dict) -> list[dict]:
        with self._lock:
            return self._desktop_apps_changed(self.config_manager.update_desktop_app(app_id, patch))

    def remove_desktop_app(self, app_id: str) -> list[dict]:
        with self._lock:
            return self._desktop_apps_changed(self.config_manager.remove_desktop_app(app_id))

    def _desktop_app(self, app_id: str) -> dict:
        for app in self.config["desktop_apps"]:
            if app["id"] == app_id:
                return app
        raise KeyError(app_id)

    def get_desktop_app_icon(self, app_id: str) -> tuple[Path | None, bytes | None]:
        with self._lock:
            app = self._desktop_app(app_id)
            raw = app.get("icon_path", "").strip()
            target = app["path"]
        if raw.startswith("preset:"):
            return None, None
        path = self._icon_image_path(raw)
        if path:
            return path, None
        return None, icon_extract.extract_icon_png(target, size=64)

    def launch_desktop_app(self, app_id: str) -> dict:
        with self._lock:
            item = self._desktop_app(app_id)
            args, cwd = item.get("args", ""), item.get("working_dir", "")
            if not isinstance(args, str) or not isinstance(cwd, str):
                raise ValueError("Expected string arguments and working directory")
        pid = self._launch_app(item["path"], args, cwd, close_panel=True,
                               run_as_admin=bool(item.get("run_as_admin", False)))
        if self.on_keep_desktop_bottom:
            self.on_keep_desktop_bottom()
        return {"ok": True, "pid": pid}

    def get_desktop_shortcuts(self) -> list[dict]:
        scan = getattr(self.ops, "scan_windows_desktop_shortcuts", None)
        try:
            return list(scan()) if scan else []
        except Exception:
            log.exception("Desktop shortcut scan failed")
            return []

    def import_desktop_shortcuts(self, replace: bool = False) -> list[dict]:
        shortcuts = self.get_desktop_shortcuts()
        with self._lock:
            next_apps = [] if replace else self.config["desktop_apps"].copy()
            seen = {os.path.normcase(os.path.normpath(app["path"].strip())) for app in next_apps}
            for shortcut in shortcuts:
                if len(next_apps) >= MAX_DESKTOP_APPS:
                    break
                if not isinstance(shortcut, dict):
                    continue
                name, path = shortcut.get("name"), shortcut.get("path")
                if not all(isinstance(s, str) and s.strip() and not any(c in s for c in "\0\r\n")
                           for s in (name, path)):
                    continue
                name, path = name.strip(), path.strip()
                if native.is_launcher_shortcut(name) or native.is_launcher_shortcut(path):
                    continue
                normalized = os.path.normcase(os.path.normpath(path))
                if normalized in seen:
                    continue
                seen.add(normalized)
                next_apps.append({
                    "id": uuid4().hex, "name": name, "path": path, "args": "",
                    "working_dir": "", "icon": "app", "icon_path": "",
                    "color": "#1677ff", "run_as_admin": False,
                })
            if not next_apps or next_apps == self.config["desktop_apps"]:
                return self.get_desktop_apps()
            saved = self.config_manager.update({"desktop_apps": next_apps})
            return self._desktop_apps_changed(saved["desktop_apps"])

    def get_wallpaper_path(self) -> Path | None:
        with self._lock:
            raw = self.config.get("appearance", {}).get("wallpaper_path", "")
        return self._image_path(raw)

    def get_center_logo_path(self) -> Path | None:
        with self._lock:
            raw = self.config.get("appearance", {}).get("center_logo", "")
        return self._icon_image_path(raw)

    @staticmethod
    def _icon_image_path(raw: str) -> Path | None:
        return WindowGuardService._image_path(raw.strip(), ICON_EXTENSIONS)

    @staticmethod
    def _image_path(raw: str, extensions=WALLPAPER_EXTENSIONS) -> Path | None:
        if not raw.strip():
            return None
        try:
            path = native.local_asset_path(raw)
            if path and path.suffix.lower() in extensions and path.is_file():
                return path
        except (OSError, ValueError, RuntimeError):
            return None
        return None

    def open_system_tool(self, tool: str) -> bool:
        if tool not in ("taskmgr", "explorer", "powershell", "cmd", "osk",
                        "settings", "display", "wifi", "sound"):
            raise ValueError("Invalid system tool")
        return self.ops.open_system_tool(tool)

    def volume_action(self, action: str) -> bool:
        if action not in ("up", "down", "mute"):
            raise ValueError("Invalid volume action")
        return self.ops.send_volume_action(action)

    def power_action(self, action: str, confirm: bool) -> bool:
        if confirm is not True or action not in ("lock", "restart", "shutdown"):
            raise ValueError("A valid power action and confirm=true are required")
        return self.ops.execute_power_action(action)

    def get_autostart(self) -> dict:
        return self.autostart.get_autostart_status()

    def set_autostart(self, enabled: bool) -> dict:
        status = self.autostart.set_autostart(enabled)
        self._notify()
        return status

    def set_hud_expanded(self, expanded: bool) -> dict:
        with self._lock:
            if self.on_hud_expand:
                self.on_hud_expand(expanded)
            self.hud_expanded = expanded
            self._notify()
            return {"ok": True, "hud_expanded": expanded}

    def set_hud_visible(self, visible: bool) -> dict:
        with self._lock:
            self._refresh_geometry(visible=visible)
            self._notify()
            return {"ok": True, "hud_visible": visible}

    def _select_panel_tab(self, tab: str):
        if tab not in PANEL_TABS:
            raise ValueError(f"Invalid panel tab: {tab}")
        self.panel_tab = tab
        if tab != "hwtest":
            self.hardware_test_active = False

    def set_panel_tab(self, tab: str) -> dict:
        with self._lock:
            self._select_panel_tab(tab)
            self._notify()
            return {"ok": True, "panel_open": self.panel_open, "panel_tab": self.panel_tab,
                    "hardware_test_active": self.hardware_test_active}

    def open_panel(self, tab: str = "start") -> dict:
        with self._lock:
            if self.fullscreen_yielding:
                return {"ok": False, "panel_open": False, "panel_tab": self.panel_tab}
            self._select_panel_tab(tab)
            self.panel_open = True
            self._reload_cabinet_keys()
            if self.on_panel_open:
                self.on_panel_open(self.get_zones(), tab)
            self._notify()
            return {"ok": True, "panel_open": True, "panel_tab": tab}

    def _close_panel(self):
        self.hardware_test_active = False
        if self.on_panel_close:
            self.on_panel_close()
        if self.panel_open:
            self.panel_open = False
            self._reload_cabinet_keys()

    def close_panel(self) -> dict:
        with self._lock:
            self._close_panel()
            self._notify()
            return {"ok": True, "panel_open": False}

    def start_practice_tour(self) -> dict:
        with self._lock:
            if self.panel_open:
                self.close_panel()
            if self.calibration_open:
                self.close_calibration()
            self.show_desktop()
        self._broadcast({"type": "start_practice_tour", "ts": time.time()})
        return {"ok": True}

    def open_calibration(self) -> dict:
        with self._lock:
            if self.on_calibration_open:
                self.on_calibration_open(self.get_zones())
            self.calibration_open = True
            self._notify()
            return {"ok": True, "calibration_open": True}

    def close_calibration(self) -> dict:
        with self._lock:
            if self.calibration_open and self.on_calibration_close:
                self.on_calibration_close()
            self.calibration_open = False
            self._notify()
            return {"ok": True, "calibration_open": False}

    def pick_file(self, title: str, file_types: list[str] | None = None) -> str | None:
        return self.on_pick_file(title, file_types) if self.on_pick_file else None

    def handle_hotkey(self, action: str):
        with self._touch_lock:
            if self._stop.is_set():
                return
            try:
                if action == "toggle_mode":
                    self.set_mode("play" if self.mode == "debug" else "debug")
                elif action == "gather_all":
                    self.gather_all_windows(self.config["default_target_zone"])
                elif action == "move_active_top":
                    self.move_foreground_to_zone("top")
                elif action == "move_active_circle":
                    zone = self.work_area_zone
                    self.move_foreground_to_zone(zone if zone in CIRCLE_TARGETS else DEFAULT_CIRCLE)
                elif action == "toggle_hud":
                    self.set_hud_visible(not self.hud_visible)
                elif action == "emergency_recover":
                    self.emergency_recover()
            except LookupError:
                log.debug("Foreground window is not managed")
