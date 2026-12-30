"""REST, WebSocket and launcher integration without a live Windows session."""

import asyncio
import base64
import logging
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, call, patch

from fastapi.testclient import TestClient
from PIL import Image
from starlette.datastructures import Headers
from starlette.websockets import WebSocketDisconnect

import app as desktop
from backend import autostart, server, win32_ops
from backend.config import DEFAULT_CONFIG
from backend.geometry import compute_zones
from backend.server import create_app
from backend.window_guard import WindowGuardService
from tests.test_config_and_guard import ORIGINAL, PRIMARY, fake_service, window

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                       "+A8AAQUBAScY42YAAAAASUVORK5CYII=")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.guard = fake_service(self)
        self.service = Mock(spec=WindowGuardService, wraps=self.guard)
        self.root = self.manager.config_path.parent / "absent"
        self.client = self.enterContext(TestClient(create_app(self.service, self.root)))

    def post(self, route, body=None):
        response = self.client.post("/api/" + route, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_status_config_and_monitors(self):
        self.assertEqual(self.client.app.title, "Maimai-Win-Launcher")
        status = self.client.get("/api/status").json()
        self.assertEqual(set(status), {
            "system_metrics", "is_dual_screen", "display_preset", "dual_primary_side",
            "version", "hardware_test_active", "led_output",
            "game_running", "active_game_names", "input_capture_allowed", "input_block_reason",
            "mode", "sinmai_running", "sinmai_pids", "auto_guard_enabled", "work_area_locked",
            "hud_expanded", "hud_visible", "fullscreen_yielding", "calibration_open",
            "autostart_enabled", "touch_sensor", "hid_input",
            "occluded_count", "window_count", "zones", "config", "hotkeys_status",
            "panel_open", "panel_tab", "native_taskbar_hidden", "desktop_visible", "work_area_zone"})
        self.assertEqual(status["work_area_zone"], "circle_4_3")
        self.assertIs(status["input_capture_allowed"], True)
        self.assertEqual(status["input_block_reason"], "")
        self.assertIs(status["fullscreen_yielding"], False)
        self.assertFalse(status["panel_open"])
        self.assertEqual(status["panel_tab"], "start")
        self.assertTrue(status["desktop_visible"])
        self.assertEqual((status["occluded_count"], status["window_count"]), (1, 1))
        self.assertEqual(status["mode"], "debug")
        self.assertEqual(status["config"], DEFAULT_CONFIG)
        self.assertEqual(self.client.get("/api/config").json(), DEFAULT_CONFIG)
        self.assertEqual(self.client.get("/api/monitors").json(),
                         {"monitors": [PRIMARY], "selected_index": 0})
        patch_data = {"sinmai": {"exe_path": "test.exe"}, "dock_bar": {"height": 70}}
        updated = self.client.put("/api/config", json=patch_data).json()
        self.assertEqual(updated["zones"]["absolute"]["top"]["y"], 70)
        self.assertEqual(self.manager.load(), updated["config"])
        response = self.client.put("/api/config", json={"dock_bar": {"height": 1}})
        self.assertEqual(response.status_code, 400)
        self.assertIn("dock_bar.height", response.json()["detail"])
        self.assertEqual(self.manager.load(), updated["config"])
        reset = self.post("config/reset")["config"]
        self.assertEqual(reset["sinmai"]["exe_path"], "test.exe")
        self.assertEqual(reset["dock_bar"]["height"], 56)
        self.assertEqual(self.post("config/reset", {"keep_paths": False})["config"], DEFAULT_CONFIG)

    def test_hid_devices_and_status(self):
        devices = [dict(profile="maimoller", path="MI_00", player=2, vid=0x0E8F, pid=0x1224)]
        usb = [dict(profile="pdx_touch", path="MI_01", player=0, vid=0x3356, pid=0x3003)]
        with (patch.object(self.guard.hid_service, "scan_supported_devices", return_value=devices) as scan,
              patch.object(self.guard.winusb_service, "scan_supported_devices", return_value=usb)):
            response = self.client.get("/api/hid-devices")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"devices": devices + usb})
            scan.assert_called_once_with()
        self.assertEqual(self.client.get("/api/status").json()["hid_input"], dict(
            enabled=True, connected=False, connected_devices=[], released=True,
            release_reason="", last_error=""))
        self.assertEqual(self.client.put("/api/config", json={"hid_input": {"player": True}}).status_code, 400)
        changed = self.client.put("/api/config", json={"hid_input": {"enabled": False}}).json()
        self.assertFalse(changed["hid_input"]["enabled"])
        self.assertEqual(changed["config"]["hid_input"]["player"], 1)

    def test_combined_input_status_and_failed_winusb_handoff(self):
        path = self.manager.config_path.with_name("Sinmai.exe")
        path.touch()
        self.guard.update_config({"sinmai": {"exe_path": str(path)}})
        usb, hid = self.guard.winusb_service, self.guard.hid_service
        self.guard.touch_listener = Mock()
        self.guard.touch_listener.get_status.return_value = dict(released=False)
        self.guard.touch_listener.release_sync.return_value = True
        self.assertFalse(self.client.get("/api/status").json()["hid_input"]["released"])
        self.guard.touch_listener.get_status.return_value = dict(released=True)
        self.assertTrue(self.client.get("/api/status").json()["hid_input"]["released"])
        with (patch.object(usb, "get_status", return_value=dict(connected=True, released=False,
                           connected_devices=[{"profile": "fl_touch"}], last_error="usb", release_reason="play")),
              patch.object(hid, "get_status", return_value=dict(connected=False, released=True,
                           connected_devices=[], last_error="hid", release_reason="play"))):
            self.assertEqual(self.client.get("/api/status").json()["hid_input"], dict(
                enabled=True, connected=True, released=False, connected_devices=[{"profile": "fl_touch"}],
                last_error="hid; usb", release_reason="play"))
        with patch.object(usb, "release_sync", return_value=False), self.assertLogs("backend.server", "ERROR"):
            result = self.client.post("/api/launch/sinmai")
        self.assertEqual(result.status_code, 500)
        self.assertIn("WinUSB", result.json()["detail"])
        self.ops.launch_program.assert_not_called()
        self.assertFalse(self.client.get("/api/status").json()["hid_input"]["released"])

    def test_serial_ports(self):
        self.service.list_serial_ports.return_value = ["COM3", "COM12"]
        response = self.client.get("/api/serial-ports")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ports": ["COM3", "COM12"]})
        self.service.list_serial_ports.assert_called_once_with()

    def test_geometry_bounds_checked_before_persistence(self):
        for patch_data in ({"top_zone": {"y": -1}}, {"top_zone": {"width": 1081}},
                           {"bottom_circle": {"cy": 1381}}, {"screen": {"width": 900}}):
            with self.subTest(patch=patch_data):
                response = self.client.put("/api/config", json=patch_data)
                self.assertEqual(response.status_code, 400)
                self.assertIsInstance(response.json()["detail"], str)
                self.assertEqual(self.manager.load(), DEFAULT_CONFIG)
                self.ops.set_work_area.assert_not_called()
        # Bounds must use the merged screen, not the old dimensions.
        updated = self.client.put("/api/config", json={
            "screen": {"width": 1200}, "bottom_circle": {"cx": 600}})
        self.assertEqual(updated.status_code, 200, updated.text)
        zones = updated.json()["zones"]
        self.assertEqual(zones["logical_screen"], {"width": 1200, "height": 1920})
        self.assertEqual(zones["scale"], 0.9)
        self.assertEqual(zones["relative"]["bottom_circle"]["cx"], 540)

    def test_display_settings_secondary_routes_and_metrics(self):
        status = self.client.get("/api/status").json()
        self.assertIs(status["is_dual_screen"], False)
        self.assertEqual(status["display_preset"], "auto")
        self.assertEqual(status["dual_primary_side"], "left")
        self.assertEqual(set(status["system_metrics"]), {
            "cpu_percent", "memory_percent", "memory_used_gb", "memory_total_gb",
            "network_online", "network_type", "uptime_seconds"})
        for patch_data in ({"display_preset": "auto_2p"}, {"display_preset": False},
                           {"dual_primary_side": "middle"}, {"dual_primary_side": 1}):
            response = self.client.put("/api/config", json=patch_data)
            self.assertEqual(response.status_code, 400)
            self.assertIn(next(iter(patch_data)), response.json()["detail"])
            self.assertEqual(self.manager.load(), DEFAULT_CONFIG)
        for route in ("/api/windows/101/move", "/api/actions/gather"):
            response = self.client.post(route, json={"zone": "secondary_top"})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["detail"], "Secondary screen zone requires dual-screen mode")
        self.ops.move_window_to_rect.assert_not_called()
        self.ops.enumerate_monitors.return_value = [dict(PRIMARY, width=2880, height=2560)]
        with self.client.websocket_connect("/ws/events") as ws:
            first = ws.receive_json()["status"]
            self.assertEqual(first["system_metrics"], status["system_metrics"])
            change = {"display_preset": "2k_2p", "dual_primary_side": "right"}
            updated = self.client.put("/api/config", json=change).json()
            pushed = ws.receive_json()["status"]
            self.assertEqual(pushed, updated)
            self.assertTrue(updated["is_dual_screen"])
            for key, value in change.items():
                self.assertEqual(updated[key], value)
                self.assertEqual(updated["config"][key], value)
        for zone in ("secondary_circle_4_3", "secondary_circle_wide",
                     "secondary_circle_square", "secondary_top"):
            target = updated["zones"]["absolute"][zone]
            result = self.post("windows/101/move", {"zone": zone})
            self.assertTrue(result["ok"])
            self.assertLessEqual(result["rect"]["x"] + result["rect"]["width"], 1440)
            self.assertEqual(self.post("actions/gather", {"zone": zone, "tile": True}),
                             {"ok": True, "moved": 1, "attempted_count": 1, "moved_count": 1, "failed_count": 0})
            self.ops.move_window_to_rect.assert_called_with(101, target, unmaximize=True, activate=False)

    def test_windows_and_actions(self):
        self.assertEqual(self.client.get("/api/windows").json(),
                         {"windows": [dict(window(), zone="occluded", is_occluded=True)]})
        moved = self.post("windows/101/move", {"zone": "circle_square", "activate": False})
        self.assertTrue(moved["ok"])
        self.assertGreaterEqual(moved["rect"]["y"], 1010)
        self.ops.move_window_to_rect.assert_called_with(
            101, moved["rect"], unmaximize=True, activate=False)
        for action in ("focus", "minimize", "close"):
            self.assertEqual(self.post("windows/101/" + action), {"ok": True})
            getattr(self.ops, action + "_window").assert_called_with(101)
        self.assertEqual(self.post("actions/gather", {"zone": "top", "tile": True,
                                                     "only_occluded": True}),
                         {"ok": True, "moved": 1, "attempted_count": 1, "moved_count": 1, "failed_count": 0})
        self.assertTrue(self.post("actions/work-area", {"locked": True})["work_area_locked"])
        play = self.post("actions/mode", {"mode": "play"})
        self.assertFalse(play["hud_visible"])
        self.assertFalse(play["work_area_locked"])
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        paused = self.post("actions/mode", {"mode": "paused"})
        self.assertTrue(paused["hud_visible"])
        self.assertFalse(paused["work_area_locked"])
        recovered = self.post("actions/emergency-recover")
        self.assertEqual(recovered["mode"], "debug")
        self.assertFalse(recovered["work_area_locked"])

    def test_denied_work_area_reports_effective_state_not_preference(self):
        self.ops.set_work_area.return_value = False
        with self.assertLogs("backend.window_guard", "WARNING"):
            status = self.post("actions/work-area", {"locked": True})
        self.assertTrue(status["config"]["work_area_lock_enabled"])
        self.assertFalse(status["work_area_locked"])
        self.assertFalse(self.client.get("/api/status").json()["work_area_locked"])
        self.ops.set_work_area.return_value = True
        self.assertTrue(self.post("actions/work-area", {"locked": True})["work_area_locked"])

    def test_games_crud_events_and_errors(self):
        events = []
        self.guard.subscribe(lambda event: events.append(self.guard.get_games()))
        initial = self.client.get("/api/games").json()
        self.assertEqual(initial, {"games": DEFAULT_CONFIG["games"]})
        for bad in ({"name": "Test"}, {"path": "test.exe"}, {"name": "Test", "path": " "}):
            self.assertEqual(self.client.post("/api/games", json=bad).status_code, 400)
        added = self.post("games", {"name": "Test", "path": "bin/test.exe"})["games"]
        item = added[-1]
        self.assertEqual(item["watch_process"], "test.exe")
        route = "/api/games/" + item["id"]
        self.assertEqual(self.client.put(route, json={"name": ""}).status_code, 400)
        updated = self.client.put(route, json={"path": "new.exe"}).json()["games"]
        self.assertEqual(updated[-1], dict(item, path="new.exe", watch_process="new.exe"))
        self.assertEqual(self.client.get("/api/games").json(), {"games": updated})
        self.assertEqual(self.manager.get_games(), updated)
        self.assertEqual(self.client.delete(route).json(), initial)
        self.assertEqual(events, [added, updated, initial["games"]])
        for response in (self.client.put(route, json={}), self.client.delete(route),
                         self.client.post(route + "/launch"), self.client.get(route + "/cover")):
            self.assertEqual(response.status_code, 404)

    def test_game_launch_and_running_status(self):
        self.assertEqual(self.client.post("/api/games/sinmai_default/launch").status_code, 400)
        exe = self.manager.config_path.with_name("MyCustomGame.exe")
        data = dict(name="Game", path=str(exe), args="-test", working_dir=str(exe.parent))
        key = self.post("games", data)["games"][-1]["id"]
        route = f"games/{key}/launch"
        self.assertEqual(self.client.post("/api/" + route).status_code, 400)
        self.ops.launch_program.assert_not_called()
        exe.touch()
        self.post("panel/open")
        self.assertEqual(self.post(route), {"ok": True, "pid": 123, "game_id": key})
        self.ui.panel_close.assert_called_once()
        self.ops.launch_program.assert_called_once_with(
            str(exe), "-test", str(exe.parent), run_as_admin=False)
        self.assertEqual(self.guard.mode, "play")
        for launch in (route, "launch/sinmai", "launch/shortcut"):
            response = self.client.post("/api/" + launch, json={"path": str(exe)})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {"detail": "游戏已在启动或运行中，请勿重复启动"})
        self.ops.launch_program.assert_called_once()
        self.ops.find_running_processes.return_value = [dict(pid=123, name=exe.name)]
        self.guard._check_processes()
        status = self.client.get("/api/status").json()
        self.assertEqual(status["active_game_names"], [exe.name])
        self.assertTrue(status["game_running"] and status["sinmai_running"])
        self.ops.find_running_processes.return_value = []
        self.guard._check_processes()
        self.assertEqual(self.client.post("/api/" + route).status_code, 409)
        self.guard._check_processes()
        self.assertEqual(self.guard.mode, "debug")
        self.guard.update_config({"auto_play_mode_on_sinmai": False})
        self.post(route)
        self.assertEqual(self.guard.mode, "debug")

    def test_asset_content_path_and_response_policy(self):
        folder = self.manager.config_path.parent
        bad = folder / "bad.png"
        bad.write_bytes(b"cover bytes")
        self.guard.update_game("sinmai_default", {"cover_path": str(bad)})
        self.guard.update_desktop_app("explorer", {"icon_path": str(bad)})
        self.guard.update_config({"appearance": {"center_logo": str(bad), "wallpaper_path": str(bad)}})
        for route in ("games/sinmai_default/cover", "desktop-apps/explorer/icon",
                      "center-logo", "wallpaper"):
            self.assertEqual(self.client.get("/api/" + route).status_code, 404)
        bad.write_bytes(PNG)
        response = self.client.get("/api/wallpaper")
        self.assert_png(response)
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertIn("sandbox", response.headers["content-security-policy"])
        sub = folder / "nested"
        sub.mkdir()
        for raw in (str(sub / ".." / "bad.png"), r"\\host\share\logo.png",
                    str(bad) + ":stream.png", r"\\.\COM1.png", "NUL.png"):
            with self.subTest(path=raw):
                self.assertIsNone(self.guard._image_path(raw))
        logo = bad.with_suffix(".svg")
        self.guard.update_config({"appearance": {"center_logo": str(logo)}})
        for content in (b"<html/>", b"<svg onload='x'/>", b"<svg><script/></svg>",
                        b"<!DOCTYPE svg><svg/>", b"<svg><use href='https://invalid/'/></svg>"):
            logo.write_bytes(content)
            self.assertEqual(self.client.get("/api/center-logo").status_code, 404)
        logo.write_bytes(b"<svg/>")
        self.assertEqual(self.client.get("/api/center-logo").headers["content-type"], "image/svg+xml")

    def test_game_cover_extensions_and_no_cache(self):
        route = "/api/games/sinmai_default"
        def cover(path):
            response = self.client.put(route, json={"cover_path": str(path)})
            self.assertEqual(response.status_code, 200)
            return self.client.get(route + "/cover")

        self.assertEqual(self.client.get(route + "/cover").status_code, 404)
        folder = self.manager.config_path.parent / "folder.png"
        folder.mkdir()
        for invalid in (folder, folder / "missing.png", self.manager.config_path):
            self.assertEqual(cover(invalid).status_code, 404)
        for ext in (".PNG", ".jpg", ".jpeg", ".webp", ".bmp"):
            path = folder / ("cover" + ext)
            Image.new("RGB", (2, 2)).save(path)
            response = cover(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.content, path.read_bytes())

    def test_desktop_apps_persistence_events_and_missing_ids(self):
        events = []
        self.guard.subscribe(lambda event: events.append(self.guard.get_config()["desktop_apps"]))
        initial = self.client.get("/api/desktop-apps").json()
        self.assertEqual(initial, {"apps": DEFAULT_CONFIG["desktop_apps"]})
        self.assertEqual(events, [])
        data = {"name": "Editor", "path": "editor.exe"}
        apps = self.post("desktop-apps", data)["apps"]
        item = apps[-1]
        self.assertTrue(item["id"])
        self.assertEqual(item, dict(data, id=item["id"], args="", working_dir="",
                                    icon="app", color="#0ea5e9", icon_path="", run_as_admin=False))
        self.assertEqual(apps, initial["apps"] + [item])
        self.assertEqual(self.manager.load()["desktop_apps"], apps)
        path = "/api/desktop-apps/" + item["id"]
        changes = {"name": "Edited", "args": "--test", "working_dir": "box"}
        updated = {"apps": initial["apps"] + [dict(item, **changes)]}
        self.assertEqual(self.client.put(path, json=changes).json(), updated)
        self.assertEqual(self.client.get("/api/desktop-apps").json(), updated)
        self.assertEqual(self.manager.load()["desktop_apps"], updated["apps"])
        self.assertEqual(self.client.delete(path).json(), initial)
        self.assertEqual(self.manager.load()["desktop_apps"], initial["apps"])
        self.assertEqual(events, [apps, updated["apps"], initial["apps"]])
        for response in (self.client.put(path, json=changes), self.client.delete(path),
                         self.client.post(path + "/launch")):
            self.assertEqual(response.status_code, 404)
        self.ops.launch_program.assert_not_called()

    def assert_png(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.content, PNG)

    @patch("backend.window_guard.icon_extract.extract_icon_png")
    def test_desktop_app_icon_custom_and_extracted(self, extract):
        path = self.manager.config_path.with_name("icon.png")
        path.write_bytes(PNG)
        data = dict(name="Tool", path="tool.exe", icon_path=str(path))
        app_id = self.post("desktop-apps", data)["apps"][-1]["id"]
        route = f"/api/desktop-apps/{app_id}/icon"
        self.assert_png(self.client.get(route))
        extract.assert_not_called()
        path.unlink()
        extract.return_value = PNG
        self.assert_png(self.client.get(route))
        extract.assert_called_once_with("tool.exe", size=64)

    @patch("backend.window_guard.icon_extract.extract_icon_png", return_value=None)
    def test_desktop_app_icon_not_found(self, extract):
        for icon_path in ("preset:app", ""):
            with self.subTest(icon_path=icon_path):
                data = dict(name="Tool", path="tool.exe", icon_path=icon_path)
                app_id = self.post("desktop-apps", data)["apps"][-1]["id"]
                response = self.client.get(f"/api/desktop-apps/{app_id}/icon")
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), {"detail": "App icon not found"})
                if icon_path:
                    extract.assert_not_called()
        self.assertEqual(self.client.get("/api/desktop-apps/unknown/icon").status_code, 404)
        extract.assert_called_once_with("tool.exe", size=64)

    def test_center_logo_preset_and_custom(self):
        response = self.client.get("/api/center-logo")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Center logo not found"})
        path = self.manager.config_path.with_name("logo.png")
        path.write_bytes(PNG)
        self.guard.update_config({"appearance": {"center_logo": str(path)}})
        self.assert_png(self.client.get("/api/center-logo"))

    def test_launch_pinned_app_and_settings(self):
        data = dict(name="Editor", path="editor.exe", args="--test", working_dir="box")
        app_id = self.post("desktop-apps", data)["apps"][-1]["id"]
        self.post("panel/open")
        self.assertEqual(self.post(f"desktop-apps/{app_id}/launch"), {"ok": True, "pid": 123})
        self.ops.launch_program.assert_called_once_with("editor.exe", "--test", "box", run_as_admin=False)
        self.ui.panel_close.assert_called_once()
        self.ui.bottom.assert_called_once()
        with (patch.object(win32_ops, "_u"), patch.object(os, "startfile", create=True) as launch,
              patch.object(win32_ops.subprocess, "Popen") as popen):
            self.ops.launch_program.side_effect = win32_ops.launch_program
            self.assertEqual(self.post("desktop-apps/settings/launch"), {"ok": True, "pid": 0})
            launch.assert_called_once_with("ms-settings:")
            popen.assert_not_called()

    def test_import_desktop_apps(self):
        route = "desktop-apps/import-desktop"
        self.guard.update_config({"desktop_apps": [{"id": "old", "name": "Old", "path": "0.lnk"}]})
        self.ops.scan_windows_desktop_shortcuts.return_value = [
            dict(name="MaimaiCabDock", path="self.lnk"),
            dict(name="Maimai-Win-Launcher", path="new.lnk"),
            dict(name="Launcher", path="MY-MAIMAIWINLAUNCHER.exe"),
            dict(name="Dock", path="my-MAIMAICABDOCK.exe"),
            dict(name="0", path="0.lnk"), dict(name="duplicate", path=" 0.LNK "),
        ] + [dict(name=str(i), path=f"{i}.lnk") for i in range(1, 20)]
        for invalid in ("true", 1):
            response = self.client.post("/api/" + route, json={"replace": invalid})
            self.assertEqual(response.status_code, 400)
        self.ops.scan_windows_desktop_shortcuts.assert_not_called()
        for body in ({}, {"replace": False}, {"replace": True}):
            result = self.post(route, body)
            first = "0" if body.get("replace") else "Old"
            self.assertEqual([app["name"] for app in result["apps"]],
                             [first] + [str(i) for i in range(1, 16)])
            self.assertEqual(result, {"apps": self.manager.load()["desktop_apps"]})

    def test_desktop_shortcuts_from_temporary_desktops(self):
        home = self.manager.config_path.parent
        public = home / "Public"
        expected = []
        for root, source, names in (
            (home, "user", ["A.LNK", "B.url", "C.exe"]),
            (public, "public", ["D.bat", "E.cmd"]),
        ):
            folder = root / "Desktop"
            folder.mkdir(parents=True)
            for name in names:
                path = folder / name
                path.touch()
                expected.append(dict(name=path.stem, path=str(path), source=source,
                                     ext=path.suffix.lower()))
        for name in ("a.lnk", "ignored.txt", ".hidden.exe"):
            (public / "Desktop" / name).touch()
        self.ops.scan_windows_desktop_shortcuts.side_effect = win32_ops.scan_windows_desktop_shortcuts
        with (patch.object(win32_ops, "_known_folder", return_value=None),
              patch.object(Path, "home", return_value=home), patch.dict(os.environ, PUBLIC=str(public))):
            self.assertEqual(self.client.get("/api/desktop-shortcuts").json(), {"shortcuts": expected})

    def test_show_desktop_skips_excluded_and_minimized_windows(self):
        self.ops.list_top_level_windows.return_value = [
            window(), window(102, is_minimized=True), window(103, name="Sinmai.exe"), window(104)]
        self.assertEqual(self.post("actions/show-desktop"), {"ok": True, "minimized_count": 2})
        self.assertEqual(self.ops.minimize_window.call_args_list, [call(101), call(104)])
        self.ui.bottom.assert_called_once()

    def test_circle_presets_persist_and_target_topmost_managed_window(self):
        self.ops.list_top_level_windows.return_value = [
            window(is_minimized=True), window(102, name="Sinmai.exe"),
            window(103, rect=dict(x=0, y=0, width=1080, height=1920)), window(104)]
        self.post("actions/work-area", {"locked": True})
        for zone in ("circle_square", "circle_wide", "circle_4_3"):
            with self.subTest(zone=zone):
                self.ops.set_work_area.reset_mock()
                self.ops.move_window_to_rect.reset_mock()
                body = {"zone": zone}
                if zone == "circle_wide":
                    body["apply_to_active"] = False
                status = self.post("actions/circle-preset", body)
                self.assertEqual(status["work_area_zone"], zone)
                saved = self.manager.load()
                self.assertEqual(saved["default_target_zone"], zone)
                self.assertEqual(saved["work_area_zone"], zone)
                rect = status["zones"]["absolute"][zone]
                self.ops.set_work_area.assert_called_once_with(rect)
                if zone == "circle_wide":
                    self.ops.move_window_to_rect.assert_not_called()
                else:
                    self.ops.move_window_to_rect.assert_called_once_with(
                        103, rect, unmaximize=True, activate=True)
        self.post("actions/work-area", {"locked": False})
        self.ops.set_work_area.reset_mock()
        self.post("actions/circle-preset", {"zone": "circle_square", "apply_to_active": True})
        self.ops.set_work_area.assert_not_called()

    def test_hardware_mode_contract_and_fifo(self):
        self.post("panel/open", {"tab": "hwtest"})
        for value in (1, 0, None, "true", []):
            response = self.client.post("/api/hardware-test/mode", json={"enabled": value})
            self.assertEqual(response.status_code, 400)
        status = self.post("hardware-test/mode", {"enabled": True})
        self.assertTrue(status["hardware_test_active"])
        self.assertEqual(status["version"], "2.0.0")
        with self.client.websocket_connect("/ws/events") as ws:
            self.assertEqual(ws.receive_json()["type"], "state_update")
            self.guard.emit_cabinet_button("q", "top_left")
            self.guard.emit_touch_event({"pressed": ["A5"], "active": ["A5", "E8"]})
            self.guard._hid_touch([], [], "pdx_touch")
            for expected in [
                dict(kind="button", key="q", button=8, action="top_left", source="keyboard"),
                dict(kind="touch", pressed=["A5"], active=["A5", "E8"], source="serial"),
                dict(kind="touch", pressed=[], active=[], source="pdx_touch"),
            ]:
                event = ws.receive_json()
                self.assertIsInstance(event.pop("ts"), float)
                self.assertEqual(event, dict(type="hw_test_event", **expected))
        self.assertTrue(self.guard.panel_open)
        self.assertFalse(self.post("hardware-test/mode", {"enabled": False})["hardware_test_active"])
        self.guard.emit_touch_event({"pressed": ["A5"]})
        self.assertFalse(self.guard.panel_open)

    def test_led_api_contract(self):
        cfg = dict(enabled=True, mode="prism_rainbow", brightness=1, serial_port="COM4",
                   serial_baudrate=38400)
        status = self.client.put("/api/config", json={"led_output": cfg}).json()
        self.assertEqual(status["config"]["led_output"], cfg)
        self.assertEqual(set(status["led_output"]), {"enabled", "brightness", "mode", "released",
                                                     "release_reason", "connected_backends", "last_error",
                                                     "blackout_error"})
        self.assertEqual(status["led_output"]["mode"], "prism_rainbow")
        self.assertEqual(self.client.post("/api/led/test", json={"effect": "other"}).status_code, 400)
        self.guard.update_config({"led_output": {"serial_port": ""}})
        self.guard.start()
        for effect in ("guide", "rainbow", "flash", "off"):
            self.assertTrue(self.post("led/test", {"effect": effect})["ok"])
        self.guard.set_mode("play")
        self.assertEqual(self.client.post("/api/led/test", json={"effect": "guide"}).status_code, 400)

    def test_update_api_requires_explicit_confirmation_and_quits_after_success(self):
        updater = Mock()
        updater.check.return_value = {"current_version": "1.3.0", "has_update": True}
        updater.apply.return_value = {"ok": True, "restarting": True}
        with TestClient(create_app(self.service, self.root, updater=updater)) as client:
            self.assertEqual(client.get("/api/update/check").json(), updater.check.return_value)
            for body in ({}, {"confirm": 1}, {"confirm": "true"}, {"confirm": False}, {"confirm": None}):
                self.assertEqual(client.post("/api/update/apply", json=body).status_code, 400)
            updater.apply.assert_not_called()
            updater.apply.side_effect = ValueError("SHA256 mismatch")
            self.assertEqual(client.post("/api/update/apply", json={"confirm": True}).status_code, 400)
            self.ui.quit.assert_not_called()
            updater.apply.side_effect = None
            self.assertTrue(client.post("/api/update/apply", json={"confirm": True}).json()["restarting"])
            self.ui.quit.assert_called_once()

    def test_panel_tab_sync_exits_hardware_test_without_reopening(self):
        self.post("panel/open", {"tab": "hwtest"})
        self.post("hardware-test/mode", {"enabled": True})
        for body in ({}, {"tab": 3}, {"tab": "unknown"}):
            self.assertEqual(self.client.post("/api/panel/tab", json=body).status_code, 400)
        self.assertTrue(self.guard.hardware_test_active)
        with self.client.websocket_connect("/ws/events") as ws:
            status = ws.receive_json()["status"]
            self.assertFalse(status["input_capture_allowed"])
            self.assertEqual(status["input_block_reason"], "panel_open")
            self.assertEqual(self.post("panel/tab", {"tab": "windows"}),
                             dict(ok=True, panel_open=True, panel_tab="windows", hardware_test_active=False))
            status = ws.receive_json()["status"]
            self.assertEqual(status["panel_tab"], "windows")
            self.assertFalse(status["hardware_test_active"])
        self.ui.panel_open.assert_called_once()

    def test_panel_tabs_events_close_and_play(self):
        events = []
        self.guard.subscribe(lambda event: events.append(self.guard.get_status()))
        for tab in ("start", "windows", "appearance", "settings"):
            body = None if tab == "start" else {"tab": tab}
            self.assertEqual(self.post("panel/open", body),
                             {"ok": True, "panel_open": True, "panel_tab": tab})
            self.ui.panel_open.assert_called_with(self.guard.get_zones(), tab)
            self.assertEqual(events[-1]["panel_tab"], tab)
            self.assertTrue(events[-1]["panel_open"])
        self.assertEqual(self.post("panel/close"), {"ok": True, "panel_open": False})
        self.ui.panel_close.assert_called_once()
        self.assertFalse(self.client.get("/api/status").json()["panel_open"])
        self.post("panel/open")
        play = self.post("actions/mode", {"mode": "play"})
        self.assertFalse(play["panel_open"])
        self.assertFalse(play["desktop_visible"])
        self.assertEqual(self.ui.panel_close.call_count, 2)

    def test_wallpaper_requires_existing_image_extension(self):
        def wallpaper(path):
            response = self.client.put("/api/config", json={"appearance": {"wallpaper_path": str(path)}})
            self.assertEqual(response.status_code, 200, response.text)
            return self.client.get("/api/wallpaper")

        self.assertEqual(self.client.get("/api/wallpaper").status_code, 404)
        path = self.manager.config_path.with_name("image.png")
        self.assertEqual(wallpaper(path).status_code, 404)
        path.write_bytes(PNG)
        response = wallpaper(path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.content, PNG)
        self.assertEqual(wallpaper(path.rename(path.with_suffix(".txt"))).status_code, 404)

    def test_bad_requests_and_not_found(self):
        for route, data, expected in (
            ("windows/999/move", {"zone": "top"}, 404),
            ("windows/101/move", {"zone": "dock_bar"}, 400),
            ("actions/mode", {"mode": "unknown"}, 400),
            ("actions/circle-preset", {"zone": "top"}, 400),
            ("actions/circle-preset", {"zone": "circle_square", "apply_to_active": 1}, 400),
            ("panel/open", {"tab": "other"}, 400),
            ("desktop-apps", {"name": "Invalid", "path": ""}, 400),
            ("actions/work-area", {"locked": "false"}, 400),
            ("hud/expand", {}, 400),
            ("system/tool", {"tool": "invalid"}, 400),
            ("system/volume", {"action": "invalid"}, 400),
            ("launch/shortcut", {"id": "missing"}, 404),
            ("launch/sinmai", {}, 400),
        ):
            with self.subTest(route=route):
                response = self.client.post("/api/" + route, json=data)
                self.assertEqual(response.status_code, expected, response.text)
                self.assertIsInstance(response.json()["detail"], str)
        for error in (KeyError("missing"), FileNotFoundError("missing")):
            self.service.launch_shortcut.side_effect = error
            response = self.client.post("/api/launch/shortcut", json={"id": "notepad"})
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {"detail": str(error)})

    def test_bridge_failure_has_json_detail(self):
        self.ui.pick.side_effect = RuntimeError("Dialog unavailable")
        response = self.client.post("/api/dialog/pick-file", json={"title": "Choose"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Dialog unavailable"})

    def test_hud_calibration_and_picker(self):
        self.assertEqual(self.post("hud/expand", {"expanded": True}),
                         {"ok": True, "hud_expanded": True})
        self.ui.expand.assert_called_once_with(True)
        self.assertEqual(self.post("hud/visibility", {"visible": False}),
                         {"ok": True, "hud_visible": False})
        self.ui.visibility.assert_called_once_with(False)
        self.assertEqual(self.post("calibration/open"), {"ok": True, "calibration_open": True})
        self.ui.open.assert_called_once_with(self.guard.get_zones())
        self.assertEqual(self.post("calibration/close"), {"ok": True, "calibration_open": False})
        self.ui.close.assert_called_once()
        dialog = {"title": "Choose", "file_types": ["Executable (*.exe)"]}
        self.assertEqual(self.post("dialog/pick-file", dialog), {"path": "chosen.exe"})
        self.ui.pick.assert_called_once_with("Choose", dialog["file_types"])
        self.ui.pick.return_value = None
        self.assertEqual(self.post("dialog/pick-file", dialog), {"path": None})

    def test_shortcuts_and_game(self):
        items = self.post("shortcuts", {"name": "Example", "path": "app.exe", "args": "-debug"})
        self.assertEqual(items, self.manager.load()["shortcuts"])
        shortcut_id = items[-1]["id"]
        self.assertEqual(self.post("launch/shortcut", {"id": shortcut_id}), {"ok": True})
        self.ops.launch_program.assert_called_once_with("app.exe", "-debug", "")
        self.post("launch/shortcut", {"path": "direct.exe", "working_dir": "box"})
        self.ops.launch_program.assert_called_with("direct.exe", "", "box")
        self.assertEqual(self.client.delete("/api/shortcuts/" + shortcut_id).json(), items[:-1])
        game = self.manager.config_path.with_name("Sinmai.exe")
        game.touch()
        self.guard.update_config({"sinmai": {"exe_path": str(game)}})
        self.assertEqual(self.post("launch/sinmai"), {"ok": True, "pid": 123})
        self.assertEqual(self.guard.mode, "play")

    def test_power_requires_literal_true(self):
        for value in ({}, {"confirm": False}, {"confirm": 1}, {"confirm": "true"},
                      {"confirm": None}, {"confirm": True, "action": "unknown"}):
            response = self.client.post("/api/system/power", json={"action": "shutdown", **value})
            self.assertEqual(response.status_code, 400, response.text)
        self.ops.execute_power_action.assert_not_called()
        self.assertEqual(self.post("system/power", {"action": "lock", "confirm": True}), {"ok": True})
        self.ops.execute_power_action.assert_called_once_with("lock")
        self.assertTrue(self.post("system/tool", {"tool": "taskmgr"})["ok"])
        self.assertTrue(self.post("system/volume", {"action": "mute"})["ok"])
        self.ops.open_system_tool.assert_called_once_with("taskmgr")
        self.ops.send_volume_action.assert_called_once_with("mute")

    def test_autostart_and_quit(self):
        self.assertEqual(self.client.get("/api/autostart").json(), {"enabled": False, "command": ""})
        self.assertEqual(self.post("autostart", {"enabled": True}),
                         {"enabled": True, "command": "fake"})
        self.startup.set_autostart.assert_called_once_with(True)
        self.post("actions/work-area", {"locked": True})
        self.assertEqual(self.post("app/quit"), {"ok": True})
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        self.keys.stop.assert_called_once()
        self.ui.quit.assert_called_once()

    def test_start_practice_tour(self):
        self.guard.open_panel()
        with self.client.websocket_connect("/ws/events") as ws:
            self.assertEqual(ws.receive_json()["type"], "state_update")
            self.assertEqual(self.post("onboarding/practice"), {"ok": True})
            self.assertFalse(self.guard.panel_open)
            self.ui.bottom.assert_called()
            event = ws.receive_json()
            if event["type"] == "state_update":
                event = ws.receive_json()
            self.assertIsInstance(event.pop("ts"), float)
            self.assertEqual(event, {"type": "start_practice_tour"})

    def test_panel_input_fifo_across_queue_capacity(self):
        self.guard.open_panel()
        with self.client.websocket_connect("/ws/events") as ws:
            self.assertEqual(ws.receive_json()["type"], "state_update")
            expected = []
            for i in range(40):
                self.guard.emit_cabinet_button(str(i), "confirm")
                self.guard.emit_touch_event({"type": "touch_event", "pressed": ["A1"], "ts": i})
                expected.extend([dict(type="panel_button", key=str(i), action="confirm", source="keyboard"),
                                 dict(type="panel_touch", pressed=["A1"], zones=[], ts=i, source="serial")])
            for item in expected:
                event = ws.receive_json()
                if event["type"] == "panel_button":
                    self.assertIsInstance(event.pop("ts"), float)
                self.assertEqual(event, item)

    def test_cabinet_button_burst_is_not_coalesced(self):
        with self.client.websocket_connect("/ws/events") as ws:
            self.assertEqual(ws.receive_json()["type"], "state_update")
            presses = [("c", "confirm"), ("x", "back"), ("c", "confirm")] * 24
            # Deliver distinct presses in a burst without sleeping between them.
            with patch("backend.window_guard.time", wraps=time) as clock:
                for i, (key, action) in enumerate(presses):
                    clock.monotonic.return_value = i * 0.1
                    self.guard.emit_cabinet_button(key, action)
            self.guard.set_mode("play", reason="Test")
            received = []
            for _ in range(len(presses) + 1):
                event = ws.receive_json()
                if event["type"] == "state_update":
                    self.assertEqual(event["toast"]["message"], "Test")
                else:
                    self.assertIsInstance(event.pop("ts"), float)
                    self.assertEqual(event.pop("source"), "keyboard")
                    self.assertEqual(set(event), {"type", "key", "action"})
                    self.assertEqual(event["type"], "cabinet_button")
                    received.append((event["key"], event["action"]))
            self.assertEqual(received, presses)

    def test_events_initial_external_change_and_threadsafe_toast(self):
        with self.client.websocket_connect("/ws/events") as ws:
            initial = ws.receive_json()
            self.assertEqual(initial, {"type": "state_update", "status": self.guard.get_status(),
                                       "windows": self.guard.get_windows()})
            self.ops.list_top_level_windows.return_value = []
            refreshed = ws.receive_json()
            self.assertEqual(refreshed["windows"], [])
            self.assertEqual(refreshed["status"]["window_count"], 0)
            self.guard.set_mode("play", reason="Test")
            update = ws.receive_json()
            self.assertEqual(update["status"]["mode"], "play")
            self.assertEqual(update["toast"], {"level": "info", "message": "Test"})
        self.service.unsubscribe.assert_called_once_with(self.service.subscribe.call_args.args[0])

    def test_loopback_request_metadata(self):
        for headers in ({"host": "foreign.invalid"}, {"host": "localhost:80@foreign.invalid"},
                        {"host": "localhost:99999"}, {"origin": "null"},
                        {"sec-fetch-site": "same-site"}, {"sec-fetch-site": "cross-site"},
                        {"referer": "http://testserver.invalid/"},
                        {"content-type": "application/x-www-form-urlencoded"},
                        [("origin", "http://testserver"), ("origin", "null")]):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.post("/api/app/quit", headers=headers).status_code, 403)
        self.service.quit.assert_not_called()
        for headers in ({"host": "foreign.invalid"}, {"sec-fetch-site": "cross-site"}):
            with self.assertRaises(WebSocketDisconnect), self.client.websocket_connect(
                    "/ws/events", headers=headers):
                self.fail("unexpected WebSocket")
        self.service.subscribe.assert_not_called()
        valid = {"host": "127.0.0.1:18920", "origin": "http://127.0.0.1:18920",
                 "sec-fetch-site": "same-origin"}
        self.assertEqual(self.client.post("/api/panel/close", headers=valid).status_code, 200)
        with self.client.websocket_connect("/ws/events", headers=valid) as ws:
            self.assertEqual(ws.receive_json()["type"], "state_update")

    def test_shortcut_ambiguous_or_invalid_target(self):
        for body in ({"id": "x", "path": "test.exe"}, {"path": " "},
                     {"path": "file.exe", "args": "\0"}, {"path": r"\\server\share\a.cmd"},
                     {"path": "test.exe", "working_dir": "a\nb"}, {"path": "file:bad.exe"},
                     {"path": "bad\".exe"}, {"path": "file.exe", "args": 123}):
            self.assertEqual(self.client.post("/api/launch/shortcut", json=body).status_code, 400)
        self.ops.launch_program.assert_not_called()

    def test_mailbox_bounded_and_one_wakeup(self):
        loop = Mock()
        box = server._Mailbox(loop)
        box.push({"type": "state_update", "toast": "keep"})
        box.push({"type": "state_update"})
        for n in range(10000):
            box.push({"type": "panel_button", "key": n})
        self.assertEqual(len(box.edges), server._MAX_EDGES)
        loop.call_soon_threadsafe.assert_called_once()
        edge, event, overflow = box.take()
        self.assertTrue(overflow)
        self.assertEqual(edge["key"], 0)
        self.assertEqual(event["toast"], "keep")

    def test_overloaded_websocket_disconnects_and_unsubscribes(self):
        with patch.object(server, "_MAX_EDGES", 0):
            with self.client.websocket_connect("/ws/events") as ws:
                ws.receive_json()
                self.guard.emit_cabinet_button("q", "top_left")
                with self.assertRaises(WebSocketDisconnect) as caught:
                    ws.receive_json()
                self.assertEqual(caught.exception.code, 1013)
        self.assertFalse(self.guard._listeners)

    def test_foreign_origins_cannot_control_desktop(self):
        headers = {"Origin": "https://foreign.invalid"}
        self.assertEqual(self.client.post("/api/app/quit", headers=headers).status_code, 403)
        self.ui.quit.assert_not_called()
        with self.assertRaises(WebSocketDisconnect), self.client.websocket_connect(
                "/ws/events", headers=headers):
            self.fail("Cross-origin socket was accepted")

    def test_v2_pages_serve_corresponding_files(self):
        root = desktop.BASE_DIR / "frontend"
        with TestClient(create_app(self.service, root)) as client:
            for route in ("/", "/taskbar", "/desktop", "/panel", "/calibration"):
                with self.subTest(route=route):
                    response = client.get(route)
                    self.assertEqual(response.status_code, 200)
                    name = route.strip("/") or "taskbar"
                    self.assertEqual(response.content, (root / f"{name}.html").read_bytes())

    def test_missing_and_existing_frontend_directory(self):
        for path in ("/", "/calibration", "/static/index.html"):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.root.mkdir()
        for name in ("index.html", "calibration.html"):
            (self.root / name).write_text(name, encoding="utf-8")
        with TestClient(create_app(self.service, self.root)) as client:
            self.assertEqual(client.get("/").text, "index.html")
            self.assertEqual(client.get("/calibration").text, "calibration.html")
            self.assertEqual(client.get("/static/index.html").text, "index.html")


class EventDisconnectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = Mock(spec=WindowGuardService)
        self.service.state_update.return_value = {"type": "state_update"}
        app = create_app(self.service)
        self.events = next(r.endpoint for r in app.routes if r.path == "/ws/events")
        self.ws = Mock(spec=server.WebSocket)
        self.ws.headers = Headers({"host": "testserver"})
        self.ws.scope = {"server": ("testserver", 80)}
        self.ws.receive.side_effect = asyncio.Event().wait

    async def run_socket(self):
        before = asyncio.all_tasks()
        self.session = asyncio.create_task(self.events(self.ws))
        done, _ = await asyncio.wait([self.session], timeout=3)
        self.assertIn(self.session, done, "WebSocket did not exit")
        self.service.subscribe.assert_called_once()
        listener = self.service.subscribe.call_args.args[0]
        self.service.unsubscribe.assert_called_once_with(listener)
        self.assertFalse(asyncio.all_tasks() - before, "WebSocket task still running")
        self.session.result()

    async def test_disconnect_during_accept(self):
        self.ws.accept.side_effect = WebSocketDisconnect(code=1006)
        await self.events(self.ws)
        self.service.subscribe.assert_not_called()

    async def test_same_metrics_coalesce_but_toasts_and_refresh_are_sent(self):
        plain = {"type": "state_update"}
        toast = dict(plain, toast={"level": "info", "message": "Ready"})
        first = dict(plain, status={"system_metrics": {"uptime_seconds": 100}})
        changed = dict(plain, status={"system_metrics": {"uptime_seconds": 102}})
        events = iter((plain, toast, plain))

        def snapshot():
            event = next(events, None)
            if event is None:
                return changed
            self.service.subscribe.call_args.args[0](event)
            return first

        async def send(message):
            if message == changed:
                raise WebSocketDisconnect(code=1000)

        self.service.state_update.side_effect = snapshot
        self.ws.send_json.side_effect = send
        await self.run_socket()
        self.assertEqual(self.ws.send_json.await_args_list,
                         [call(first), call({**first, **toast}), call(changed)])

    async def test_session_cancel_during_publisher_cleanup(self):
        sending = asyncio.Event()
        cleaned = asyncio.Event()

        async def send(message):
            sending.set()
            try:
                await asyncio.Event().wait()
            finally:
                # TestClient cancels the session just after sending disconnect.
                self.session.cancel()
                await asyncio.sleep(0)
                cleaned.set()

        async def disconnect():
            await sending.wait()
            return {"type": "websocket.disconnect"}

        self.ws.send_json.side_effect = send
        self.ws.receive.side_effect = disconnect
        await self.run_socket()
        self.assertTrue(cleaned.is_set())

    async def test_session_cancel_during_threadpool_snapshot(self):
        loop = asyncio.get_running_loop()
        release = threading.Event()
        finished = asyncio.Event()

        def snapshot():
            loop.call_soon_threadsafe(self.session.cancel)
            release.wait(5)
            loop.call_soon_threadsafe(finished.set)

        self.service.state_update.side_effect = snapshot
        try:
            await self.run_socket()
        finally:
            release.set()
            await asyncio.wait_for(finished.wait(), 2)
        self.ws.send_json.assert_not_awaited()

    async def test_publisher_cancelled_during_send(self):
        self.ws.send_json.side_effect = asyncio.CancelledError()
        await self.run_socket()

    async def test_send_after_close(self):
        self.ws.send_json.side_effect = RuntimeError('Cannot call "send" once a close message has been sent.')
        await self.run_socket()

    async def test_receive_after_disconnect(self):
        self.ws.receive.side_effect = RuntimeError(
            'Cannot call "receive" once a disconnect message has been received.')
        await self.run_socket()

    async def test_send_timeout_then_cancelled_close(self):
        self.ws.send_json.side_effect = asyncio.TimeoutError()
        self.ws.close.side_effect = asyncio.CancelledError()
        await self.run_socket()
        self.ws.close.assert_awaited_once_with(code=1013)

    async def test_peer_closed_before_overload_close(self):
        def overflow(message):
            self.service.subscribe.call_args.args[0]({"type": "panel_button"})

        self.ws.send_json.side_effect = overflow
        self.ws.close.side_effect = RuntimeError("WebSocket already closed")
        with patch.object(server, "_MAX_EDGES", 0):
            await self.run_socket()
        self.ws.close.assert_awaited_once_with(code=1013)

    async def test_snapshot_runtime_error_is_not_a_disconnect(self):
        self.service.state_update.side_effect = RuntimeError("snapshot failed")
        with self.assertRaisesRegex(RuntimeError, "snapshot failed"):
            await self.run_socket()


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.native = self.enterContext(patch.object(desktop, "win32_ops", autospec=True))

    def test_duplicate_instance_closes_handle_before_any_desktop_setup(self):
        with (patch.object(sys, "platform", "win32"),
              patch.object(desktop.ctypes, "WinDLL", create=True) as dll,
              patch.object(desktop.ctypes, "set_last_error", create=True),
              patch.object(desktop.ctypes, "get_last_error", create=True, return_value=183),
              patch.object(desktop, "WindowGuardService") as service,
              patch.object(desktop, "bind_localhost") as bind,
              self.assertLogs(desktop.log, "WARNING") as logs):
            kernel = dll.return_value
            kernel.CreateMutexW.return_value = 0x100000001
            self.assertEqual(desktop.main([]), 0)
            kernel.CreateMutexW.assert_called_once_with(
                None, False, r"Local\MaimaiWinLauncher_SingleInstance")
            kernel.CloseHandle.assert_called_once_with(0x100000001)
        self.assertIn("already running", logs.output[0])
        self.assertEqual(self.native.mock_calls, [])
        bind.assert_not_called()
        service.assert_not_called()

    def test_legacy_instance_blocks_renamed_launcher_and_releases_both_handles(self):
        with (patch.object(desktop.ctypes, "WinDLL", create=True) as dll,
              patch.object(desktop.ctypes, "set_last_error", create=True),
              patch.object(desktop.ctypes, "get_last_error", create=True, side_effect=[0, 183]),
              patch.object(sys, "platform", "win32")):
            kernel = dll.return_value
            kernel.CreateMutexW.side_effect = [0x100000001, 0x100000002]
            with desktop.SingleInstanceLock() as acquired:
                self.assertFalse(acquired)
            self.assertEqual(kernel.CreateMutexW.call_args_list, [
                call(None, False, desktop.SingleInstanceLock.CURRENT),
                call(None, False, r"Local\MaimaiCabDock_SingleInstance")])
            self.assertEqual(kernel.CloseHandle.call_args_list, [call(0x100000002), call(0x100000001)])

    @unittest.skipUnless(sys.platform == "win32", "Windows named mutex")
    def test_native_single_instance_lock_releases_after_exit(self):
        name = rf"Local\MaimaiWinLauncher_Test_{os.getpid()}"
        with desktop.SingleInstanceLock(name) as first:
            self.assertTrue(first)
            with desktop.SingleInstanceLock(name) as second:
                self.assertFalse(second)
        with desktop.SingleInstanceLock(name) as reopened:
            self.assertTrue(reopened)

    def test_onefile_serves_bundled_pages_but_keeps_config_beside_exe(self):
        install = Path(self.enterContext(TemporaryDirectory()))
        with (patch.object(desktop, "BASE_DIR", install),
              patch.object(desktop, "ConfigManager") as config,
              patch.object(desktop, "WindowGuardService") as service,
              patch.object(desktop, "bind_localhost"),
              patch.object(desktop, "wait_for_api", return_value=False),
              patch.object(desktop.uvicorn, "Server") as server,
              patch.object(desktop.signal, "signal")):
            service.return_value.recovery_pending = False
            desktop.main(["--headless", "--allow-multiple"])
            config.assert_called_once_with((install / "config.json").resolve())
            api = server.call_args.args[0].app
            with TestClient(api) as client:
                for route in ("/taskbar", "/desktop"):
                    with self.subTest(route=route):
                        self.assertEqual(client.get(route).status_code, 200)

    def test_desktop_lower_retries_missing_and_failed_handles_without_refocus(self):
        bridge = desktop.DesktopBridge(Mock(), "http://localhost")
        bridge.desktop = Mock()
        bridge.ready = True
        self.native.get_foreground_hwnd.return_value = 33
        find = self.native.find_hwnds_by_title_and_pid
        find.side_effect = [[], [22, 23], [22, 23], [22, 23]]
        below = self.native.has_visible_app_below
        below.return_value = True
        bottom = self.native.send_window_to_bottom
        bottom.side_effect = [False, True, True, True]
        with patch.object(desktop.time, "monotonic") as clock:
            clock.return_value = 10.0
            bridge.keep_desktop_bottom()
            self.assertTrue(bridge._needs_desktop_lower)
            clock.return_value = 10.25
            bridge.check_desktop_focus()
            self.assertEqual(find.call_count, 1)
            clock.return_value = 10.5
            bridge.check_desktop_focus()
            self.assertEqual(bottom.call_args_list, [call(22), call(23)])
            self.assertTrue(bridge._needs_desktop_lower)
            clock.return_value = 10.75
            bridge.check_desktop_focus()
            self.assertEqual(find.call_count, 2)
            below.side_effect = lambda hwnd: hwnd == 22
            clock.return_value = 11.0
            bridge.check_desktop_focus()
            self.assertEqual(bottom.call_args_list, [call(22), call(23), call(22)])
            self.assertFalse(bridge._needs_desktop_lower)

            # Already at bottom: no repeated lowering or HWND enumeration.
            below.side_effect = None
            below.return_value = False
            clock.return_value = 11.5
            bridge.check_desktop_focus()
            self.assertEqual(find.call_count, 3)
            self.assertEqual(bottom.call_count, 3)
            # A new app moves below the desktop without a focus transition.
            below.side_effect = lambda hwnd: hwnd == 23
            clock.return_value = 12.0
            bridge.check_desktop_focus()
            self.assertEqual(bottom.call_count, 4)
            bottom.assert_called_with(23)

    def test_autostart_preserves_custom_config_in_frozen_and_script_modes(self):
        folder = Path.cwd() / "App Folder"
        config = Path("My Settings") / "cabinet.json"
        for frozen in (True, False):
            exe = folder / ("Cab Dock.exe" if frozen else "python.exe")
            entry = folder / "app.py"
            base = f'"{exe}"' if frozen else f'"{folder / "pythonw.exe"}" "{entry}"'
            with (self.subTest(frozen=frozen), patch.object(sys, "frozen", frozen, create=True),
                  patch.object(sys, "executable", str(exe)), patch.object(Path, "is_file", return_value=True)):
                self.assertEqual(autostart.build_autostart_command(entry), base)
                self.assertEqual(autostart.build_autostart_command(entry, folder / "config.json"), base)
                self.assertEqual(autostart.build_autostart_command(entry, config),
                                 f'{base} --config "{config.resolve()}"')

    def test_frozen_no_stderr_logs_spi_failure_and_retains_exit_retry(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        logger = logging.getLogger("backend")
        previous = list(logger.handlers)
        self.enterContext(patch.object(logger, "handlers", previous.copy()))
        self.enterContext(patch.object(logger, "propagate", False))
        with (patch.object(sys, "frozen", True, create=True),
              patch.object(sys, "stderr", None),
              patch.object(desktop, "bind_localhost"),
              patch.object(desktop, "wait_for_api", return_value=False),
              patch.object(desktop, "WindowGuardService") as service,
              patch.object(desktop.uvicorn, "Server"),
              patch.object(desktop.signal, "signal"),
              patch.object(desktop, "atexit") as exits,
              patch.object(win32_ops, "_u") as user32,
              patch.object(win32_ops.c, "set_last_error", create=True),
              patch.object(win32_ops.c, "get_last_error", return_value=87, create=True)):
            user32.SystemParametersInfoW.return_value = 0
            service.return_value.start.side_effect = lambda: win32_ops.set_work_area(ORIGINAL)
            service.return_value.recovery_pending = True
            try:
                desktop.main(["--headless", "--allow-multiple", "--config", str(folder / "config.json")])
                exits.register.assert_called_once_with(service.return_value.stop)
                exits.unregister.assert_not_called()
                output = (folder / "Maimai-Win-Launcher.log").read_text(encoding="utf-8")
                self.assertIn("GetLastError=87", output)
                self.assertIn(str(ORIGINAL), output)
            finally:
                for handler in logger.handlers:
                    if handler not in previous:
                        handler.close()

    def test_allow_multiple_passes_custom_config_to_autostart(self):
        config = Path("Test Config") / "isolated.json"
        with (patch.object(desktop, "SingleInstanceLock") as lock,
              patch.object(desktop, "bind_localhost"),
              patch.object(desktop, "wait_for_api", return_value=False),
              patch.object(desktop, "WindowGuardService") as service,
              patch.object(desktop.uvicorn, "Server"),
              patch.object(desktop.signal, "signal"),
              patch.object(autostart, "LogonTask") as task,
              patch.object(autostart, "set_autostart") as register):
            service.return_value.native_taskbar_hidden = False
            desktop.main(["--headless", "--allow-multiple", "--config", str(config)])
            lock.assert_not_called()
            service.call_args.kwargs["autostart"].set_autostart(True)
            if sys.platform == "win32":
                task.return_value.remove_legacy.assert_called_once_with()
            register.assert_called_once_with(True, command=autostart.build_autostart_command(
                config_path=config))

    def test_calibration_follows_primary_canvas_on_activation_and_reuse(self):
        monitor = dict(PRIMARY, left=-2160, top=75, width=2160, height=1920)
        left, right = [compute_zones(dict(DEFAULT_CONFIG, display_preset="auto",
                                          dual_primary_side=side), monitor)
                       for side in ("left", "right")]
        view = MagicMock()
        bridge = desktop.DesktopBridge(view, "http://localhost")
        bridge.service = Mock()
        bridge.taskbar = Mock()
        bridge.geometry(right, False)
        bridge.open_calibration(right)
        view.create_window.assert_not_called()
        bridge.activate()
        options = view.create_window.call_args.kwargs
        self.assertEqual([options[k] for k in ("x", "y", "width", "height")],
                         [-1080, 75, 1080, 1920])
        bridge.open_calibration(left)
        view.create_window.assert_called_once()
        bridge.calibration.move.assert_called_once_with(-2160, 75)
        bridge.calibration.resize.assert_called_once_with(1080, 1920)

    def test_starting_while_yielding_keeps_both_shell_windows_hidden(self):
        view, hud, background = MagicMock(), MagicMock(), MagicMock()
        view.create_window.side_effect = [hud, background]
        service = Mock(hud_visible=True, fullscreen_yielding=True, desktop_visible=False,
                       hud_expanded=False)
        service.get_zones.return_value = compute_zones(DEFAULT_CONFIG, PRIMARY)
        bridge = desktop.DesktopBridge(view, "http://localhost")
        bridge.create_hud(service, defer_updates=True)
        bridge.create_desktop()
        bridge.activate()
        for created, window in zip(view.create_window.call_args_list, (hud, background)):
            self.assertTrue(created.kwargs["hidden"])
            window.show.assert_not_called()
            window.resize.assert_not_called()
            window.move.assert_not_called()

    def test_hidden_shell_windows_defer_only_latest_rect_until_shown(self):
        bridge = desktop.DesktopBridge(Mock(), "http://localhost")
        bridge.taskbar, bridge.desktop = Mock(native=None), Mock(native=None)
        bridge.ready = True
        bridge.visibility(False)
        bridge.desktop_visibility(False)
        for left in (0, -1080):
            zones = compute_zones(DEFAULT_CONFIG, dict(PRIMARY, left=left, top=30))
            bridge.geometry(zones, False)
        bridge.expand(True)
        for window in (bridge.taskbar, bridge.desktop):
            self.assertEqual(window.method_calls, [call.hide()])
        bridge.visibility(True)
        self.assertEqual(bridge.taskbar.method_calls, [
            call.hide(), call.show(), call.resize(1080, 450), call.move(-1080, 30)])
        bridge.desktop.show.assert_not_called()
        bridge.desktop_visibility(True)
        self.assertEqual(bridge.desktop.method_calls, [
            call.hide(), call.show(), call.resize(1080, 1920), call.move(-1080, 30)])

    def test_native_physical_placement_and_failed_hwnd_fallback(self):
        bridge = desktop.DesktopBridge(Mock(), "http://localhost")
        bridge.taskbar = Mock(hwnd=0x100000001)
        bridge.desktop = Mock()
        bridge.desktop.native.Handle.ToInt64.return_value = 22
        bridge.ready = True
        zones = compute_zones(DEFAULT_CONFIG, dict(PRIMARY, left=-2160, top=-20,
                                                   width=2160, height=3840))
        user32 = self.native._u = Mock()
        user32.SetWindowPos.return_value = True
        bridge.geometry(zones, False)
        self.assertEqual(user32.SetWindowPos.call_args_list, [
            call(0x100000001, 0, -2160, -20, 2160, 112, 0x214),
            call(22, 0, -2160, -20, 2160, 3840, 0x214)])
        for window in (bridge.taskbar, bridge.desktop):
            window.move.assert_not_called()
            window.resize.assert_not_called()
        user32.SetWindowPos.reset_mock()
        bridge.visibility(False)
        bridge.expand(True)
        user32.SetWindowPos.assert_not_called()
        user32.SetWindowPos.return_value = False
        bridge.visibility(True)
        user32.SetWindowPos.assert_called_once_with(0x100000001, 0, -2160, -20, 2160, 900, 0x214)
        bridge.taskbar.resize.assert_called_once_with(2160, 900)
        bridge.taskbar.move.assert_called_once_with(-2160, -20)

    def test_popup_shown_uses_unique_owned_hwnd_when_native_is_unavailable(self):
        view = MagicMock()
        overlay = view.create_window.return_value
        overlay.title = "Maimai-Win-Launcher Calibration"
        overlay.native = None
        overlay.events.shown.is_set.return_value = True
        bridge = desktop.DesktopBridge(view, "http://localhost")
        bridge.service = Mock()
        bridge.ready = True
        self.native._u = Mock()
        self.native.find_hwnds_by_title_and_pid.return_value = [42]
        zones = compute_zones(DEFAULT_CONFIG, dict(PRIMARY, left=-1080, top=10))
        bridge.open_calibration(zones)
        self.native._u.SetWindowPos.assert_called_once_with(42, 0, -1080, 10, 1080, 1920, 0x214)
        self.native.find_hwnds_by_title_and_pid.return_value = [42, 43]
        bridge.open_calibration(zones)
        self.native._u.SetWindowPos.assert_called_once()
        overlay.move.assert_called_once_with(-1080, 10)

    def test_native_bridge_uses_absolute_coordinates_and_cleans_up(self):
        guard = fake_service(self)
        self.ops.enumerate_monitors.return_value = [dict(PRIMARY, left=-1080, top=10)]
        guard.update_config({"work_area_lock_enabled": False})
        view, hud, background, panel, overlay = [MagicMock() for _ in range(5)]
        view.create_window.side_effect = [hud, background, panel, overlay]
        handles = {desktop.TASKBAR_TITLE: [11], desktop.DESKTOP_TITLE: [22]}
        self.native.find_hwnds_by_title_and_pid.side_effect = handles.__getitem__
        self.native.has_visible_app_below.return_value = True
        bridge = desktop.DesktopBridge(view, "http://127.0.0.1:18920")
        bridge.geometry(guard.get_zones(), False)
        bridge.create_hud(guard, defer_updates=True)
        bridge.create_desktop()
        bridge.activate()
        hud.reset_mock()
        options = view.create_window.call_args_list[0].kwargs
        self.assertEqual(options["url"], bridge.url + "/taskbar")
        self.assertTrue(options["on_top"])
        self.assertEqual(options["min_size"], (160, 20))
        self.assertEqual([options[k] for k in ("x", "y", "width", "height")], [-1080, 10, 1080, 56])
        options = view.create_window.call_args_list[1].kwargs
        self.assertEqual(options["url"], bridge.url + "/desktop")
        self.assertFalse(options["on_top"])
        self.assertEqual([options[k] for k in ("x", "y", "width", "height")], [-1080, 10, 1080, 1920])
        self.native.set_hwnd_toolwindow.assert_any_call(11, True)
        self.native.set_hwnd_toolwindow.assert_any_call(22, True)
        bottom = self.native.send_window_to_bottom
        bottom.assert_called_with(22)
        bottom.reset_mock()
        self.native.get_foreground_hwnd.return_value = 11
        bridge.check_desktop_focus()
        bottom.assert_not_called()
        self.native.get_foreground_hwnd.return_value = 22
        with patch.object(win32_ops, "_u") as user32:
            bottom.side_effect = win32_ops.send_window_to_bottom
            bridge.check_desktop_focus()
            bottom.side_effect = None
            flags = win32_ops.SWP_NOMOVE | win32_ops.SWP_NOSIZE | win32_ops.SWP_NOACTIVATE
            user32.SetWindowPos.assert_called_once_with(22, win32_ops.HWND_BOTTOM, 0, 0, 0, 0, flags)
        bottom.assert_called_once_with(22)
        bridge.desktop_visibility(False)
        background.hide.assert_called_once()
        bridge.check_desktop_focus()
        bottom.assert_called_once_with(22)
        bridge.desktop_visibility(True)
        self.assertEqual(bottom.call_args_list, [call(22), call(22)])
        bridge.expand(True)
        hud.resize.assert_called_once_with(1080, 450)
        hud.move.assert_called_once_with(-1080, 10)
        bridge.visibility(False)
        hud.hide.assert_called_once()
        bridge.open_panel(guard.get_zones(), "settings")
        options = view.create_window.call_args.kwargs
        self.assertEqual(options["url"], bridge.url + "/panel")
        self.assertTrue(options["on_top"])
        self.assertEqual([options[k] for k in ("x", "y", "width", "height")], [-910, 1020, 740, 740])
        bridge.close_panel()
        panel.hide.assert_called_once()
        bridge.open_panel(guard.get_zones(), "windows")
        panel.move.assert_called_once_with(-910, 1020)
        panel.resize.assert_called_once_with(740, 740)
        panel.show.assert_called_once()
        bridge.close_panel()
        bridge.open_calibration(guard.get_zones())
        options = view.create_window.call_args.kwargs
        self.assertEqual(options["url"], bridge.url + "/calibration")
        self.assertTrue(options["on_top"])
        bridge.open_calibration(guard.get_zones())
        overlay.show.assert_called_once()
        self.assertEqual(view.create_window.call_count, 4)
        self.assertEqual([options[k] for k in ("x", "y", "width", "height")], [-1080, 10, 1080, 1920])
        hud.create_file_dialog.return_value = ("test.exe",)
        self.assertEqual(bridge.pick_file("test", None), "test.exe")
        bridge.destroy()
        bridge.destroy()
        self.assertFalse(bridge.ready)
        for name, instance in zip(("taskbar", "desktop", "panel", "calibration"),
                                  (hud, background, panel, overlay)):
            self.assertIsNone(getattr(bridge, name))
            instance.destroy.assert_called_once()

    def test_desktop_start_failure_still_stops_service(self):
        view = MagicMock()
        view.start.side_effect = RuntimeError("webview failed")
        with (patch.dict(sys.modules, webview=view), patch.object(desktop, "bind_localhost"),
              patch.object(desktop, "wait_for_api", return_value=True),
              patch.object(desktop, "WindowGuardService") as service,
              patch.object(desktop.uvicorn, "Server") as server,
              patch.object(desktop.signal, "signal")):
            server.return_value.started = True
            service.return_value.native_taskbar_hidden = False
            service.return_value.hud_expanded = False
            service.return_value.get_zones.return_value = {"absolute": {"dock_bar": {}}}
            with self.assertRaisesRegex(RuntimeError, "webview failed"):
                desktop.main([])
            service.return_value.start.assert_called_once()
            service.return_value.stop.assert_called_once()
            self.assertTrue(server.return_value.should_exit)
