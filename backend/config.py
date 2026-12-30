"""Thread-safe JSON configuration for Maimai-Win-Launcher."""

import json
import os
import re
from copy import deepcopy
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from threading import RLock
from uuid import uuid4

from .geometry import DISPLAY_PRESETS


_GAME_OPTIONS = {"run_as_admin": False}
_APP_OPTIONS = {"icon_path": "", "run_as_admin": False}
MAX_DESKTOP_APPS = 16

DEFAULT_CONFIG = {
    "onboarding_completed": False,
    "monitor_index": 0,
    "display_preset": "auto",
    "dual_primary_side": "left",
    "screen": {"width": 1080, "height": 1920},
    "top_zone": {"x": 0, "y": 0, "width": 1080, "height": 450},
    "dock_bar": {"height": 56, "auto_hide_in_play": True},
    "bottom_circle": {"cx": 540, "cy": 1380, "radius": 540, "margin": 16},
    "default_target_zone": "circle_4_3",
    "work_area_zone": "circle_4_3",
    "mode": "debug",
    "auto_guard_enabled": True,
    "work_area_lock_enabled": True,
    "hide_native_taskbar": True,
    "auto_play_mode_on_sinmai": True,
    "game_processes": ["Sinmai.exe", "amdaemon.exe"],
    "whitelist_processes": [
        "Sinmai.exe", "amdaemon.exe", "Maimai-Win-Launcher.exe", "MaimaiCabDock.exe", "TextInputHost.exe",
        "SearchHost.exe", "ShellExperienceHost.exe", "StartMenuExperienceHost.exe",
    ],
    "sinmai": {"exe_path": "", "args": "", "working_dir": ""},
    "games": [
        {"id": "sinmai_default", "name": "舞萌 DX (Sinmai)", "subtitle": "SEGA Arcade",
         "tag": "DX", "path": "", "args": "", "working_dir": "",
         "watch_process": "Sinmai.exe", "cover_path": "", "accent": "#ff5e9c", **_GAME_OPTIONS},
    ],
    "appearance": {
        "theme": "sky_light",
        "center_logo": "prism_star",
        "wallpaper_path": "",
        "wallpaper_opacity": 0.4,
        "show_top_clock": True,
    },
    "desktop_apps": [
        {"id": "explorer", "name": "此电脑", "path": "explorer.exe",
         "args": "", "working_dir": "", "icon": "folder", "color": "#0ea5e9", **_APP_OPTIONS},
        {"id": "powershell", "name": "终端", "path": "powershell.exe",
         "args": "", "working_dir": "", "icon": "terminal", "color": "#6366f1", **_APP_OPTIONS},
        {"id": "notepad", "name": "记事本", "path": "notepad.exe",
         "args": "", "working_dir": "", "icon": "file", "color": "#10b981", **_APP_OPTIONS},
        {"id": "taskmgr", "name": "任务管理", "path": "taskmgr.exe",
         "args": "", "working_dir": "", "icon": "cpu", "color": "#f59e0b", **_APP_OPTIONS},
        {"id": "osk", "name": "屏幕键盘", "path": "osk.exe",
         "args": "", "working_dir": "", "icon": "keyboard", "color": "#ec4899", **_APP_OPTIONS},
        {"id": "settings", "name": "系统设置", "path": "ms-settings:",
         "args": "", "working_dir": "", "icon": "settings", "color": "#64748b", **_APP_OPTIONS},
    ],
    "shortcuts": [],
    "touch_sensor": {
        "enabled": True,
        "port": "COM3",
        "baudrate": 9600,
        "send_stat_on_open": True,
        "send_halt_on_close": True,
    },
    "led_output": {
        "enabled": True, "mode": "prism_guide", "brightness": 0.75,
        "serial_port": "", "serial_baudrate": 115200,
    },
    "hid_input": {
        "enabled": True,
        "player": 1,  # 0: both players
        # PDX and FLTouch have no player bit. Optional /api/hid-devices paths.
        "touch_paths": {"1": "", "2": ""},
        "hotplug_interval_ms": 1000,
        "release_settle_ms": 120,
        "profiles": {
            "sega_io4": True, "maimoller": True, "adx_hid": True, "npro_dx": True,
            "npro_winusb": True, "pdx_touch": True, "fl_touch": True,
        },
    },
    "cabinet_buttons": {
        "enabled": True,
        "swallow_keys": True,
        "global_in_debug": True,
        "io_hid_enabled": True,
        "bindings": {
            "q": "top_left", "w": "top_right", "e": "upper_right", "d": "right",
            "c": "confirm", "x": "back", "z": "left", "a": "upper_left",
        },
    },
    "hotkeys": {
        "toggle_mode": "ctrl+alt+d",
        "gather_all": "ctrl+alt+g",
        "move_active_top": "ctrl+alt+t",
        "move_active_circle": "ctrl+alt+c",
        "toggle_hud": "ctrl+alt+h",
        "emergency_recover": "ctrl+alt+k",
    },
}


def _merge(base: dict, patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise ValueError("Expected a configuration object")
    result = deepcopy(base)
    for key, value in patch.items():
        if isinstance(base.get(key), dict) and isinstance(value, dict):
            result[key] = _merge(base[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _check_types(data: dict, schema: dict, prefix: str = "") -> None:
    for key, default in schema.items():
        value = data.get(key)
        if type(value) is not type(default):
            raise ValueError(f"Invalid type for {prefix}{key}")
        if isinstance(default, dict):
            _check_types(value, default, prefix + key + ".")


def executable_name(path: str) -> str:
    path = path.strip()
    return PureWindowsPath(path).name if path.lower().endswith(".exe") else ""


def _validate_entries(entries: list, label: str, *, require_path=True, options=None) -> None:
    ids = set()
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError(f"Invalid {label}")
        for key in (("id", "name", "path") if require_path else ("id", "name")):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise ValueError(f"Missing {label} {key}")
        if item["id"] in ids:
            raise ValueError(f"Duplicate {label} id")
        if item["id"] in (".", "..") or re.search(r"[/\\\x00-\x1f]", item["id"]):
            raise ValueError(f"Invalid {label} id")
        for field in ("path", "args", "working_dir", "icon", "color"):
            value = item.get(field, "")
            if not isinstance(value, str) or any(ch in value for ch in "\0\r\n"):
                raise ValueError(f"Invalid {label} {field}")
        ids.add(item["id"])
        # Lists replace rather than merge. Normalize legacy and newly added
        # entries on the private copy shared by load/save and all CRUD paths.
        if options:
            for key, default in options.items():
                item.setdefault(key, default)
            _check_types(item, options, label + ".")


def _validate(config: dict) -> None:
    appearance = config.get("appearance")
    # JSON.stringify serializes slider endpoints as 0 and 1, not floats.
    if isinstance(appearance, dict) and type(appearance.get("wallpaper_opacity")) is int:
        if appearance["wallpaper_opacity"] in (0, 1):
            appearance["wallpaper_opacity"] = float(appearance["wallpaper_opacity"])
    led = config.get("led_output")
    if isinstance(led, dict) and type(led.get("brightness")) is int and led["brightness"] in (0, 1):
        led["brightness"] = float(led["brightness"])
    _check_types(config, DEFAULT_CONFIG)
    if config["display_preset"] not in DISPLAY_PRESETS:
        raise ValueError("Invalid display_preset")
    if config["dual_primary_side"] not in ("left", "right"):
        raise ValueError("Invalid dual_primary_side")
    for group in ("screen", "top_zone", "bottom_circle", "dock_bar"):
        for key, default in DEFAULT_CONFIG[group].items():
            if type(default) is int and not -2**31 <= config[group][key] < 2**31:
                raise ValueError(f"Invalid coordinate {group}.{key}")
    sensor = config["touch_sensor"]
    if sensor["port"] and not re.fullmatch(r"COM[1-9][0-9]{0,2}", sensor["port"], re.I):
        raise ValueError("Invalid touch_sensor.port")
    sensor["port"] = sensor["port"].upper()
    if led.keys() != DEFAULT_CONFIG["led_output"].keys():
        raise ValueError("Unknown led_output entry")
    if led["mode"] not in ("prism_guide", "prism_rainbow", "off"):
        raise ValueError("Invalid led_output.mode")
    if not 0 <= led["brightness"] <= 1:
        raise ValueError("Invalid led_output.brightness")
    port = led["serial_port"] = led["serial_port"].upper()
    if port and not re.fullmatch(r"COM[1-9][0-9]{0,2}", port):
        raise ValueError("Invalid led_output.serial_port")
    if port and port == sensor["port"] and led["enabled"] and sensor["enabled"]:
        raise ValueError("LED and touch require separate COM ports")
    if not 1200 <= led["serial_baudrate"] <= 4_000_000:
        raise ValueError("Invalid led_output.serial_baudrate")
    if not 1200 <= sensor["baudrate"] <= 4_000_000:
        raise ValueError("Invalid touch_sensor.baudrate")
    hid = config["hid_input"]
    if hid["player"] not in (0, 1, 2):
        raise ValueError("Invalid hid_input.player")
    paths = hid["touch_paths"]
    if paths.keys() != {"1", "2"} or any("\0" in p for p in paths.values()):
        raise ValueError("Invalid hid_input.touch_paths")
    for key, path in paths.items():
        paths[key] = path.strip()
    if paths["1"] and paths["1"].casefold() == paths["2"].casefold():
        raise ValueError("Duplicate hid_input.touch_paths")
    if not 200 <= hid["hotplug_interval_ms"] <= 10000:
        raise ValueError("Invalid hid_input.hotplug_interval_ms")
    if not 0 <= hid["release_settle_ms"] <= 2000:
        raise ValueError("Invalid hid_input.release_settle_ms")
    # _check_types validates all known fields, including strict bool vs int.
    if hid["profiles"].keys() != DEFAULT_CONFIG["hid_input"]["profiles"].keys():
        raise ValueError("Unknown hid_input.profiles entry")
    for key, action in config["cabinet_buttons"]["bindings"].items():
        if not all(isinstance(s, str) and s.strip() for s in (key, action)):
            raise ValueError("Expected non-empty cabinet button keys and actions")
    for key in ("screen", "top_zone"):
        if min(config[key]["width"], config[key]["height"]) <= 0:
            raise ValueError(f"{key} dimensions must be positive")
    if not 36 <= config["dock_bar"]["height"] <= config["top_zone"]["height"] - 80:
        raise ValueError("dock_bar.height must be >= 36 and leave >= 80 pixels")
    circle = config["bottom_circle"]
    if circle["radius"] < 100 or not 0 <= circle["margin"] < circle["radius"] - 60:
        raise ValueError("Invalid bottom_circle radius or margin")
    if config["mode"] not in ("debug", "play", "paused"):
        raise ValueError("Invalid mode")
    for key in ("default_target_zone", "work_area_zone"):
        if config[key] not in ("top", "circle_4_3", "circle_square", "circle_wide"):
            raise ValueError(f"Invalid {key}")
    appearance = config["appearance"]
    if appearance["theme"] not in ("sky_light", "sakura_light", "mint_light", "mist_gray"):
        raise ValueError("Invalid appearance.theme")
    if not 0.0 <= appearance["wallpaper_opacity"] <= 1.0:
        raise ValueError("Invalid appearance.wallpaper_opacity")
    for key in ("game_processes", "whitelist_processes"):
        if not all(isinstance(name, str) for name in config[key]):
            raise ValueError(f"Expected strings in {key}")
    _validate_entries(config["shortcuts"], "shortcut")
    _validate_entries(config["desktop_apps"], "desktop app", options=_APP_OPTIONS)
    _validate_entries(config["games"], "game", require_path=False, options=_GAME_OPTIONS)
    for game in config["games"]:
        if not all(isinstance(v, str) for k, v in game.items() if k not in _GAME_OPTIONS):
            raise ValueError("Expected string game fields")


class ConfigManager:
    def __init__(self, config_path: Path):
        self.config_path = Path(config_path)
        self._lock = RLock()

    def load(self) -> dict:
        with self._lock:
            path = self.config_path
            try:
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
                config = _merge(DEFAULT_CONFIG, raw)
                _validate(config)
            except FileNotFoundError:
                return self.save(DEFAULT_CONFIG)
            except ValueError:
                backup = path.with_name(f"{path.name}.{uuid4().hex}.bak")
                path.rename(backup)
                return self.save(DEFAULT_CONFIG)
            # Distinguish an intentionally cleared v3 library from an empty legacy one.
            cleared = config.pop("_games_cleared", False)
            legacy = config["sinmai"]
            if not raw.get("games") and not cleared and legacy["exe_path"].strip():
                config["games"] = [dict(DEFAULT_CONFIG["games"][0], path=legacy["exe_path"],
                                        args=legacy["args"], working_dir=legacy["working_dir"])]
                return self.save(config)
            return config

    def save(self, config: dict) -> dict:
        with self._lock:
            data = _merge(DEFAULT_CONFIG, config)
            _validate(data)
            path = self.config_path
            path.parent.mkdir(parents=True, exist_ok=True)
            stream = NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            )
            temp = Path(stream.name)
            try:
                with stream:
                    stored = data if data["games"] else dict(data, _games_cleared=True)
                    json.dump(stored, stream, ensure_ascii=False, indent=2, allow_nan=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
            return data

    def update(self, patch: dict) -> dict:
        with self._lock:
            return self.save(_merge(self.load(), patch))

    def reset(self, keep_paths: bool = True) -> dict:
        with self._lock:
            if not keep_paths:
                return self.save(DEFAULT_CONFIG)
            current = self.load()
            kept = {key: current[key] for key in (
                "sinmai", "games", "shortcuts", "desktop_apps", "onboarding_completed"
            )}
            kept["appearance"] = {"wallpaper_path": current["appearance"]["wallpaper_path"]}
            return self.save(kept)

    def get_games(self) -> list[dict]:
        return self.load()["games"]

    def add_game(self, data: dict) -> list[dict]:
        with self._lock:
            item = _merge(dict(subtitle="", tag="GAME", args="", working_dir="",
                               watch_process="", cover_path="", accent="#38bdf8"), data)
            item.setdefault("id", uuid4().hex)
            if not isinstance(item.get("path"), str) or not item["path"].strip():
                raise ValueError("Missing game path")
            if item["watch_process"] == "":
                item["watch_process"] = executable_name(item["path"])
            config = self.load()
            config["games"].append(item)
            return self.save(config)["games"]

    def update_game(self, game_id: str, patch: dict) -> list[dict]:
        with self._lock:
            config = self.load()
            games = config["games"]
            index = self._entry_index(games, game_id)
            old = games[index]
            item = _merge(old, patch)
            if item["id"] != game_id:
                raise ValueError("Cannot change game id")
            if "path" in patch and "watch_process" not in patch:
                if not isinstance(item["path"], str):
                    raise ValueError("Expected string game path")
                inferred = executable_name(item["path"])
                if inferred or old.get("watch_process") == executable_name(old.get("path", "")):
                    item["watch_process"] = inferred
            games[index] = item
            return self.save(config)["games"]

    def remove_game(self, game_id: str) -> list[dict]:
        with self._lock:
            config = self.load()
            games = config["games"]
            del games[self._entry_index(games, game_id)]
            return self.save(config)["games"]

    def get_desktop_apps(self) -> list[dict]:
        return self.load()["desktop_apps"]

    def add_desktop_app(self, app_data: dict) -> list[dict]:
        with self._lock:
            config = self.load()
            if len(config["desktop_apps"]) >= MAX_DESKTOP_APPS:
                raise ValueError("主页软件最多支持 16 个，请先移除不需要的项目")
            item = _merge(
                {"args": "", "working_dir": "", "icon": "app", "color": "#0ea5e9"},
                app_data,
            )
            item.setdefault("id", uuid4().hex)
            config["desktop_apps"].append(item)
            return self.save(config)["desktop_apps"]

    @staticmethod
    def _entry_index(entries: list[dict], entry_id: str) -> int:
        for index, item in enumerate(entries):
            if item["id"] == entry_id:
                return index
        raise KeyError(entry_id)

    def update_desktop_app(self, app_id: str, patch: dict) -> list[dict]:
        with self._lock:
            config = self.load()
            apps = config["desktop_apps"]
            index = self._entry_index(apps, app_id)
            item = _merge(apps[index], patch)
            if item["id"] != app_id:
                raise ValueError("Cannot change desktop app id")
            apps[index] = item
            return self.save(config)["desktop_apps"]

    def remove_desktop_app(self, app_id: str) -> list[dict]:
        with self._lock:
            config = self.load()
            apps = config["desktop_apps"]
            del apps[self._entry_index(apps, app_id)]
            return self.save(config)["desktop_apps"]

    def add_shortcut(self, shortcut: dict) -> list[dict]:
        with self._lock:
            item = _merge({"args": "", "working_dir": "", "icon": "app"}, shortcut)
            item.setdefault("id", uuid4().hex)
            config = self.load()
            config["shortcuts"].append(item)
            return self.save(config)["shortcuts"]

    def remove_shortcut(self, shortcut_id: str) -> list[dict]:
        with self._lock:
            config = self.load()
            config["shortcuts"] = [
                item for item in config["shortcuts"] if item["id"] != shortcut_id
            ]
            return self.save(config)["shortcuts"]
