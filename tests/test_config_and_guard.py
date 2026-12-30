"""Isolated guard and configuration tests, plus read-only Windows icon checks."""

import ctypes
import json
import os
import struct
import sys
import unittest
from contextlib import nullcontext
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread, get_native_id
from types import SimpleNamespace
from unittest.mock import ANY, Mock, call, create_autospec, patch
from uuid import UUID

from PIL import Image

# DesktopBridge imports the HTTP launcher, but these tests never start it.
# Process queries are explicitly patched by the tests that exercise them.
# In a minimal test runtime, leave these operations non-callable (fail closed).
_import_stubs = {}
if "psutil" not in sys.modules and find_spec("psutil") is None:
    _import_stubs["psutil"] = SimpleNamespace(Process=None, pid_exists=None, Error=OSError)
if "uvicorn" not in sys.modules and find_spec("uvicorn") is None:
    _import_stubs["uvicorn"] = SimpleNamespace()
if "backend.server" not in sys.modules and find_spec("fastapi") is None:
    _import_stubs["backend.server"] = SimpleNamespace(create_app=None)
try:
    sys.modules.update(_import_stubs)
    from app import DesktopBridge
    from backend import autostart, cabinet_io, cabinet_keys, hotkeys, icon_extract, win32_ops
finally:
    for _name in _import_stubs:
        sys.modules.pop(_name, None)
from backend.cabinet_io import CabinetIOListener
from backend.cabinet_keys import CabinetKeyListener, key_to_vk
from backend.config import ConfigManager, DEFAULT_CONFIG
from backend.geometry import Rect, fit_rect_into_zone, tile_rects_in_zone
from backend.hid_input import CabinetHIDService, HIDDevice
from backend.winusb_input import CabinetWinUsbService, WinUsbDevice
from backend.window_guard import LaunchConflictError, WindowGuardService


class StartupTaskTests(unittest.TestCase):
    def test_launcher_whitelist(self):
        self.assertTrue({"Maimai-Win-Launcher.exe", "MaimaiCabDock.exe"}.issubset(
            DEFAULT_CONFIG["whitelist_processes"]))

    def test_packaged_task_scope_xml_and_cleanup(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        exe, config = root / "Cab & Dock.exe", root / "自定义 & 1.json"
        sid = "S-1-5-21-42"
        saved = {}

        def runner(argv, **kwargs):
            self.assertNotIn("shell", kwargs)
            self.assertGreater(kwargs["timeout"], 0)
            if argv[1] == "/user":
                return SimpleNamespace(returncode=0, stdout=f'"user","{sid}"\r\n'.encode())
            self.assertEqual(argv[0], str(root / "schtasks.exe"))
            if argv[1] == "/Delete" and argv[3] == "MaimaiCabDock-" + sid:
                saved["legacy_deletes"] = saved.get("legacy_deletes", 0) + 1
                return SimpleNamespace(returncode=int(saved["legacy_deletes"] > 1), stdout=b"")
            if "/TN" in argv:
                self.assertEqual(argv[3], "Maimai-Win-Launcher-" + sid)
            if argv[1] == "/Create":
                saved["path"] = Path(argv[argv.index("/XML") + 1])
                saved["xml"] = saved["path"].read_bytes()
            elif argv[1] == "/Delete":
                saved.pop("xml", None)
            elif "/XML" in argv:
                return SimpleNamespace(returncode=int("xml" not in saved), stdout=saved.get("xml", b""))
            return SimpleNamespace(returncode=0, stdout=b"")

        task = autostart.LogonTask(runner=runner, system_dir=root)
        with (patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(exe)),
              patch.object(autostart, "set_autostart") as registry):
            ops = autostart.ConfiguredAutostart(config, task=task)
            self.assertFalse(ops.get_autostart_status()["enabled"])
            state = ops.set_autostart(True)
            self.assertEqual(state, {"enabled": True, "command": f'"{exe}" --config "{config}"'})
            self.assertEqual(ops.snapshot(), state)
            registry.assert_called_once_with(False)
            self.assertEqual(saved["legacy_deletes"], 1)
            self.assertFalse(saved["path"].exists())
            xml = saved["xml"].decode("utf-16")
            self.assertEqual(xml.count(f"<UserId>{sid}</UserId>"), 2)
            for field in ("InteractiveToken", "HighestAvailable", "LogonTrigger", "PT0S", "&amp;"):
                self.assertIn(field, xml)
            self.assertFalse(ops.set_autostart(False)["enabled"])
            self.assertEqual(registry.call_count, 2)
            self.assertEqual(saved["legacy_deletes"], 2)

    def test_task_failure_keeps_run_value(self):
        adapter = Mock()
        adapter.register.side_effect = OSError("denied")
        ops = autostart.ConfiguredAutostart(Path("config.json"), task=adapter)
        with patch.object(autostart, "set_autostart") as registry:
            with self.assertRaises(OSError):
                ops.set_autostart(True)
            registry.assert_not_called()
            adapter.remove_legacy.assert_not_called()


class LaunchProgramTests(unittest.TestCase):
    def test_shortcut_target_read_only_and_invalid_inputs(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        link = folder / "模拟.LNK"
        with (patch.object(win32_ops.subprocess, "Popen") as spawn,
              patch.object(win32_ops, "_launch_target") as launch):
            self.assertEqual(win32_ops.resolve_shortcut_target(str(folder / "app.exe")), "")
            self.assertEqual(win32_ops.resolve_shortcut_target(str(link)), "")
            link.write_bytes(b"not a shortcut")
            self.assertEqual(win32_ops.resolve_shortcut_target(str(link)), "")
            if sys.platform == "win32":
                # Minimal ShellLink with an EnvironmentVariableDataBlock; never execute it.
                target = r"%SystemRoot%\System32\notepad.exe"
                clsid = UUID("00021401-0000-0000-C000-000000000046").bytes_le
                header = struct.pack("<I16sI", 76, clsid, 0x02000280).ljust(76, b"\0")
                block = struct.pack("<II260s520s", 788, 0xA0000001, target.encode("ascii"),
                                    target.encode("utf-16-le"))
                link.write_bytes(header + block + bytes(4))
                self.assertEqual(win32_ops.resolve_shortcut_target(str(link)), os.path.expandvars(target))
            spawn.assert_not_called()
            launch.assert_not_called()

    def test_sanitized_child_env_and_default_system_resolution(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        system, bundle, app = root / "System32", root / "bundle", root / "app"
        system.mkdir()
        target = system / "notepad.exe"
        target.touch()
        paths = os.pathsep.join(map(str, (".", bundle, bundle / "bin", app, system)))
        with (patch.dict(os.environ, PATH=paths, _PYI_ARCHIVE_FILE="x", TCL_LIBRARY="x"),
              patch.object(sys, "executable", str(app / "Cab.exe")),
              patch.object(sys, "frozen", True, create=True),
              patch.object(sys, "_MEIPASS", str(bundle), create=True),
              patch.object(win32_ops, "_system_dir", return_value=system),
              patch.object(win32_ops, "_launch_target") as launch):
            env = win32_ops._child_environment()
            self.assertEqual(env["PATH"], str(system))
            self.assertEqual(env["PYINSTALLER_RESET_ENVIRONMENT"], "1")
            self.assertNotIn("_PYI_ARCHIVE_FILE", env)
            self.assertNotIn("TCL_LIBRARY", env)
            self.assertEqual(os.environ["PATH"], paths)
            win32_ops.launch_program("notepad.exe")
            self.assertEqual(launch.call_args.args[0], str(target))
            win32_ops.launch_program("ms-settings:", run_as_admin=True)
            self.assertFalse(launch.call_args.kwargs["run_as_admin"])
            with self.assertRaises(ValueError):
                win32_ops.launch_program("notepad.exe", run_as_admin="false")

    def test_secondary_taskbar_failure_is_not_success(self):
        with patch.object(win32_ops, "_u") as api:
            api.FindWindowW.return_value = 1
            api.FindWindowExW.side_effect = [2, 3, None]
            api.IsWindowVisible.side_effect = [True, False, True]
            self.assertFalse(win32_ops.set_native_taskbar_visible(True))
            self.assertEqual(api.ShowWindow.call_count, 3)

    def test_shell_targets(self):
        def strict_startfile(path, *, arguments="", cwd=None):
            if not isinstance(arguments, str):
                raise TypeError("arguments must be str")

        with TemporaryDirectory() as tmp, patch.object(win32_ops, "_u", True), \
                patch.object(os, "startfile", create=True, side_effect=strict_startfile) as start:
            root = Path(tmp).resolve()
            folder = root / "game folder"
            folder.mkdir()
            for ext in (".bat", ".cmd", ".lnk", ".url", ""):
                target = root / ("launch" + ext) if ext else folder
                if ext:
                    target.touch()
                for args in ("", "/foo"):
                    for cwd in ("", str(folder)):
                        with self.subTest(ext=ext, args=args, cwd=cwd):
                            start.reset_mock()
                            self.assertEqual(win32_ops.launch_program(str(target), args, cwd), 0)
                            expected = {"cwd": cwd or str(root)}
                            if args:
                                expected["arguments"] = args
                            elif not cwd and ext in (".lnk", ".url"):
                                expected = {}
                            start.assert_called_once_with(str(target), **expected)

    @unittest.skipUnless(os.name == "nt", "Windows process flags")
    def test_exe_returns_process_id(self):
        with TemporaryDirectory() as tmp, patch.object(win32_ops.subprocess, "Popen") as spawn:
            target = Path(tmp).resolve() / "game.exe"
            target.touch()
            spawn.return_value.pid = 123
            self.assertEqual(win32_ops.launch_program(str(target)), 123)
            spawn.assert_called_once_with(f'"{target}"', executable=str(target),
                                          cwd=str(target.parent), creationflags=ANY, env=ANY)

    @unittest.skipUnless(os.name == "nt", "Windows shell")
    def test_run_as_admin_and_shortcut_directory(self):
        with TemporaryDirectory() as tmp, \
                patch.object(win32_ops._shell, "ShellExecuteW", return_value=33) as execute, \
                patch.object(win32_ops.subprocess, "Popen") as spawn, \
                patch.object(os, "startfile") as start:
            root = Path(tmp).resolve()
            cwd = root / "working dir"
            cwd.mkdir()
            for ext in (".exe", ".bat", ".cmd", ".lnk"):
                target = root / ("test app" + ext)
                target.touch()
                for args, directory in (("", ""), ('--file "a b"', str(cwd))):
                    with self.subTest(ext=ext, args=args):
                        execute.reset_mock()
                        result = win32_ops.launch_program(str(target), args, directory,
                                                          run_as_admin=True)
                        self.assertEqual(result, 0)
                        expected = None if ext == ".lnk" and not args else directory or str(root)
                        execute.assert_called_once_with(None, "runas", str(target), args or None,
                                                        expected, 1)
            spawn.assert_not_called()
            start.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows shell")
    def test_elevation_fallback_only_on_access_errors(self):
        with TemporaryDirectory() as tmp, \
                patch.object(win32_ops._shell, "ShellExecuteW", return_value=42) as execute, \
                patch.object(win32_ops.subprocess, "Popen") as spawn, \
                patch.object(os, "startfile") as start:
            root = Path(tmp).resolve()
            for ext, launch in ((".exe", spawn), (".bat", start), (".lnk", start)):
                target = root / ("tool" + ext)
                target.touch()
                for code in (740, 5, 2):
                    with self.subTest(ext=ext, code=code):
                        execute.reset_mock()
                        launch.reset_mock()
                        launch.side_effect = OSError(0, "launch failed", str(target), code)
                        if code == 2:
                            with self.assertRaises(FileNotFoundError):
                                win32_ops.launch_program(str(target))
                            execute.assert_not_called()
                        else:
                            self.assertEqual(win32_ops.launch_program(str(target)), 0)
                            execute.assert_called_once_with(None, "runas", str(target), None,
                                                            None if ext == ".lnk" else str(root), 1)
                        launch.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows shell")
    def test_failed_runas_does_not_retry(self):
        with patch.object(win32_ops._shell, "ShellExecuteW", return_value=5) as execute:
            with self.assertRaises(OSError):
                win32_ops.launch_program("notepad.exe", run_as_admin=True)
            execute.assert_called_once()


class DesktopScanTests(unittest.TestCase):
    def test_redirected_folders_preference_and_filters(self):
        with (TemporaryDirectory() as tmp, patch.object(win32_ops, "_shell") as shell,
              patch.object(win32_ops, "_ole") as ole, patch.dict(os.environ, PUBLIC="")):
            user, public = Path(tmp) / "redirected", Path(tmp) / "shared"
            user.mkdir()
            public.mkdir()
            for name in ("Game.LNK", "MaimaiCabDock.exe", "My MAIMAICABDOCK link.lnk",
                         "Maimai-Win-Launcher.exe", "My MAIMAIWINLAUNCHER link.lnk",
                         "desktop.ini", ".hidden.cmd", "Notes.txt", "Web.url"):
                (user / name).touch()
            (user / "folder.exe").mkdir()
            for name in ("game.lnk", "App.exe", "Tool.bat", "Run.cmd"):
                (public / name).touch()

            folders = {win32_ops.FOLDERID_Desktop.bytes_le: user,
                       win32_ops.FOLDERID_PublicDesktop.bytes_le: public}

            def resolve(guid, flags, token, out):
                out._obj.value = str(folders[bytes(guid)])
                return 0

            shell.SHGetKnownFolderPath.side_effect = resolve
            entries = win32_ops.scan_windows_desktop_shortcuts()
            self.assertEqual([(e["name"], e["ext"], e["source"]) for e in entries], [
                ("App", ".exe", "public"), ("Game", ".lnk", "user"),
                ("Run", ".cmd", "public"), ("Tool", ".bat", "public"), ("Web", ".url", "user")
            ])
            self.assertEqual(entries[1]["path"], str(user / "Game.LNK"))
            self.assertEqual([args[0].value for args, _ in ole.CoTaskMemFree.call_args_list],
                             [str(user), str(public)])

    def test_failed_lookup_frees_buffer_and_falls_back(self):
        with (TemporaryDirectory() as tmp, patch.object(win32_ops, "_shell") as shell,
              patch.object(win32_ops, "_ole") as ole, patch.object(Path, "home", return_value=Path(tmp)),
              patch.dict(os.environ, PUBLIC=str(Path(tmp) / "Public"))):
            for root in (Path(tmp), Path(tmp) / "Public"):
                (root / "Desktop").mkdir(parents=True)
                (root / "Desktop" / (root.name + ".lnk")).touch()

            def fail(guid, flags, token, out):
                out._obj.value = "unused"
                return -1

            shell.SHGetKnownFolderPath.side_effect = fail
            entries = win32_ops.scan_windows_desktop_shortcuts()
            self.assertCountEqual([e["source"] for e in entries], ["user", "public"])
            self.assertEqual(ole.CoTaskMemFree.call_count, 2)


class IconExtractTests(unittest.TestCase):
    def setUp(self):
        # Allow a mock-only run without a real shell icon, screen DC or GDI handles.
        if os.name != "nt" or os.getenv("MAIMAI_MOCK_WIN32_ICONS") != "1":
            return

        def get_icon_info(handle, info):
            info._obj.hbmColor, info._obj.hbmMask = 2, 3
            return True

        def get_bits(dc, bitmap, start, rows, pixels, header, usage):
            if pixels is None:
                header._obj.biWidth = header._obj.biHeight = 1
            else:
                pixels[3] = 255
            return 1

        self.enterContext(patch.object(icon_extract, "_load_icon", return_value=1))
        user = self.enterContext(patch.object(icon_extract, "_user"))
        user.GetIconInfo.side_effect = get_icon_info
        gdi = self.enterContext(patch.object(icon_extract, "_gdi"))
        gdi.GetDIBits.side_effect = get_bits

    @unittest.skipUnless(os.name == "nt", "Windows system icon")
    def test_system_executable_png_and_size_cache(self):
        icon_extract._extract.cache_clear()
        self.addCleanup(icon_extract._extract.cache_clear)
        for size in (64, 48):
            with self.subTest(size=size):
                data = icon_extract.extract_icon_png("explorer.exe", size)
                self.assertIsNotNone(data)
                self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
                with Image.open(BytesIO(data)) as image:
                    self.assertEqual(image.size, (size, size))
                    self.assertEqual(image.mode, "RGBA")
                    self.assertIsNotNone(image.getbbox())
                self.assertIs(icon_extract.extract_icon_png(r"%SystemRoot%\explorer.exe", size),
                              data)

    def test_missing_file(self):
        with TemporaryDirectory() as tmp:
            self.assertIsNone(icon_extract.extract_icon_png(str(Path(tmp) / "missing.exe")))

    @unittest.skipUnless(os.name == "nt", "Windows system icon")
    def test_failed_bitmap_read_releases_resources_and_is_not_cached(self):
        icon_extract._extract.cache_clear()
        self.addCleanup(icon_extract._extract.cache_clear)
        user, gdi = icon_extract._user, icon_extract._gdi
        with patch.object(icon_extract, "_bitmap", side_effect=OSError("read failed")), \
                patch.object(user, "DestroyIcon", wraps=user.DestroyIcon) as destroy, \
                patch.object(user, "ReleaseDC", wraps=user.ReleaseDC) as release, \
                patch.object(gdi, "DeleteObject", wraps=gdi.DeleteObject) as delete:
            self.assertIsNone(icon_extract.extract_icon_png("explorer.exe"))
            destroy.assert_called_once()
            release.assert_called_once()
            self.assertEqual(delete.call_count, 2)
        self.assertIsNotNone(icon_extract.extract_icon_png("explorer.exe"))

    @unittest.skipUnless(os.name == "nt", "Windows shell")
    def test_cache_invalidated_by_file_change(self):
        with TemporaryDirectory() as tmp, \
                patch.object(icon_extract, "_load_icon", wraps=icon_extract._load_icon) as load:
            target = Path(tmp) / "tool.cmd"
            target.touch()
            self.assertIsNotNone(icon_extract.extract_icon_png(str(target)))
            icon_extract.extract_icon_png(str(target))
            load.assert_called_once()
            changed = target.stat().st_mtime_ns + 2_000_000_000
            os.utime(target, ns=(changed, changed))
            self.assertIsNotNone(icon_extract.extract_icon_png(str(target)))
            self.assertEqual(load.call_count, 2)

    def test_alpha_takes_precedence_over_legacy_mask(self):
        color = Image.new("RGBA", (2, 1), (10, 20, 30, 0))
        mask = Image.frombytes("L", (2, 1), b"\xff\x00").convert("RGBA")
        self.assertEqual(icon_extract._rgba(color.copy(), mask).getchannel("A").tobytes(),
                         b"\x00\xff")
        color.putalpha(128)
        self.assertEqual(icon_extract._rgba(color, mask).getchannel("A").tobytes(), b"\x80\x80")
        mono = Image.frombytes("L", (2, 2), b"\xff\x00\x00\xff").convert("RGBA")
        self.assertEqual(icon_extract._rgba(None, mono).tobytes(), b"\x00" * 4 + b"\xff" * 4)


class ConfigTests(unittest.TestCase):
    def test_led_config_migration_and_validation(self):
        self.path.write_text('{"mode":"paused"}', encoding="utf8")
        self.assertEqual(self.manager.load()["led_output"], dict(enabled=True, mode="prism_guide",
                         brightness=0.75, serial_port="", serial_baudrate=115200))
        for value in (1, 0, 0.1, 0.75):
            cfg = self.manager.update({"led_output": dict(serial_port="com4", brightness=value)})
            self.assertEqual(cfg["led_output"]["serial_port"], "COM4")
            self.assertIsInstance(cfg["led_output"]["brightness"], float)
        before = self.path.read_bytes()
        for key, values in {
            "brightness": (-0.1, 1.01, False, "1", float("nan")),
            "enabled": (0, "true"), "mode": ("flash", 1), "extra": ("no",),
            "serial_port": ("COM3", "COM0", "COM1000", "file", 3),
            "serial_baudrate": (0, True, 115200.0, 4000001),
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.manager.update({"led_output": {key: value}})
                self.assertEqual(self.path.read_bytes(), before)

    def test_hid_defaults_merge_validation_and_atomicity(self):
        self.path.write_text('{"hid_input":{"profiles":{"npro_dx":false}}}', encoding="utf8")
        cfg = self.manager.load()["hid_input"]
        self.assertEqual(cfg["player"], 1)
        self.assertEqual(cfg["profiles"], dict(sega_io4=True, maimoller=True, adx_hid=True, npro_dx=False,
                                               npro_winusb=True, pdx_touch=True, fl_touch=True))
        for player, interval, settle in ((0, 200, 0), (2, 10000, 2000)):
            cfg = self.manager.update({"hid_input": dict(player=player, hotplug_interval_ms=interval,
                                                          release_settle_ms=settle)})
        raw = self.path.read_bytes()
        for key, values in {
            "enabled": (1, "true"), "player": (-1, 3, True, 1.0, "1"),
            "release_settle_ms": (-1, 2001, False), "hotplug_interval_ms": (199, 10001, 500.0),
            "profiles": ([], None, {"other": True}, *({p: 1} for p in cfg["hid_input"]["profiles"])),
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(ValueError):
                        self.manager.update({"mode": "play", "hid_input": {key: value}})
                    self.assertEqual(raw, self.path.read_bytes())
                    self.assertEqual(self.manager.load(), cfg)

    def test_slider_endpoints_and_invalid_launch_fields_are_atomic(self):
        for n in (1, 0):
            cfg = self.manager.update({"appearance": {"wallpaper_opacity": n}})
            self.assertIs(type(cfg["appearance"]["wallpaper_opacity"]), float)
        for patch_data in ({"screen": {"width": 2**40}}, {"bottom_circle": {"cx": 2**40}},
                           {"desktop_apps": [dict(id="..", name="x", path="x.exe")]},
                           {"desktop_apps": [dict(id="x", name="x", path="x.exe", args=1)]},
                           {"shortcuts": [dict(id="x", name="x", path="x.exe", working_dir=False)]}):
            with self.assertRaises(ValueError):
                self.manager.update(patch_data)
        self.assertEqual(self.manager.load(), cfg)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.json"
        self.manager = ConfigManager(self.path)

    def test_legacy_launch_entries_and_cabinet_defaults(self):
        legacy = {
            "appearance": {"theme": "mint_light"},
            "cabinet_buttons": {"enabled": False},
            "desktop_apps": [{"id": "app1", "name": "Tool", "path": "tool.exe"}],
            "games": [{"id": "game1", "name": "Game", "path": "game.exe"}],
        }
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        data = self.manager.load()
        self.assertEqual(data["display_preset"], "auto")
        self.assertEqual(data["dual_primary_side"], "left")
        self.assertIs(data["onboarding_completed"], False)
        self.assertIs(data["cabinet_buttons"]["swallow_keys"], True)
        self.assertEqual(data["appearance"]["theme"], "mint_light")
        self.assertEqual(data["appearance"]["center_logo"], "prism_star")
        self.assertIs(data["cabinet_buttons"]["enabled"], False)
        self.assertIs(data["cabinet_buttons"]["global_in_debug"], True)
        self.assertIs(data["cabinet_buttons"]["io_hid_enabled"], True)
        self.assertEqual(data["desktop_apps"], [dict(legacy["desktop_apps"][0],
                                                     icon_path="", run_as_admin=False)])
        self.assertEqual(data["games"], [dict(legacy["games"][0], run_as_admin=False)])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), legacy)
        self.assertFalse(list(self.path.parent.glob("*.bak")))

    def test_onboarding_swallow_and_empty_desktop_persistence(self):
        config = self.manager.save({"onboarding_completed": True, "desktop_apps": [],
                                    "cabinet_buttons": {"swallow_keys": False}})
        self.assertEqual(config["desktop_apps"], [])
        self.assertIs(config["onboarding_completed"], True)
        self.assertIs(config["cabinet_buttons"]["swallow_keys"], False)
        for value in (0, 1, "true", None):
            for invalid in ({"onboarding_completed": value},
                            {"cabinet_buttons": {"swallow_keys": value}}):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    self.manager.update(invalid)
        self.assertEqual(self.manager.load(), config)
        kept = self.manager.reset(keep_paths=True)
        self.assertEqual(kept["desktop_apps"], [])
        self.assertIs(kept["onboarding_completed"], True)
        self.assertIs(kept["cabinet_buttons"]["swallow_keys"], True)
        self.assertEqual(self.manager.reset(False), DEFAULT_CONFIG)

    def test_launch_options_crud_and_strict_types(self):
        app = self.manager.add_desktop_app(dict(name="Tool", path="tool.exe"))[-1]
        game = self.manager.add_game(dict(name="Game", path="game.exe"))[-1]
        self.assertEqual(app["icon_path"], "")
        self.assertIs(app["run_as_admin"], False)
        self.assertIs(game["run_as_admin"], False)
        self.manager.update_desktop_app(app["id"], dict(icon_path="tool.ico", run_as_admin=True))
        self.manager.update_game(game["id"], dict(run_as_admin=True))
        self.manager.update({"appearance": {"center_logo": "local.png"}})
        saved = self.manager.load()
        self.assertEqual(saved["appearance"]["center_logo"], "local.png")
        self.assertEqual(saved["desktop_apps"][-1]["icon_path"], "tool.ico")
        self.assertIs(saved["desktop_apps"][-1]["run_as_admin"], True)
        self.assertIs(saved["games"][-1]["run_as_admin"], True)
        for invalid in ({"run_as_admin": 1}, {"run_as_admin": "false"}, {"icon_path": 3}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.manager.update_desktop_app(app["id"], invalid)
        for invalid in ({"run_as_admin": 0}, {"run_as_admin": "true"}, {"args": True}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.manager.update_game(game["id"], invalid)
        self.assertEqual(self.manager.load(), saved)

    def test_defaults_partial_update_and_rejection(self):
        defaults = self.manager.load()
        self.assertEqual(defaults, DEFAULT_CONFIG)
        self.assertEqual(defaults["default_target_zone"], "circle_4_3")
        self.assertEqual(defaults["work_area_zone"], "circle_4_3")
        self.assertIs(defaults["hide_native_taskbar"], True)
        self.assertEqual(defaults["top_zone"], dict(x=0, y=0, width=1080, height=450))
        self.assertEqual(defaults["bottom_circle"], dict(cx=540, cy=1380, radius=540, margin=16))
        self.manager.update({"dock_bar": {"height": 70}, "auto_guard_enabled": False})
        saved = self.path.read_bytes()
        for invalid in ({"dock_bar": {"height": 400}}, {"top_zone": {"width": 0}},
                        {"bottom_circle": {"margin": 540}}, {"screen": {"height": -1}},
                        {"mode": "typo"}, {"work_area_lock_enabled": 1}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.manager.update(invalid)
            self.assertEqual(self.path.read_bytes(), saved)
        data = self.manager.load()
        self.assertEqual(data["dock_bar"], {"height": 70, "auto_hide_in_play": True})
        self.assertFalse(data["auto_guard_enabled"])

    def test_corrupt_json_backed_up(self):
        self.path.write_bytes(b"[bad")
        self.assertEqual(self.manager.load(), DEFAULT_CONFIG)
        self.assertEqual([p.read_bytes() for p in self.path.parent.glob("*.bak")], [b"[bad"])

    def test_reset_and_shortcut_persistence(self):
        game = {"exe_path": "game.exe", "args": "-test", "working_dir": "cabinet"}
        self.manager.update({"sinmai": game, "mode": "paused"})
        items = self.manager.add_shortcut({"name": "test", "path": "tool.exe"})
        item = items[-1]
        self.assertEqual(item["icon"], "app")
        with self.assertRaises(ValueError):
            self.manager.add_shortcut(item)
        self.assertEqual(self.manager.reset(keep_paths=True),
                         dict(DEFAULT_CONFIG, sinmai=game, shortcuts=items))
        self.assertEqual(self.manager.remove_shortcut(item["id"]), items[:-1])
        self.assertEqual(self.manager.load()["shortcuts"], items[:-1])
        self.assertEqual(self.manager.reset(False), DEFAULT_CONFIG)

    def test_registry_round_trip_with_fake_registry(self):
        registry = Mock()
        key = object()
        registry.OpenKey.return_value = registry.CreateKeyEx.return_value = nullcontext(key)
        registry.QueryValueEx.side_effect = [FileNotFoundError(), ("test command", 1), FileNotFoundError()]
        self.assertFalse(autostart.get_autostart_status(registry=registry)["enabled"])
        self.assertEqual(autostart.set_autostart(True, "test command", registry=registry),
                         {"enabled": True, "command": "test command"})
        registry.SetValueEx.assert_called_once_with(key, "Maimai-Win-Launcher", 0,
                                                   registry.REG_SZ, "test command")
        registry.DeleteValue.assert_called_once_with(key, "MaimaiCabDock")
        registry.DeleteValue.reset_mock()
        registry.DeleteValue.side_effect = FileNotFoundError
        self.assertFalse(autostart.set_autostart(False, registry=registry)["enabled"])
        self.assertEqual(registry.DeleteValue.call_args_list, [
            call(key, "Maimai-Win-Launcher"), call(key, "MaimaiCabDock")])
        with self.assertRaises(ValueError):
            autostart.set_autostart(True, " ", registry=registry)

    def test_unverified_run_value_preserves_legacy_startup(self):
        registry = Mock()
        registry.OpenKey.return_value = registry.CreateKeyEx.return_value = nullcontext(object())
        registry.QueryValueEx.side_effect = FileNotFoundError
        with self.assertRaises(OSError):
            autostart.set_autostart(True, "test command", registry=registry)
        registry.DeleteValue.assert_not_called()

    def test_failed_disable_does_not_delete_other_registrations(self):
        registry = Mock()
        registry.OpenKey.return_value = nullcontext(object())
        registry.QueryValueEx.return_value = ("stale command", 1)
        with self.assertRaises(OSError):
            autostart.set_autostart(False, registry=registry)
        registry.DeleteValue.assert_called_once_with(ANY, autostart.VALUE_NAME)

    def test_display_settings_strict_and_atomic(self):
        saved = self.manager.update(dict(display_preset="4k_2p", dual_primary_side="right"))
        for key, values in {
            "display_preset": ("1080p", "4K_2P", "auto ", "", 0, False, None, []),
            "dual_primary_side": ("Left", "both", "right ", "", 1, True, None, {}),
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                    self.manager.update({key: value})
                self.assertEqual(self.manager.load(), saved)

    def test_screen_path_binding_is_optional_and_unambiguous(self):
        for paths in ({"1": "USB#A", "2": "usb#a "}, {"3": "x"}, {"2": 1}, {"1": "bad\0path"}):
            with self.assertRaises(ValueError):
                self.manager.update({"hid_input": {"touch_paths": paths}})
        cfg = self.manager.update({"hid_input": {"touch_paths": {"2": " USB#B "}}})
        self.assertEqual(cfg["hid_input"]["touch_paths"], {"1": "", "2": "USB#B"})

    def test_cabinet_binding_validation(self):
        for bad in ({"enabled": 1}, {"bindings": []}, {"bindings": {" ": "left"}},
                    {"bindings": {"f2": " "}}, {"bindings": {"f1": 2}},
                    {"bindings": {4: "back"}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.manager.update({"cabinet_buttons": bad})

    def test_hotkey_parser(self):
        self.assertEqual(hotkeys.parse_hotkey("ctrl+alt+d"), (0x4003, ord("D")))
        self.assertEqual(hotkeys.parse_hotkey("f10"), (0x4000, 0x79))
        self.assertEqual(hotkeys.parse_hotkey("win+shift+1"), (0x400C, ord("1")))
        self.assertEqual(hotkeys.parse_hotkey(" CTRL + Alt + d "),
                         (hotkeys.MOD_NOREPEAT | hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, ord("D")))
        self.assertEqual(hotkeys.parse_hotkey("win+shift+F12"),
                         (hotkeys.MOD_NOREPEAT | hotkeys.MOD_WIN | hotkeys.MOD_SHIFT, 0x7B))
        for invalid in ("", "ctrl+alt", "ctrl++a", "ctrl+ctrl+d", "bad+d", "alt+F13", None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                hotkeys.parse_hotkey(invalid)


PRIMARY = dict(index=0, name="fake", left=0, top=0, width=1080, height=1920, is_primary=True)
ORIGINAL = dict(x=0, y=0, width=1080, height=1880)
CIRCLE = Rect(121, 1066, 838, 628)
FULLSCREEN = dict(x=0, y=0, width=1080, height=1920)


def window(hwnd=101, y=550, name="editor.exe", **overrides):
    row = dict(hwnd=hwnd, pid=999999, title="Editor", process_name=name,
               rect=dict(x=80, y=y, width=400, height=260),
               is_minimized=False, is_maximized=False, is_foreground=True)
    return dict(row, **overrides)


def fake_service(test, **kwargs):
    kwargs.setdefault("hid_service", CabinetHIDService(enumerate_devices=lambda: []))
    kwargs.setdefault("winusb_service", CabinetWinUsbService(enumerate_devices=lambda: []))
    tmp = TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    test.manager = ConfigManager(Path(tmp.name) / "config.json")
    ops = test.ops = create_autospec(win32_ops)
    ops.enumerate_monitors.return_value = [PRIMARY.copy()]
    ops.get_primary_work_area.return_value = ORIGINAL.copy()
    ops.set_work_area.return_value = True
    ops.set_native_taskbar_visible.return_value = True
    ops.is_left_mouse_down.return_value = False
    ops.find_running_processes.return_value = []
    ops.list_top_level_windows.return_value = [window()]
    ops.get_foreground_hwnd.return_value = 101
    ops.launch_program.return_value = 123
    ops.resolve_shortcut_target.return_value = ""
    for name in ("move_window_to_rect", "focus_window", "minimize_window", "close_window",
                 "execute_power_action", "open_system_tool", "send_volume_action"):
        getattr(ops, name).return_value = True
    startup = test.startup = create_autospec(autostart)
    startup.get_autostart_status.return_value = {"enabled": False, "command": ""}
    startup.set_autostart.return_value = {"enabled": True, "command": "fake"}
    keys = test.keys = create_autospec(hotkeys.HotkeyManager, instance=True)
    keys.get_status.return_value = {"toggle_mode": True}
    ui = test.ui = Mock()
    ui.pick.return_value = "chosen.exe"
    guard = WindowGuardService(
        test.manager, win32_ops=ops, autostart=startup, hotkey_manager=keys,
        on_hud_expand=ui.expand, on_hud_visibility=ui.visibility,
        on_desktop_visibility=ui.desktop_visibility, on_keep_desktop_bottom=ui.bottom,
        on_panel_open=ui.panel_open, on_panel_close=ui.panel_close,
        on_hud_geometry_change=ui.geometry, on_calibration_open=ui.open,
        on_calibration_close=ui.close, on_pick_file=ui.pick, on_quit=ui.quit, **kwargs)
    test.addCleanup(guard.stop)
    return guard


@patch.object(win32_ops, "_u")
class WorkAreaTests(unittest.TestCase):
    def setUp(self):
        if not hasattr(win32_ops.c, "get_last_error"):
            # The mocked user32 adapter can also run on non-Windows CI.
            self.enterContext(patch.object(win32_ops.c, "get_last_error", create=True,
                                           new=lambda: self.last_error))
            self.enterContext(patch.object(win32_ops.c, "set_last_error", create=True,
                                           new=lambda n: setattr(self, "last_error", n)))

    def test_set_work_area_notifies_without_synchronous_broadcast(self, user32):
        user32.SystemParametersInfoW.return_value = 1
        self.assertTrue(win32_ops.set_work_area(ORIGINAL))
        self.assertEqual(user32.method_calls, [
            call.SystemParametersInfoW(win32_ops.SPI_SETWORKAREA, 0, ANY, 0),
            call.SendNotifyMessageW(0xFFFF, 0x001A, win32_ops.SPI_SETWORKAREA, 0),
        ])

    def test_notification_error_does_not_undo_success(self, user32):
        user32.SystemParametersInfoW.return_value = 1
        user32.SendNotifyMessageW.side_effect = OSError(1460, "Timeout")
        with self.assertLogs("backend.win32_ops", "WARNING"):
            self.assertTrue(win32_ops.set_work_area(ORIGINAL))
        user32.SendNotifyMessageW.assert_called_once()

    def test_failed_update_skips_notification(self, user32):
        def fail(*args):
            self.assertEqual(win32_ops.c.get_last_error(), 0)
            win32_ops.c.set_last_error(5)
            return 0

        user32.SystemParametersInfoW.side_effect = fail
        win32_ops.c.set_last_error(1460)
        with self.assertLogs("backend.win32_ops", "ERROR") as logs:
            self.assertFalse(win32_ops.set_work_area(ORIGINAL))
        self.assertIn("GetLastError=5", logs.output[0])
        self.assertIn(str(ORIGINAL), logs.output[0])
        user32.SendNotifyMessageW.assert_not_called()

    def test_manifest_awareness_does_not_trigger_legacy_downgrade(self, user32):
        def configured(context):
            self.assertEqual(context.value, win32_ops.c.c_void_p(-4).value)
            win32_ops.c.set_last_error(5)
            return 0

        user32.SetProcessDpiAwarenessContext.side_effect = configured
        user32.IsProcessDPIAware.return_value = 1
        self.assertTrue(win32_ops.enable_dpi_awareness())
        user32.SetProcessDPIAware.assert_not_called()

    def test_dpi_fallback_when_modern_context_unavailable(self, user32):
        user32.SetProcessDpiAwarenessContext = None
        user32.SetProcessDPIAware.return_value = 1
        self.assertTrue(win32_ops.enable_dpi_awareness())
        user32.SetProcessDPIAware.assert_called_once_with()


class DesktopFocusTests(unittest.TestCase):
    def test_toolwindow_style_is_idempotent_in_both_directions(self):
        with (patch.object(win32_ops, "_u") as user,
              patch.object(win32_ops.c, "set_last_error", create=True)):
            for enabled, style in ((True, win32_ops.WS_EX_TOOLWINDOW),
                                   (False, win32_ops.WS_EX_APPWINDOW)):
                user.GetWindowLongPtrW.return_value = style | win32_ops.WS_EX_NOACTIVATE
                self.assertTrue(win32_ops.set_hwnd_toolwindow(22, enabled))
            user.SetWindowLongPtrW.assert_not_called()
            user.SetWindowPos.assert_not_called()
            self.assertTrue(win32_ops.set_hwnd_toolwindow(22))
            user.SetWindowLongPtrW.assert_called_once_with(
                22, win32_ops.GWL_EXSTYLE, win32_ops.WS_EX_TOOLWINDOW | win32_ops.WS_EX_NOACTIVATE)

    def test_desktop_focus_lowers_only_on_transition_with_an_app_below(self):
        bridge = DesktopBridge(Mock(), "http://localhost")
        bridge.desktop = Mock()
        bridge.ready = True
        with patch("app.win32_ops", autospec=True) as native:
            native.find_hwnds_by_title_and_pid.return_value = [22]
            native.has_visible_app_below.return_value = False
            bridge.keep_desktop_bottom()
            native.send_window_to_bottom.assert_not_called()
            native.has_visible_app_below.return_value = True
            native.get_foreground_hwnd.return_value = 22
            for _ in range(12):
                bridge.check_desktop_focus()
            native.send_window_to_bottom.assert_called_once_with(22)
            self.assertEqual(native.has_visible_app_below.call_count, 2)
            native.get_foreground_hwnd.return_value = 33
            bridge.check_desktop_focus()
            native.get_foreground_hwnd.return_value = 22
            bridge.check_desktop_focus()
            self.assertEqual(native.send_window_to_bottom.call_count, 2)

    def test_z_order_skips_non_apps_and_breaks_cycles(self):
        def owner(hwnd, pid):
            pid._obj.value = os.getpid() if hwnd == 6 else os.getpid() + 1
            return 1

        with patch.object(win32_ops, "_u") as user, patch.object(win32_ops, "_dwm", None):
            user.IsWindowVisible.side_effect = lambda h: h != 2
            user.IsIconic.side_effect = lambda h: h == 3
            user.GetWindowLongW.side_effect = lambda h, _: (
                win32_ops.WS_EX_TOOLWINDOW if h == 4 else 0)
            user.GetWindowThreadProcessId.side_effect = owner
            user.GetClassNameW.side_effect = lambda h, buf, n: setattr(
                buf, "value", "WorkerW" if h == 5 else "Editor")
            user.GetWindow.side_effect = [2, 3, 4, 5, 6, 2]
            self.assertFalse(win32_ops.has_visible_app_below(1))
            user.GetWindow.assert_called_with(6, win32_ops.GW_HWNDNEXT)
            user.GetWindow.side_effect = [7]
            self.assertTrue(win32_ops.has_visible_app_below(1))

    def test_native_fullscreen_requires_visible_monitor_coverage(self):
        monitor = dict(PRIMARY, left=-1080, top=50)
        rect = dict(x=-1076, y=54, width=1072, height=1912)
        with patch.object(win32_ops, "_u") as user, patch.object(win32_ops, "_dwm", None):
            user.IsIconic.return_value = False
            user.IsWindowVisible.return_value = True
            check = win32_ops.is_window_fullscreen_on_monitor
            self.assertTrue(check(1, rect, monitor))
            self.assertFalse(check(1, dict(rect, width=1071), monitor))
            user.IsWindowVisible.return_value = False
            self.assertFalse(check(1, rect, monitor))

    def test_untitled_fullscreen_is_observed_but_not_managed(self):
        def bounds(hwnd, ptr):
            rect = ptr._obj
            rect.left, rect.top, rect.right, rect.bottom = 0, 0, 1080, 1920
            return True

        guard = fake_service(self)
        self.ops.list_top_level_windows.side_effect = win32_ops.list_top_level_windows
        with (patch.object(win32_ops, "_u") as user,
              patch.object(win32_ops, "_window_cb", lambda fn: fn, create=True),
              patch.object(win32_ops, "_visible_app_pid", return_value=os.getpid() + 1),
              patch.object(win32_ops.psutil, "Process") as process):
            process.return_value.name.return_value = "player.exe"
            user.GetForegroundWindow.return_value = 33
            user.EnumWindows.side_effect = lambda visit, data: visit(33, data)
            user.GetWindowTextLengthW.return_value = 0
            user.GetWindowTextW.return_value = 0
            user.GetWindowRect.side_effect = bounds
            user.IsIconic.return_value = user.IsZoomed.return_value = False
            guard._guard_windows()
            self.assertTrue(guard.fullscreen_yielding)
            self.assertEqual(guard.get_windows(), [])
            self.ops.move_window_to_rect.assert_not_called()


class CabinetKeyTests(unittest.TestCase):
    def test_native_callback_no_predicates_locks_or_key_queries_and_balanced_edges(self):
        listener = CabinetKeyListener(is_vk_down=Mock(return_value=False))
        listener.reload({"q": "go"})
        listener._down.reset_mock()
        predicate = Mock(side_effect=AssertionError("must not call predicates"))
        def send(msg, vk=81, flags=0, now=1):
            with listener._lock:
                return listener._handle_ll_event(msg, vk, flags, predicate, predicate, now, native=True)

        listener._capture = (True, False, 2.0)
        self.assertEqual(send(0x100), (True, ("q", "go")))
        listener.reload({"q": "go"}, swallow_keys=False)
        listener._capture = (False, False, 2.0)
        self.assertEqual(send(0x100), (True, None))
        self.assertEqual(send(0x101, flags=0x10), (False, None))
        self.assertEqual(send(0x101), (True, None))
        listener.reload({"q": "go"})
        self.assertEqual(send(0x100), (False, None))
        listener._capture = (True, False, 2.0)
        self.assertEqual(send(0x100), (False, None))
        self.assertEqual(send(0x101), (False, None))
        self.assertEqual(send(0x100, now=3), (False, None))
        send(0x101)
        for vk in (0x10, 0x11, 0x12, 0x5b, 0x5c, *range(0xa0, 0xa6)):
            send(0x100, vk)
            self.assertEqual(send(0x100), (False, None))
            send(0x101, vk)
            self.assertEqual(send(0x101), (False, None))
        self.assertEqual(send(0x100), (True, ("q", "go")))
        listener.stop()
        self.assertFalse(listener._swallowed or listener._held)
        predicate.assert_not_called()
        listener._down.assert_not_called()

    def test_native_typing_yield_does_not_capture_held_repeat_after_expiry(self):
        listener = CabinetKeyListener(is_vk_down=lambda vk: False)
        listener.reload({"q": "go"})
        listener._capture = (True, False, 20)
        def press(vk, now, msg=0x100):
            return listener._handle_ll_event(msg, vk, 0, None, None, now, native=True)
        press(66, 1)
        self.assertEqual(press(81, 5), (False, None))
        self.assertEqual(press(81, 6), (False, None))
        self.assertEqual(press(81, 6, 0x101), (False, None))
        self.assertEqual(press(81, 6.1), (True, ("q", "go")))

    def test_hook_edges_repeat_and_release(self):
        listener = CabinetKeyListener(is_vk_down=lambda vk: False)
        listener.reload({"q": "top_left"})

        def send(msg, flags=0):
            return listener._handle_ll_event(msg, ord("Q"), flags, lambda: True, None)

        for down, up in ((0x100, 0x101), (0x104, 0x105)):
            self.assertEqual(send(down), (True, ("q", "top_left")))
            self.assertEqual(send(up, 0x10), (False, None))
            self.assertEqual(send(down), (True, None))
            self.assertEqual(send(up), (True, None))
            self.assertEqual(send(up), (False, None))
        listener.reload({"q": "next"}, swallow_keys=False)
        self.assertEqual(send(0x100), (False, ("q", "next")))
        self.assertEqual(send(0x101), (False, None))

    def test_hook_bypass_and_capture_loss(self):
        held = set()
        listener = CabinetKeyListener(is_vk_down=held.__contains__)
        listener.reload({"c": "confirm"})

        def send(msg=0x100, flags=0, capture=True):
            return listener._handle_ll_event(msg, ord("C"), flags, lambda: capture, None)

        for modifier in (0x11, 0x12, 0x5B, 0x5C):
            held.add(modifier)
            self.assertEqual(send(), (False, None))
            held.clear()
            self.assertEqual(send(0x101), (False, None))
        self.assertEqual(send(flags=0x10), (False, None))
        self.assertEqual(send(0x104, flags=0x20), (False, None))
        self.assertEqual(send(capture=False), (False, None))
        self.assertEqual(send(), (True, ("c", "confirm")))
        self.assertEqual(send(0x101, capture=False), (False, None))
        self.assertEqual(send(0x101), (False, None))
        self.assertEqual(send(), (True, ("c", "confirm")))

    def test_hook_typing_yield_and_foreground_override(self):
        listener = CabinetKeyListener(is_vk_down=lambda vk: False)
        listener.reload(DEFAULT_CONFIG["cabinet_buttons"]["bindings"])

        def send(vk, now, own=False, msg=0x100, flags=0):
            return listener._handle_ll_event(msg, vk, flags, lambda: True, lambda: own, now)

        q = ord("Q")
        edge = (True, ("q", "top_left"))
        self.assertEqual(send(ord("B"), 1, own=True), (False, None))
        self.assertEqual(send(ord("B"), 2, flags=0x10), (False, None))
        self.assertEqual(send(0x70, 3), (False, None))  # F1
        self.assertEqual(send(q, 4), edge)
        self.assertEqual(send(q, 4, msg=0x101), (True, None))
        for t, vk in enumerate((ord("B"), ord("3"), 32, 8, 0xBA, 0xDE, 0xE2), 10):
            with self.subTest(vk=vk):
                self.assertEqual(send(vk, t), (False, None))
                self.assertEqual(send(q, t + 0.1), (False, None))
                self.assertEqual(send(q, t + 0.2, msg=0x101), (False, None))
                self.assertEqual(send(q, t + 0.3, own=True), edge)
                self.assertEqual(send(q, t + 0.4, msg=0x101), (True, None))
        self.assertEqual(send(q, 20.999), (False, None))
        self.assertEqual(send(q, 21.0), edge)

    @unittest.skipUnless(os.name == "nt", "Windows callback ABI")
    def test_mock_hook_dispatch_and_shutdown(self):
        ready, quit_loop, pressed, release = Event(), Event(), Event(), Event()
        result, calls = [], []
        with (patch.object(cabinet_keys, "_user") as user,
              patch.object(cabinet_keys, "_kernel") as kernel,
              patch.object(win32_ops, "is_vk_down", return_value=False)):
            listener = CabinetKeyListener()
            user.SetWindowsHookExW.return_value = 123
            user.CallNextHookEx.return_value = 7
            user.PostThreadMessageW.side_effect = lambda *args: quit_loop.set() or True

            def get_message(*args):
                if ready.is_set():
                    quit_loop.wait(3)
                    return 0
                callback = user.SetWindowsHookExW.call_args.args[1]
                key = cabinet_keys._KeyboardEvent(vkCode=ord("Q"))
                for msg in (0x100, 0x101):
                    result.append(callback(0, msg, ctypes.addressof(key)))
                key.flags = 0x10
                result.append(callback(0, 0x100, ctypes.addressof(key)))
                ready.set()
                return 1

            def press(key, action):
                calls.append((get_native_id(), key, action))
                pressed.set()
                release.wait(3)

            user.GetMessageW.side_effect = get_message
            listener.start({"q": "go"}, lambda: True, press)
            try:
                self.assertTrue(pressed.wait(2))
                self.assertTrue(ready.wait(1), "hook blocked on on_press")
                tid = listener._thread.native_id
                self.assertNotEqual(calls[0][0], tid)
                self.assertEqual(calls[0][1:], ("q", "go"))
                self.assertEqual(result, [1, 1, 7])
            finally:
                release.set()
                listener.stop()
            user.SetWindowsHookExW.assert_called_once_with(13, ANY, kernel.GetModuleHandleW.return_value, 0)
            user.TranslateMessage.assert_called_once()
            user.DispatchMessageW.assert_called_once()
            user.PostThreadMessageW.assert_called_once_with(tid, 0x12, 0, 0)
            user.UnhookWindowsHookEx.assert_called_once_with(123)
            self.assertFalse(listener._thread.is_alive())
            self.assertFalse(listener._dispatcher.is_alive())

    @unittest.skipUnless(os.name == "nt", "Windows callback ABI")
    def test_mock_hook_reload_switches_to_polling_and_back(self):
        messages, installed, removed = Queue(), Event(), Event()

        def get_message(msg, *_):
            installed.set()
            msg._obj.message = messages.get(timeout=3)
            return int(msg._obj.message != 0x12)

        with (patch.object(cabinet_keys, "_user") as user,
              patch.object(cabinet_keys, "_kernel"),
              patch.object(win32_ops, "is_vk_down", return_value=False)):
            user.GetMessageW.side_effect = get_message
            user.PostThreadMessageW.side_effect = lambda tid, m, *_: messages.put(m) or True
            user.UnhookWindowsHookEx.side_effect = lambda hook: removed.set() or True
            listener = CabinetKeyListener(0.005)
            listener.start({"q": "go"}, lambda: True, Mock())
            try:
                self.assertTrue(installed.wait(2))
                listener.reload({"q": "go"}, swallow_keys=False)
                self.assertTrue(removed.wait(2))
                installed.clear()
                listener.reload({"q": "go"}, swallow_keys=True)
                self.assertTrue(installed.wait(2))
            finally:
                listener.stop()
            self.assertEqual(user.SetWindowsHookExW.call_count, 2)
            self.assertEqual(user.UnhookWindowsHookEx.call_count, 2)

    @unittest.skipUnless(os.name == "nt", "Windows callback ABI")
    def test_mock_hook_failure_or_disabled_uses_polling(self):
        for enabled in (True, False):
            with (self.subTest(enabled=enabled), patch.object(cabinet_keys, "_user") as user,
                  patch.object(cabinet_keys, "_kernel"),
                  patch.object(win32_ops, "is_vk_down") as down,
                  self.assertLogs(cabinet_keys.log, "WARNING") if enabled else nullcontext()):
                held, pressed = set(), Event()
                down.side_effect = held.__contains__
                user.SetWindowsHookExW.return_value = None
                listener = CabinetKeyListener(0.005)
                listener.start({"q": "go"}, lambda: True, lambda *_: pressed.set(),
                               swallow_keys=enabled)
                try:
                    held.add(ord("Q"))
                    self.assertTrue(pressed.wait(2))
                finally:
                    listener.stop()
                self.assertEqual(user.SetWindowsHookExW.call_count, int(enabled))
                user.UnhookWindowsHookEx.assert_not_called()

    def test_native_owner_and_key_level(self):
        empty = {"hwnd": 0, "pid": 0, "class_name": ""}
        with patch.object(win32_ops, "_u", None):
            self.assertEqual(win32_ops.get_foreground_window_owner(), empty)
            self.assertFalse(win32_ops.is_vk_down(67))
        with patch.object(win32_ops, "_u") as user:
            user.GetForegroundWindow.return_value = None
            self.assertEqual(win32_ops.get_foreground_window_owner(), empty)
            user.GetForegroundWindow.return_value = 99
            user.GetWindowThreadProcessId.side_effect = lambda h, p: setattr(p._obj, "value", 42)
            user.GetClassNameW.side_effect = lambda h, buf, n: setattr(buf, "value", "WorkerW")
            self.assertEqual(win32_ops.get_foreground_window_owner(),
                             {"hwnd": 99, "pid": 42, "class_name": "WorkerW"})
            user.GetAsyncKeyState.side_effect = [1, -32768]
            self.assertFalse(win32_ops.is_vk_down(67))
            self.assertTrue(win32_ops.is_vk_down(67))

    def test_virtual_keys(self):
        for key, vk in (("A", 65), ("0", 48), ("enter", 13), ("escape", 27),
                        ("space", 32), ("left", 37), ("up", 38), ("right", 39),
                        ("down", 40), ("F1", 112), ("f12", 123)):
            self.assertEqual(key_to_vk(key), vk)
        for invalid in ("", "é", "f13", "ctrl+c"):
            with self.assertRaises(ValueError):
                key_to_vk(invalid)

    def test_edges_modifiers_and_silent_sync(self):
        down, events = set(), []
        listener = CabinetKeyListener(is_vk_down=down.__contains__)
        listener.reload(DEFAULT_CONFIG["cabinet_buttons"]["bindings"])

        def sample(*keys, capture=True):
            down.clear()
            down.update(keys)
            listener._poll(lambda: capture, lambda k, a: events.append((k, a)))

        for key in "zdxc":
            sample(key_to_vk(key))
            sample(key_to_vk(key))
            sample()
        for modifier in (0x11, 0x12, 0x5B, 0x5C):
            sample(modifier, ord("C"))
            sample(ord("C"))
            sample()
        sample(ord("Z"), capture=False)
        sample(ord("Z"))
        sample()
        sample(ord("Z"))
        self.assertEqual(events, [("z", "left"), ("d", "right"), ("x", "back"),
                                  ("c", "confirm"), ("z", "left")])

    def test_worker_reload_and_stop(self):
        down, fired = set(), Event()
        listener = CabinetKeyListener(0.005, down.__contains__)
        self.addCleanup(listener.stop)
        events = []

        def press(key, action):
            events.append((key, action))
            fired.set()

        listener.start({"c": "confirm"}, lambda: True, press)
        listener.reload({"d": "next"})
        down.add(ord("D"))
        self.assertTrue(fired.wait(2))
        listener.stop()
        self.assertEqual(events, [("d", "next")])
        self.assertFalse(listener._thread.is_alive())


class CabinetIOTests(unittest.TestCase):
    def test_winmm_button_query(self):
        def query(joy_id, info):
            self.assertEqual(info._obj.dwSize, 52)
            self.assertEqual(info._obj.dwFlags, 0x80)
            info._obj.dwButtons = 0x82
            return 0 if joy_id == 15 else 167  # JOYERR_UNPLUGGED

        with patch.object(cabinet_io.os, "name", "nt"), \
                patch.object(cabinet_io.ctypes, "WinDLL", create=True) as dll:
            dll.return_value.joyGetPosEx.side_effect = query
            read = cabinet_io._winmm_reader()
            self.assertIsNone(read(0))
            self.assertEqual(read(15), 0x82)
        with patch.object(cabinet_io.os, "name", "posix"):
            listener = CabinetIOListener()
            listener.start({}, lambda: True, Mock())
            self.assertIsNone(listener._thread)

    def test_rising_edges_per_device_and_reconnect(self):
        masks = {0: 0, 15: 0}
        listener = CabinetIOListener(joy_reader=masks.get)
        keys = "wedcxzaq"
        bindings = {key: f"button-{i}" for i, key in enumerate(keys)}
        listener.reload(bindings)
        button = Mock()

        def poll():
            self.assertEqual(listener._poll(lambda: True, button), 0.008)

        poll()
        for bit in range(8):
            masks[15] |= 1 << bit
            poll()
            poll()
        self.assertEqual(button.call_args_list, [call(k, bindings[k]) for k in keys])
        button.reset_mock()
        masks[0] = 0x101
        poll()
        del masks[15]
        poll()
        masks[15] = 1
        poll()
        button.assert_called_once_with("w", "button-0")
        listener.reload({"w": "new"})
        poll()
        masks[0] = 0
        poll()
        masks[0] = 3
        poll()
        self.assertEqual(button.call_args_list, [call("w", "button-0"), call("w", "new")])

    def test_gated_poll_skips_devices_and_resumes_silently(self):
        masks = {4: 0}
        reader = Mock(side_effect=masks.get)
        listener = CabinetIOListener(joy_reader=reader)
        bindings = {"c": "confirm"}
        listener.reload(bindings)
        capture, button = Mock(return_value=True), Mock()
        for enabled, allowed in ((False, True), (True, False)):
            with self.subTest(enabled=enabled, allowed=allowed):
                masks[4] = 0
                listener._poll(capture, button)
                reader.reset_mock()
                button.reset_mock()
                listener.reload(bindings, enabled=enabled)
                capture.return_value = allowed
                masks[4] = 8
                self.assertEqual(listener._poll(capture, button), 0.04)
                reader.assert_not_called()
                listener.reload(bindings)
                capture.return_value = True
                listener._poll(capture, button)
                self.assertEqual(reader.call_args_list, [call(i) for i in range(16)])
                button.assert_not_called()
                masks[4] = 0
                listener._poll(capture, button)
                masks[4] = 8
                listener._poll(capture, button)
                button.assert_called_once_with("c", "confirm")

    def test_first_button_can_close_capture_during_a_chord(self):
        masks = {0: 0}
        listener = CabinetIOListener(joy_reader=masks.get)
        listener.reload({"w": "menu", "e": "next"})
        capture = Mock(return_value=True)
        button = Mock(side_effect=lambda *_: setattr(capture, "return_value", False))
        listener._poll(capture, button)
        masks[0] = 3
        self.assertEqual(listener._poll(capture, button), 0.04)
        capture.return_value = True
        listener._poll(capture, button)
        button.assert_called_once_with("w", "menu")

    def test_worker_reload_and_stop(self):
        samples = iter((0, 1))
        fired = Event()
        listener = CabinetIOListener(joy_reader=lambda i: next(samples, 1) if i == 0 else None)
        self.addCleanup(listener.stop)
        listener.start({}, lambda: True, lambda k, a: fired.set(), enabled=False)
        listener.reload({"w": "top_right"})
        self.assertTrue(fired.wait(2))
        listener.stop()
        self.assertFalse(listener._thread.is_alive())


class GuardTests(unittest.TestCase):
    def _finish_previous_launch(self):
        # Drive the process state machine without polling the mocked I/O workers.
        proc = dict(pid=123, name=self.guard._launch_watch)
        with patch.object(self.ops, "find_running_processes", side_effect=[[proc], [proc], [], []]):
            for _ in range(4):
                self.guard._scan_processes()
        self.assertFalse(self.guard.game_running or self.guard._launch_pending())

    def test_input_capture_status_explains_all_ownership_gates(self):
        guard = self.guard

        def check(reason):
            status = guard.get_status()
            self.assertIs(status["input_capture_allowed"], not reason)
            self.assertEqual(status["input_block_reason"], reason)

        check("")
        for attr, value, reason in (
                ("_emergency_yield", True, "emergency_yield"), ("mode", "play", "play_mode"),
                ("mode", "paused", "paused"), ("fullscreen_yielding", True, "fullscreen_yielding"),
                ("sinmai_running", True, "game_running"), ("_launch_deadline", 0, "launch_pending"),
                ("_handing_off", True, "handing_off"), ("calibration_open", True, "calibration_open"),
                ("panel_open", True, "panel_open")):
            with self.subTest(attr=attr), patch.object(guard, attr, value):
                check(reason)
        with patch.dict(guard.config["cabinet_buttons"], enabled=False):
            check("disabled")
        guard._stop.set()
        check("stopped")

    def test_panel_tab_change_is_authoritative_for_test_mode(self):
        guard = self.guard
        guard.open_panel("hwtest")
        guard.set_hardware_test_mode(True)
        self.assertTrue(guard.set_panel_tab("hwtest")["hardware_test_active"])
        for tab in ("start", "windows", "appearance", "settings"):
            guard.set_panel_tab(tab)
            self.assertEqual(guard.panel_tab, tab)
            self.assertFalse(guard.hardware_test_active)
            self.assertFalse(guard.set_hardware_test_mode(True)["hardware_test_active"])
        guard.set_panel_tab("hwtest")
        guard.set_hardware_test_mode(True)
        guard.open_panel("start")
        self.assertFalse(guard.hardware_test_active)
        guard.close_panel()
        self.assertFalse(guard.set_panel_tab("settings")["panel_open"])

    def test_cross_source_button_duplicates(self):
        guard = self.guard
        events = []
        guard.subscribe(events.append)
        for panel, key, kind in ((False, "d", "cabinet_button"), (True, "z", "panel_button")):
            with self.subTest(panel=panel):
                if panel:
                    guard.open_panel()
                events.clear()
                with patch.object(guard.led_service, "flash_button") as flash, \
                        patch("backend.window_guard.time.monotonic", side_effect=[0, .149, .150]):
                    guard.emit_cabinet_button(key, "next")
                    guard.emit_cabinet_button(key, "next", "winmm")
                    self.assertEqual([e["type"] for e in events], [kind])
                    flash.assert_called_once()
                    guard.emit_cabinet_button(key, "next", "winmm")
                    self.assertEqual([e["source"] for e in events], ["keyboard", "winmm"])

    def test_button_bounce_is_per_key_and_action(self):
        events = []
        self.guard.subscribe(events.append)
        with patch("backend.window_guard.time.monotonic", side_effect=[0, .059, .059, .059, .060]):
            for key, action in (("d", "next"), ("d", "next"), ("z", "back"),
                                ("d", "back"), ("d", "next")):
                self.guard.emit_cabinet_button(key, action)
        self.assertEqual([(e["key"], e["action"]) for e in events],
                         [("d", "next"), ("z", "back"), ("d", "back"), ("d", "next")])

    def test_hardware_test_keeps_raw_button_events(self):
        self.guard.open_panel("hwtest")
        self.guard.set_hardware_test_mode(True)
        events = []
        self.guard.subscribe(events.append)
        with patch("backend.window_guard.time.monotonic", return_value=0):
            for source in ("keyboard", "winmm", "winmm"):
                self.guard.emit_cabinet_button("d", "next", source)
        self.assertEqual([e["source"] for e in events], ["keyboard", "winmm", "winmm"])
        self.assertTrue(all(e["type"] == "hw_test_event" for e in events))

    def test_hardware_sources_and_reset(self):
        guard = self.guard
        self.ops.get_foreground_window_owner.return_value = dict(hwnd=10, pid=1, class_name="test")
        events = []
        guard.subscribe(events.append)
        guard.open_panel("hwtest")
        guard.set_hardware_test_mode(True)
        events.clear()
        guard._winmm_button("w", "top_right")
        for profile in ("sega_io4", "maimoller", "adx_hid", "npro_dx", "npro_winusb"):
            guard._hid_button("select", "back", profile)
            self.assertEqual(events[-1]["source"], profile)
            self.assertEqual(events[-1]["button"], 0)
        self.assertEqual((events[0]["source"], events[0]["button"]), ("winmm", 1))
        for profile in ("maimoller", "npro_dx", "npro_winusb", "pdx_touch", "fl_touch"):
            guard._hid_touch(["D2", "E2", "A5", "A8"], ["D2"], profile)
            self.assertEqual(events[-1]["source"], profile)
        self.assertTrue(all(e["type"] == "hw_test_event" for e in events))
        guard.close_panel()
        self.assertFalse(guard.hardware_test_active)
        guard.open_panel("hwtest")
        guard.set_hardware_test_mode(True)
        guard.set_mode("play")
        self.assertFalse(guard.hardware_test_active)

    def test_led_release_first_even_if_failed(self):
        guard = self.guard
        path = self.manager.config_path.with_name("mock.exe")
        path.touch()
        guard.update_config({"sinmai": {"exe_path": str(path)}})
        guard.open_panel("hwtest")
        guard.set_hardware_test_mode(True)
        guard.touch_listener = Mock()
        order = []
        for name, obj in (("LED", guard.led_service), ("COM", guard.touch_listener),
                          ("HID", guard.hid_service), ("WinUSB", guard.winusb_service)):
            obj.release_sync = Mock(side_effect=lambda name=name, **kw: order.append(name) or name != "LED")
        with self.assertRaisesRegex(RuntimeError, "LED"):
            guard.launch_sinmai()
        self.assertEqual(order, ["LED", "COM", "HID", "WinUSB"])
        self.assertFalse(guard.hardware_test_active)
        self.ops.launch_program.assert_not_called()
        guard.led_service.release_sync.side_effect = lambda **kw: order.append("LED") or True
        guard.touch_listener.get_status.return_value = {"released": True}
        for action in (lambda: guard.set_mode("play"), guard.emergency_recover, guard.launch_sinmai):
            order.clear()
            action()
            self.assertEqual(order, ["LED", "COM", "HID", "WinUSB"])

    def test_profile_reload_only_restarts_affected_channel(self):
        guard = fake_service(self, poll_interval=60, process_interval=60)
        guard.start()
        hid, usb = guard.hid_service, guard.winusb_service
        original_hid = hid._thread
        guard.update_config({"hid_input": {"profiles": dict.fromkeys(usb.profiles, False)}})
        self.assertIs(hid._thread, original_hid)
        self.assertTrue(original_hid.is_alive())
        self.assertIsNone(usb._thread)
        self.assertTrue(usb.get_status()["released"])
        status = guard.get_status()["hid_input"]
        self.assertFalse(status["released"])
        self.assertEqual(status["release_reason"], "")
        guard.update_config({"hid_input": {"profiles": {"pdx_touch": True}}})
        self.assertTrue(usb._thread.is_alive())
        self.assertIs(hid._thread, original_hid)
        guard.set_mode("play")
        guard.update_config({"hid_input": {"player": 2, "profiles": {"fl_touch": True}}})
        self.assertIsNone(usb._thread)
        self.assertIsNone(hid._thread)
        guard.set_mode("debug")
        for service in (hid, usb):
            self.assertTrue(service._thread.is_alive())
            self.assertEqual(service._config["player"], 2)

    def test_settings_form_cannot_break_emergency_yield_or_dispatch_late_edges(self):
        guard = self.guard
        guard.start()
        guard.emergency_recover()
        guard.update_config({"touch_sensor": {"enabled": True}, "hid_input": {"player": 2}})
        self.ops.get_foreground_window_owner.return_value = dict(hwnd=1, pid=1, class_name="test")
        self.assertFalse(guard.should_capture_cabinet_keys())
        self.assertFalse(guard.should_emit_touch())
        self.assertIsNone(guard.winusb_service._thread)
        self.assertIsNone(guard.hid_service._thread)
        events = []
        guard.subscribe(events.append)
        guard.emit_touch_event({"pressed": ["A5"]})
        guard.emit_cabinet_button("c", "confirm")
        self.assertFalse(events)
        guard.set_mode("debug")
        self.assertTrue(guard.should_capture_cabinet_keys())

    def test_failed_serial_release_is_visible_and_retry_clears_error(self):
        guard = self.guard
        serial = guard.touch_listener = Mock()
        serial.get_status.return_value = dict(connected=False, released=False, last_error="HALT failed")
        serial.release_sync.return_value = False
        with self.assertLogs("backend.window_guard", "WARNING"):
            status = guard.set_mode("play")["hid_input"]
        self.assertFalse(status["released"])
        self.assertIn("HALT failed", status["last_error"])
        self.assertEqual(status["release_reason"], "play_mode")
        serial.release_sync.return_value = True
        serial.get_status.return_value = dict(connected=False, released=True, last_error="")
        status = guard.set_mode("play")["hid_input"]
        self.assertTrue(status["released"])
        self.assertEqual(status["last_error"], "")

    def test_stop_during_start_cannot_leave_running_supervisor(self):
        guard = self.guard
        entered, proceed = Event(), Event()
        self.addCleanup(proceed.set)
        original = guard._start
        def delayed():
            entered.set()
            proceed.wait(2)
            original()
        with patch.object(guard, "_start", side_effect=delayed):
            start = Thread(target=guard.start, daemon=True)
            stop = Thread(target=guard.stop, daemon=True)
            start.start()
            self.assertTrue(entered.wait(1))
            stop.start()
            proceed.set()
            start.join(2)
            stop.join(2)
        self.assertFalse(start.is_alive() or stop.is_alive())
        self.assertTrue(guard._stop.is_set())
        self.assertFalse(guard._thread.is_alive())
        for _, service in guard._usb_services():
            self.assertIsNone(service._thread)

    def test_game_handoff_drains_real_hid_worker_before_launch(self):
        device = HIDDevice("io4", 0x0CA3, 0x21, "sega_io4", 0)
        npro = WinUsbDevice("npro", 0x2E3C, 0x5751, "npro_winusb", 1, interface=0)
        usb_ready, usb_closed = Event(), Event()
        usb_port = Mock(spec=["open", "read", "interrupt", "close"])
        usb_port.open.return_value = npro
        def usb_read(cancel):
            usb_ready.set()
            cancel.wait(2)
        usb_port.read.side_effect = usb_read
        usb_port.close.side_effect = usb_closed.set
        usb = CabinetWinUsbService(lambda d: usb_port, lambda: [npro])
        ready, closed = Event(), Event()
        port = Mock(spec=["open", "read", "close"])
        port.open.return_value = device

        def wait_for_cancel(cancel):
            ready.set()
            cancel.wait(2)
            return None

        port.read.side_effect = wait_for_cancel
        port.close.side_effect = closed.set
        hid = CabinetHIDService(lambda d: port, lambda: [device])
        guard = fake_service(self, hid_service=hid, winusb_service=usb, poll_interval=60, process_interval=60)
        path = self.manager.config_path.with_name("Sinmai.exe")
        path.touch()
        guard.update_config({"sinmai": {"exe_path": str(path)}})
        guard.start()
        self.assertTrue(ready.wait(1))
        self.assertTrue(usb_ready.wait(1))
        self.assertCountEqual(guard.get_status()["hid_input"]["connected_devices"],
                              [device.describe(), npro.describe()])

        def launch(*args):
            self.assertTrue(closed.is_set())
            self.assertTrue(usb_closed.is_set())
            usb_port.interrupt.assert_called_once()
            self.assertTrue(guard.get_status()["hid_input"]["released"])
            return 123

        self.ops.launch_program.side_effect = launch
        guard.launch_sinmai()
        guard._guard_windows()
        port.open.assert_called_once()
        port.close.assert_called_once()
        usb_port.open.assert_called_once()
        usb_port.close.assert_called_once()
        self.assertEqual(usb.get_status()["release_reason"], "game_launch")
        self.assertEqual(hid.get_status()["release_reason"], "game_launch")

    def test_hid_required_before_all_game_entry_points(self):
        path = self.manager.config_path.with_name("game.exe")
        path.touch()
        data = dict(name="Game", path=str(path))
        game = self.guard.add_game(data)[-1]
        app = self.guard.add_desktop_app(data)[-1]
        self.guard.update_config({"sinmai": {"exe_path": str(path)}})
        hid = self.guard.hid_service = Mock()
        serial = self.guard.touch_listener = Mock()
        usb = self.guard.winusb_service = Mock()
        usb.release_sync.return_value = True
        actions = (self.guard.launch_sinmai, lambda: self.guard.launch_game(game["id"]),
                   lambda: self.guard.launch_desktop_app(app["id"]),
                   lambda: self.guard.launch_shortcut(path=str(path)))
        serial.release_sync.return_value = True
        hid.release_sync.return_value = False
        for action in actions:
            with self.assertRaisesRegex(RuntimeError, "HID"):
                action()
        self.assertEqual(hid.release_sync.call_count, len(actions))
        self.assertEqual(serial.release_sync.call_count, len(actions))
        serial.release_sync.side_effect = OSError("COM failure")
        with self.assertLogs("backend.window_guard", "ERROR"), self.assertRaisesRegex(RuntimeError, "HID"):
            self.guard.launch_sinmai()
        self.assertEqual(hid.release_sync.call_count, 5)
        self.assertEqual(usb.release_sync.call_count, 5)
        serial.release_sync.side_effect = None
        hid.release_sync.return_value = True
        usb.release_sync.return_value = False
        for action in actions:
            with self.assertRaisesRegex(RuntimeError, "WinUSB"):
                action()
        self.assertFalse(self.guard.get_status()["hid_input"]["released"])
        self.ops.launch_program.assert_not_called()
        order = []
        serial.release_sync.side_effect = lambda **kw: order.append("COM") or True
        hid.release_sync.side_effect = lambda **kw: order.append("HID") or True
        usb.release_sync.side_effect = lambda **kw: order.append("WinUSB") or True
        self.ops.launch_program.side_effect = lambda *a, **kw: order.append("launch") or 123
        for i, action in enumerate(actions):
            if i:
                self._finish_previous_launch()
            action()
        self.assertEqual(order, ["COM", "HID", "WinUSB", "launch"] * 4)
        self.guard._check_processes()
        hid.resume.assert_not_called()
        usb.resume.assert_not_called()

    def test_winusb_emergency_latch_and_event_gate(self):
        usb = create_autospec(CabinetWinUsbService, instance=True)
        usb.release_sync.return_value = True
        usb.get_status.return_value = dict(connected=True, connected_devices=[dict(profile="npro_winusb")])
        guard = fake_service(self, winusb_service=usb, poll_interval=60, process_interval=60)
        guard.start()
        self.assertFalse(usb.start.call_args.kwargs["paused"])
        button, touch = usb.start.call_args.args[2:]
        self.ops.get_foreground_window_owner.return_value = dict(hwnd=10, pid=1, class_name="test")
        self.assertFalse(guard.should_capture_cabinet_io())
        usb.get_status.return_value["connected_devices"] = [dict(profile="fl_touch")]
        self.assertTrue(guard.should_capture_cabinet_io())
        events = []
        guard.subscribe(events.append)
        touch(["C2"], ["C2"], "fl_touch")
        self.assertEqual(events[-1], dict(type="touch_event", pressed=["C2"], active=["C2"], source="fl_touch"))
        guard.set_mode("play")
        usb.release_sync.assert_called_with(reason="play_mode")
        guard.set_mode("debug")
        usb.resume.assert_called_once()
        guard.emergency_recover()
        usb.release_sync.assert_called_with(reason="emergency_recover")
        guard._check_processes()
        guard._guard_windows()
        guard.update_config({"cabinet_buttons": {"bindings": {"w": "menu"}}})
        self.assertEqual(usb.reload.call_args.args[1]["w"], "menu")
        usb.resume.assert_called_once()
        events.clear()
        touch(["A1"], ["A1"])
        button("w", "menu")
        self.assertEqual(events, [])
        guard.set_mode("debug")
        self.assertEqual(usb.resume.call_count, 2)
        guard.stop()
        usb.release_sync.assert_called_with(reason="stop")
        usb.stop.assert_called_once()

    def test_hid_ownership_and_emergency_latch(self):
        hid = create_autospec(CabinetHIDService, instance=True)
        hid.release_sync.return_value = True
        guard = fake_service(self, hid_service=hid, poll_interval=60, process_interval=60)
        guard.update_config({"touch_sensor": {"enabled": False}})
        guard.start()
        self.assertFalse(hid.start.call_args.kwargs["paused"])
        guard.set_mode("play")
        hid.release_sync.assert_called_with(reason="play_mode")
        guard.set_mode("debug")
        hid.resume.assert_called_once()
        self.ops.find_running_processes.return_value = [dict(name="Sinmai.exe", pid=3)]
        guard._check_processes()
        hid.release_sync.assert_called_with(reason="game_detected")
        self.ops.find_running_processes.return_value = []
        guard._check_processes()
        self.assertEqual(hid.resume.call_count, 1)
        guard._check_processes()
        self.assertEqual(hid.resume.call_count, 2)
        guard.emergency_recover()
        hid.release_sync.assert_called_with(reason="emergency_recover")
        hid.resume.reset_mock()
        guard._guard_windows()
        guard._check_processes()
        hid.resume.assert_not_called()
        guard.set_mode("debug")
        hid.resume.assert_called_once()
        guard.stop()
        hid.release_sync.assert_called_with(reason="stop")
        hid.stop.assert_called_once()

    def test_hid_callbacks_and_startup_yield_with_serial_disabled(self):
        hid = self.guard.hid_service = Mock()
        hid.release_sync.return_value = True
        self.guard.update_config({"mode": "play", "touch_sensor": {"enabled": False}})
        self.guard.start()
        self.assertTrue(hid.start.call_args.kwargs["paused"])
        button, touch = hid.start.call_args.args[2:]
        events = []
        self.guard.subscribe(events.append)
        touch(["A1"], ["A1"])
        self.assertFalse(events)
        self.guard.set_mode("debug")
        self.ops.get_foreground_window_owner.return_value = dict(hwnd=10, pid=1, class_name="test")
        hid.get_status.return_value = {"connected": True}
        self.assertFalse(self.guard.should_capture_cabinet_io())
        button("select", "back")
        self.assertEqual(events[-1]["action"], "back")
        touch(["A1"], ["A1", "C1"])
        self.assertEqual(events[-1], dict(type="touch_event", pressed=["A1"], active=["A1", "C1"],
                                          source="maimoller"))
        self.guard.update_config({"cabinet_buttons": {"bindings": {"w": "menu"}}})
        self.assertEqual(hid.reload.call_args.args[1]["w"], "menu")

    def test_launch_conflict_during_drain_and_pending(self):
        path = self.manager.config_path.with_name("Sinmai.exe")
        path.touch()
        self.guard.update_config({"sinmai": {"exe_path": str(path)}})
        entered, proceed = Event(), Event()

        def drain(**kwargs):
            entered.set()
            return proceed.wait(3)

        results = Queue()
        with patch.object(self.guard.led_service, "release_sync", side_effect=drain) as release:
            worker = Thread(target=lambda: results.put(self.guard.launch_sinmai()))
            worker.start()
            try:
                self.assertTrue(entered.wait(1))
                self.assertEqual(self.guard.get_status()["input_block_reason"], "handing_off")
                for launch in (self.guard.launch_sinmai, lambda: self.guard.launch_game("sinmai_default"),
                               lambda: self.guard.launch_shortcut(path=str(path))):
                    with self.assertRaises(LaunchConflictError):
                        launch()
            finally:
                proceed.set()
                worker.join(4)
            self.assertEqual(results.get_nowait()["pid"], 123)
            with self.assertRaises(LaunchConflictError):
                self.guard.launch_sinmai()
            release.assert_called_once()
        self.ops.launch_program.assert_called_once()

    def test_resolved_game_shortcuts_release_all_inputs_before_shell_launch(self):
        guard = self.guard
        guard.add_game(dict(name="Loader", path="bin/start.cmd", watch_process="Child.exe"))
        guard.update_config({"sinmai": {"exe_path": "legacy.cmd"}})
        app = guard.add_desktop_app(dict(name="Game", path="desktop.LNK"))[-1]
        order = []
        guard.touch_listener = Mock()
        for label, channel in (("LED", guard.led_service), ("COM", guard.touch_listener),
                               ("HID", guard.hid_service), ("USB", guard.winusb_service)):
            channel.release_sync = Mock(side_effect=lambda label=label, **kw: order.append(label) or True)
        self.ops.launch_program.side_effect = lambda *a, **kw: order.append("launch") or 0
        for target, watch in (("bin/start.cmd", "child.exe"), ("other/CHILD.EXE", "child.exe"),
                              ("legacy.cmd", "sinmai.exe"), ("other/amdaemon.exe", "amdaemon.exe")):
            with self.subTest(target=target):
                order.clear()
                self.ops.resolve_shortcut_target.return_value = target
                guard.launch_desktop_app(app["id"])
                self.assertEqual(order, ["LED", "COM", "HID", "USB", "launch"])
                self.assertEqual(self.ops.launch_program.call_args.args[0], "desktop.LNK")
                self.assertEqual(guard._launch_watch, watch)
                with self.assertRaises(LaunchConflictError):
                    guard.launch_shortcut(path="second.lnk")
                self._finish_previous_launch()
        order.clear()
        self.ops.resolve_shortcut_target.return_value = "other/amdaemon.exe"
        guard.launch_shortcut(path="second.lnk")
        self.assertEqual(order, ["LED", "COM", "HID", "USB", "launch"])
        order.clear()
        self.ops.resolve_shortcut_target.return_value = "editor.exe"
        guard.launch_shortcut(path="other.lnk")
        self.assertEqual(order, ["launch"])

    def test_touch_handoff_before_all_game_entry_points(self):
        path = self.manager.config_path.with_name("same.exe")
        path.touch()
        data = dict(name="Game", path=str(path))
        game = self.guard.add_game(data)[-1]
        app = self.guard.add_desktop_app(data)[-1]
        self.guard.update_config({"sinmai": {"exe_path": str(path)}})
        listener = self.guard.touch_listener = Mock()
        listener.release_sync.return_value = False
        actions = (self.guard.launch_sinmai, lambda: self.guard.launch_game(game["id"]),
                   lambda: self.guard.launch_desktop_app(app["id"]),
                   lambda: self.guard.launch_shortcut(path=str(path)))
        for launch in actions:
            with self.assertRaises(RuntimeError):
                launch()
        self.ops.launch_program.assert_not_called()
        self.assertEqual(listener.release_sync.call_count, 4)
        order = []
        def release(**kw):
            order.append("release")
            self.assertFalse(self.guard.should_emit_touch())
            self.assertFalse(self.guard.should_capture_cabinet_keys())
            events = []
            self.guard.subscribe(events.append)
            try:
                self.guard._hid_touch(["C1"], ["C1"])
                self.assertEqual(events, [])
            finally:
                self.guard.unsubscribe(events.append)
            acquired = Event()
            worker = Thread(target=lambda: (self.guard.should_emit_touch(), acquired.set()), daemon=True)
            worker.start()
            self.assertTrue(acquired.wait(1), "guard lock held while waiting for serial worker")
            return True
        listener.release_sync.side_effect = release
        self.ops.launch_program.side_effect = lambda *a, **kw: order.append("launch") or 123
        for i, launch in enumerate(actions):
            if i:
                self._finish_previous_launch()
            launch()
        self.assertEqual(order, ["release", "launch"] * 4)
        self.guard._guard_windows()
        listener.resume.assert_not_called()
        self.guard.stop()
        listener.stop.assert_called_once()
        with self.assertRaises(RuntimeError):
            self.guard.launch_sinmai()

    def test_touch_game_fullscreen_and_emergency_latch(self):
        touch = self.guard.touch_listener = Mock()
        touch.release_sync.return_value = True
        self.ops.list_top_level_windows.return_value = [window(rect=FULLSCREEN)]
        self.guard._guard_windows()
        touch.release_sync.assert_called_with(reason="fullscreen_yielding")
        self.ops.list_top_level_windows.return_value = []
        self.guard._guard_windows()
        self.guard._guard_windows()
        touch.resume.assert_called_once()
        self.ops.find_running_processes.return_value = [dict(name="Sinmai.exe", pid=1)]
        self.guard._check_processes()
        touch.release_sync.assert_called_with(reason="game_detected")
        self.ops.find_running_processes.return_value = []
        self.guard._check_processes()
        self.assertEqual(touch.resume.call_count, 1)
        self.guard._check_processes()
        self.assertEqual(touch.resume.call_count, 2)
        touch.resume.reset_mock()
        self.guard.emergency_recover()
        touch.release_sync.assert_called_with(reason="emergency_recover")
        self.guard._guard_windows()
        self.guard._check_processes()
        touch.resume.assert_not_called()
        self.guard.set_mode("debug")
        touch.resume.assert_called_once()

    def test_launch_watch_survives_deleted_entry(self):
        path = self.manager.config_path.with_name("test.exe")
        path.touch()
        game = self.guard.add_game(dict(name="Game", path=str(path)))[-1]
        self.guard.launch_game(game["id"])
        self.guard.remove_game(game["id"])
        self.ops.find_running_processes.return_value = [dict(name="test.exe", pid=123)]
        self.guard._check_processes()
        self.guard._check_processes()
        self.assertIn("test.exe", self.ops.find_running_processes.call_args.args[0])
        self.assertFalse(self.guard.should_emit_touch())

    def test_panel_active_zones_and_failed_taskbar_retry(self):
        self.guard.open_panel()
        events = []
        self.guard.subscribe(events.append)
        self.guard.emit_touch_event({"active": ["A1"], "pressed": ["A1"]})
        self.assertEqual(events[-1]["zones"], ["A1"])
        self.guard.native_taskbar_hidden = True
        self.ops.set_native_taskbar_visible.return_value = False
        with self.assertLogs("backend.window_guard", "WARNING"):
            self.guard._set_native_taskbar_visible(True)
        self.assertIsNotNone(self.guard._retry_taskbar_at)
        self.ops.set_native_taskbar_visible.return_value = True
        self.guard._set_native_taskbar_visible(True)
        self.assertIsNone(self.guard._retry_taskbar_at)

    def test_import_never_erases_library_on_empty_or_malformed_scan(self):
        apps = [dict(name=f"app{i}", path=f"{i}.exe", id=str(i)) for i in range(19)]
        self.guard.update_config({"desktop_apps": apps})
        before = self.guard.get_desktop_apps()
        self.ops.scan_windows_desktop_shortcuts.return_value = [None, {}, {"name": "", "path": None}]
        for replace in (False, True):
            self.assertEqual(self.guard.import_desktop_shortcuts(replace), before)
            self.assertEqual(self.manager.load()["desktop_apps"], before)
        self.ops.scan_windows_desktop_shortcuts.return_value = [dict(name="ok", path="new.exe")]
        self.assertEqual(self.guard.import_desktop_shortcuts(False), before)

    def setUp(self):
        self.guard = fake_service(self, poll_interval=60, process_interval=60)

    def test_secondary_targets_and_auto_guard(self):
        zones = ("secondary_top", "secondary_circle_square", "secondary_circle_4_3",
                 "secondary_circle_wide")
        for zone in zones:
            with self.assertRaisesRegex(ValueError, "Secondary screen zone requires dual-screen mode"):
                self.guard.move_window(101, zone)
            with self.assertRaisesRegex(ValueError, "Secondary screen zone requires dual-screen mode"):
                self.guard.gather_windows(zone)
        self.ops.move_window_to_rect.assert_not_called()
        self.ops.enumerate_monitors.return_value = [dict(PRIMARY, width=2160)]
        for side in ("left", "right"):
            status = self.guard.update_config({"dual_primary_side": side})
            self.assertTrue(status["is_dual_screen"])
            self.assertEqual(status["display_preset"], "auto")
            self.assertEqual(status["dual_primary_side"], side)
            absolute = status["zones"]["absolute"]
            self.ops.set_work_area.assert_called_with(absolute["circle_4_3"])
            for zone in zones:
                with self.subTest(side=side, zone=zone):
                    self.ops.list_top_level_windows.return_value = [window()]
                    moved = self.guard.move_window(101, zone)
                    target = Rect.from_dict(absolute[zone])
                    fitted = fit_rect_into_zone(Rect.from_dict(window()["rect"]), target)
                    self.assertEqual(moved, {"ok": True, "rect": fitted.to_dict()})
                    self.assertEqual(self.guard.gather_all_windows(zone, tile=True)["moved_count"], 1)
                    self.ops.move_window_to_rect.assert_called_with(
                        101, absolute[zone], unmaximize=True, activate=False)
                    self.ops.list_top_level_windows.return_value = [window(rect=absolute[zone])]
                    self.assertEqual(self.guard.get_windows()[0]["zone"], zone)
                    self.ops.move_window_to_rect.reset_mock()
                    self.guard._last_move.clear()
                    self.guard._guard_windows()
                    self.guard.focus_window(101)
                    self.assertEqual(self.guard.gather_windows(only_occluded=True)["moved_count"], 0)
                    self.ops.move_window_to_rect.assert_not_called()

    def test_bridge_repositions_existing_windows_on_each_display_change(self):
        self.ops.enumerate_monitors.return_value = [dict(PRIMARY, width=2160)]
        bridge = DesktopBridge(Mock(), "http://localhost")
        bridge.taskbar, bridge.desktop, bridge.panel = Mock(), Mock(), Mock()
        bridge.keep_desktop_bottom = Mock()
        bridge.ready, bridge.panel_tab = True, "start"
        self.guard.on_hud_geometry_change = bridge.geometry
        for change, x in [({"display_preset": "1080p_2p"}, 0),
                          ({"dual_primary_side": "right"}, 1080),
                          ({"display_preset": "1080p_1p"}, 540)]:
            self.guard.update_config(change)
            bridge.desktop.move.assert_called_with(0, 0)
            bridge.desktop.resize.assert_called_with(2160, 1920)
            bridge.taskbar.move.assert_called_with(x, 0)
            bridge.taskbar.resize.assert_called_with(1080, 56)
            bridge.panel.move.assert_called_with(x + 170, 1010)
            bridge.panel.resize.assert_called_with(740, 740)
            self.ops.set_work_area.assert_called_with(CIRCLE.offset(x, 0).to_dict())

    def test_injected_system_metrics_outside_guard_lock(self):
        monitor = Mock()
        guard = fake_service(self, sys_monitor=monitor)
        metrics = dict(cpu_percent=12.5, memory_percent=50.0, memory_total_gb=16.0,
                       memory_used_gb=8.0, network_online=True, network_type="WLAN", uptime_seconds=120)

        def snapshot():
            # A different thread can read geometry while the sampler runs.
            done = Event()
            reader = Thread(target=lambda: (guard.get_zones(), done.set()))
            reader.start()
            self.assertTrue(done.wait(2))
            reader.join()
            return metrics.copy()

        monitor.snapshot.side_effect = snapshot
        self.assertEqual(guard.get_status()["system_metrics"], metrics)
        self.assertEqual(guard.state_update()["status"]["system_metrics"], metrics)
        self.assertEqual(monitor.snapshot.call_count, 2)

    def test_manual_add_stops_at_sixteen_without_mutating_disk_or_memory(self):
        apps = [dict(id=str(i), name=str(i), path="app.exe") for i in range(15)]
        self.guard.update_config({"desktop_apps": apps})
        data = dict(name="Last", path="last.exe")
        full = self.guard.add_desktop_app(data)
        self.assertEqual(len(full), 16)
        for owner in (self.guard, self.manager):
            with self.assertRaisesRegex(ValueError, "主页软件最多支持 16 个，请先移除不需要的项目"):
                owner.add_desktop_app(data)
            self.assertEqual(owner.get_desktop_apps(), full)
        self.guard.remove_desktop_app(full[-1]["id"])
        self.assertEqual(len(self.guard.add_desktop_app(data)), 16)

    def test_import_desktop_shortcuts(self):
        self.guard.update_config({"desktop_apps": [{"id": "old", "name": "Old", "path": "0.lnk"}]})
        self.ops.scan_windows_desktop_shortcuts.return_value = [
            dict(name="My MaimaiCabDock", path="dock.lnk"),
            dict(name="My MaimaiWinLauncher", path="launcher.lnk"),
            dict(name="Launcher", path="MAIMAI-WIN-LAUNCHER.exe"),
            dict(name="Dock", path="MAIMAICABDOCK.exe"),
            dict(name="0", path="0.lnk"), dict(name="duplicate", path=" 0.LNK "),
        ] + [dict(name=str(i), path=f"{i}.lnk") for i in range(1, 20)]
        events = []
        self.guard.subscribe(events.append)
        for replace in (False, True):
            apps = self.guard.import_desktop_shortcuts(replace=replace)
            self.assertEqual([a["name"] for a in apps],
                             ["0" if replace else "Old"] + [str(i) for i in range(1, 16)])
            self.assertEqual(len({a["id"] for a in apps}), 16)
            self.assertRegex(apps[1]["id"], "^[0-9a-f]{32}$")
            self.assertEqual(apps[1], dict(id=apps[1]["id"], name="1", path="1.lnk", args="",
                                           working_dir="", icon="app", icon_path="", color="#1677ff",
                                           run_as_admin=False))
            self.assertEqual(self.manager.load()["desktop_apps"], apps)
            apps[1]["name"] = "changed"
            self.assertEqual(self.guard.get_desktop_apps()[1]["name"], "1")
        self.assertEqual(events, [{"type": "state_update"}] * 2)

    def test_cabinet_capture_gate(self):
        owner = self.ops.get_foreground_window_owner
        check = self.guard.should_capture_cabinet_keys
        check_io = self.guard.should_capture_cabinet_io
        owner.return_value = dict(hwnd=10, pid=os.getpid() + 1, class_name="Notepad")
        self.guard.update_config({"cabinet_buttons": {"global_in_debug": True}})
        self.assertTrue(check())
        self.assertTrue(check_io())
        self.guard.update_config({"cabinet_buttons": {"io_hid_enabled": False}})
        self.assertTrue(check())
        self.assertFalse(check_io())
        self.guard.update_config({"cabinet_buttons": {"io_hid_enabled": True}})
        owner.return_value["class_name"] = "#32770"
        self.assertFalse(check())
        self.assertFalse(check_io())
        owner.return_value["class_name"] = "Notepad"
        for mode in ("play", "paused"):
            self.guard.mode = mode
            self.assertFalse(check())
            self.assertFalse(check_io())
        self.guard.mode = "debug"
        self.assertFalse(self.guard.is_own_foreground())
        self.guard.open_panel()
        self.assertTrue(check())
        self.assertTrue(check_io())
        events = []
        self.guard.subscribe(events.append)
        self.guard.emit_cabinet_button("c", "confirm")
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0].pop("ts"), float)
        self.assertEqual(events[0], dict(type="panel_button", key="c", action="confirm", source="keyboard"))
        self.guard.close_panel()
        for flag in ("calibration_open", "sinmai_running", "fullscreen_yielding"):
            with patch.object(self.guard, flag, True):
                self.assertFalse(check())
                self.assertFalse(check_io())
        with patch.object(self.guard, "_launch_deadline", 123):
            self.assertFalse(check())
            self.assertFalse(check_io())
        self.guard.update_config({"cabinet_buttons": {"global_in_debug": False}})
        self.assertFalse(check())
        self.assertFalse(check_io())
        for cls in ("Progman", "WorkerW", "Shell_TrayWnd"):
            owner.return_value["class_name"] = cls
            self.assertTrue(self.guard.is_own_foreground())
            self.assertTrue(check())
        owner.return_value = dict(hwnd=0, pid=0, class_name="")
        self.assertFalse(self.guard.is_own_foreground())
        self.assertFalse(check())
        owner.return_value = dict(hwnd=10, pid=os.getpid(), class_name="#32770")
        self.assertFalse(check())
        owner.return_value = dict(hwnd=10, pid=os.getpid(), class_name="Dock")
        self.assertTrue(check())
        self.guard.update_config({"cabinet_buttons": {"enabled": False}})
        self.assertFalse(check())
        self.guard.update_config({"cabinet_buttons": {"enabled": True}})
        self.guard.stop()
        self.assertFalse(check())

    def test_cabinet_io_listener_lifecycle(self):
        listener = create_autospec(CabinetIOListener, instance=True)
        guard = fake_service(self, cabinet_io_listener=listener, poll_interval=60)
        guard.update_config({"cabinet_buttons": {"io_hid_enabled": False}})
        listener.reload.assert_not_called()
        guard.start()
        bindings = DEFAULT_CONFIG["cabinet_buttons"]["bindings"]
        listener.start.assert_called_once_with(bindings, guard.should_capture_cabinet_io,
                                               guard._winmm_button, enabled=False)
        guard.update_config({"cabinet_buttons": {"io_hid_enabled": True,
                                                  "bindings": {"x": "menu"}}})
        listener.reload.assert_called_once_with(dict(bindings, x="menu"), enabled=True)
        guard.stop()
        listener.stop.assert_called_once()

    def test_panel_routes_touch_and_consumes_close_zones(self):
        events = []
        self.guard.subscribe(events.append)
        for zone in ("D2", "E2", "A8", "A5"):
            with self.subTest(zone=zone):
                self.guard.open_panel()
                self.assertTrue(self.guard.should_emit_touch())
                self.guard.open_calibration()
                self.assertFalse(self.guard.should_emit_touch())
                self.guard.close_calibration()
                events.clear()
                for pressed in (["D1", "A2"], [], None):
                    self.guard.emit_touch_event({"type": "touch_event", "pressed": pressed,
                                                 "released": [zone], "zones": ("B1",), "ts": 42})
                self.assertTrue(self.guard.panel_open)
                self.assertEqual(events, [dict(type="panel_touch", pressed=p, zones=["B1"], ts=42, source="serial")
                                          for p in (["D1", "A2"], [], [])])
                events.clear()
                self.guard.emit_touch_event({"type": "touch_event", "pressed": ["A1", zone]})
                self.assertFalse(self.guard.panel_open)
                self.assertEqual(events, [{"type": "state_update"}])
                event = {"type": "touch_event", "pressed": [zone]}
                self.guard.emit_touch_event(event)
                self.assertIs(events[-1], event)
        self.assertEqual(self.ui.panel_close.call_count, 4)

    def test_launch_admin_forwarding(self):
        target = self.manager.config_path.with_name("mock.exe")
        target.touch()
        for admin in (False, True):
            with self.subTest(admin=admin):
                entry = dict(name="Mock", path=str(target), working_dir=str(target.parent),
                             args="-test", run_as_admin=admin)
                app = self.guard.add_desktop_app(entry)[-1]
                game = self.guard.add_game(entry)[-1]
                self.ops.launch_program.reset_mock()
                self.guard.launch_desktop_app(app["id"])
                self._finish_previous_launch()
                self.guard.launch_game(game["id"])
                self._finish_previous_launch()
                expected = call(str(target), "-test", str(target.parent), run_as_admin=admin)
                self.assertEqual(self.ops.launch_program.call_args_list, [expected, expected])

    @patch.object(icon_extract, "extract_icon_png", return_value=b"mock png")
    def test_desktop_icon_and_center_logo(self, extract):
        app_id = self.guard.add_desktop_app(dict(name="Tool", path="tool.exe"))[-1]["id"]
        self.assertIsNone(self.guard.get_center_logo_path())
        for suffix in (".ico", ".SVG", ".png"):
            path = self.manager.config_path.with_name("custom" + suffix)
            path.touch()
            self.guard.update_desktop_app(app_id, {"icon_path": f" {path} "})
            self.guard.update_config({"appearance": {"center_logo": str(path)}})
            self.assertEqual(self.guard.get_desktop_app_icon(app_id), (path, None))
            self.assertEqual(self.guard.get_center_logo_path(), path)
        self.guard.update_desktop_app(app_id, {"icon_path": "preset:gear"})
        self.assertEqual(self.guard.get_desktop_app_icon(app_id), (None, None))
        with self.assertRaises(KeyError):
            self.guard.get_desktop_app_icon("missing")
        extract.assert_not_called()
        for raw in ("", str(path.with_name("missing.ico")), str(self.manager.config_path)):
            self.guard.update_desktop_app(app_id, {"icon_path": raw})
            self.assertEqual(self.guard.get_desktop_app_icon(app_id), (None, b"mock png"))
            extract.assert_called_once_with("tool.exe", size=64)
            extract.reset_mock()

    def test_cabinet_listener_lifecycle(self):
        listener = create_autospec(CabinetKeyListener, instance=True)
        self.guard.cabinet_key_listener = listener
        self.guard.start()
        bindings = DEFAULT_CONFIG["cabinet_buttons"]["bindings"]
        listener.start.assert_called_once_with(bindings, self.guard.should_capture_cabinet_keys,
                                                self.guard.emit_cabinet_button,
                                                is_own_foreground=self.guard.is_own_foreground,
                                                swallow_keys=True)
        self.guard.open_panel()
        self.guard.update_config({"cabinet_buttons": {"bindings": {"x": "menu"}}})
        self.guard.close_panel()
        self.guard.update_config({"cabinet_buttons": {"swallow_keys": False}})
        self.guard.reset_config()
        changed = dict(bindings, x="menu")
        self.assertEqual(listener.reload.call_args_list, [
            call(bindings, swallow_keys=False), call(changed, swallow_keys=False),
            call(changed, swallow_keys=True), call(changed, swallow_keys=False),
            call(bindings, swallow_keys=True)])
        self.guard.stop()
        listener.stop.assert_called_once()

    def test_start_failure_releases_guard_lock_before_joining_key_worker(self):
        listener = self.guard.cabinet_key_listener = Mock()
        poll = Event()

        def poll_once():
            poll.wait()
            self.guard.should_capture_cabinet_keys()

        worker = Thread(target=poll_once, daemon=True)

        def start(*args, **kwargs):
            worker.start()
            raise RuntimeError("listener startup failed")

        def stop():
            poll.set()
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive(), "polling callback blocked on guard lock")

        listener.start.side_effect = start
        listener.stop.side_effect = stop
        with self.assertRaisesRegex(RuntimeError, "listener startup failed"):
            self.guard.start()
        listener.stop.assert_called_once()
        self.keys.stop.assert_called_once()
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        self.ops.set_native_taskbar_visible.assert_called_with(True)

    def test_guard_rescues_bottom_left_dead_corner(self):
        self.ops.list_top_level_windows.return_value = [
            window(rect=dict(x=0, y=1650, width=350, height=270))]
        self.guard._guard_windows()
        self.ops.move_window_to_rect.assert_called_once()
        hwnd, bounds = self.ops.move_window_to_rect.call_args.args
        self.assertEqual(hwnd, 101)
        rect = Rect.from_dict(bounds)
        self.assertEqual(rect, fit_rect_into_zone(Rect(0, 1650, 350, 270), CIRCLE))

    def test_guard_never_moves_background_windows_during_fullscreen(self):
        self.ops.list_top_level_windows.return_value = [
            window(rect=FULLSCREEN), window(202, is_foreground=False),
            window(203, is_foreground=False, is_minimized=True)]
        self.guard._guard_windows()
        self.ops.list_top_level_windows.assert_called_once()
        self.ops.move_window_to_rect.assert_not_called()
        self.ops.focus_window.assert_not_called()
        self.ops.is_left_mouse_down.assert_not_called()
        self.assertTrue(self.guard.fullscreen_yielding)

    def test_fullscreen_release_requires_consecutive_foreground_misses(self):
        foreground = window(rect=FULLSCREEN)
        background = window(202, rect=FULLSCREEN, is_foreground=False)
        for active, expected in ((False, False), (True, True), (False, True),
                                 (True, True), (False, True), (False, False)):
            self.ops.list_top_level_windows.return_value = [foreground] if active else [background]
            self.guard._guard_windows()
            self.assertEqual(self.guard.fullscreen_yielding, expected)
        self.assertEqual(self.ui.visibility.call_args_list, [call(False), call(True)])
        self.assertEqual(self.ui.desktop_visibility.call_args_list, [call(False), call(True)])

    def test_fullscreen_custom_release_ignores_hidden_and_other_monitor(self):
        guard = WindowGuardService(self.manager, win32_ops=self.ops, fullscreen_release_polls=1)
        self.ops.list_top_level_windows.return_value = [window(rect=FULLSCREEN)]
        guard._guard_windows()
        self.assertTrue(guard.fullscreen_yielding)
        self.ops.list_top_level_windows.return_value = [window(rect=FULLSCREEN, is_visible=False)]
        guard._guard_windows()
        self.assertFalse(guard.fullscreen_yielding)
        self.ops.list_top_level_windows.return_value = [
            window(rect=dict(FULLSCREEN, x=-1080), is_maximized=True)]
        self.assertFalse(guard._has_fullscreen_window())

    def test_fullscreen_hide_retries_and_rejects_panel(self):
        self.guard.open_panel("windows")
        self.ui.reset_mock()
        self.ui.desktop_visibility.side_effect = [OSError("not ready"), None]
        self.ops.list_top_level_windows.return_value = [window(rect=FULLSCREEN)]
        with self.assertRaisesRegex(OSError, "not ready"):
            self.guard._guard_windows()
        self.assertTrue(self.guard.fullscreen_yielding)
        self.assertFalse(self.guard.panel_open)
        self.assertEqual(self.guard.open_panel("settings"),
                         {"ok": False, "panel_open": False, "panel_tab": "windows"})
        self.ui.panel_open.assert_not_called()
        self.guard._guard_windows()
        self.guard._guard_windows()
        self.assertEqual(self.ui.desktop_visibility.call_args_list, [call(False), call(False)])
        self.ui.panel_close.assert_called_once()
        self.ops.move_window_to_rect.assert_not_called()

    def test_fullscreen_yields_once_and_restores_without_touching_work_area(self):
        self.guard.set_work_area_locked(True)
        self.guard.open_panel()
        self.ui.reset_mock()
        self.ops.set_work_area.reset_mock()
        self.ops.get_foreground_window_owner.return_value = dict(hwnd=99, pid=1, class_name="WorkerW")
        self.ops.list_top_level_windows.return_value = [window(rect=FULLSCREEN, is_maximized=True)]
        for _ in range(3):
            self.guard._guard_windows()
        self.ops.move_window_to_rect.assert_not_called()
        status = self.guard.get_status()
        self.assertTrue(status["fullscreen_yielding"])
        self.assertFalse(status["desktop_visible"] or status["hud_visible"] or status["panel_open"])
        self.assertFalse(self.guard.should_capture_cabinet_keys())
        self.ui.panel_close.assert_called_once_with()
        self.ui.visibility.assert_called_once_with(False)
        self.ui.desktop_visibility.assert_called_once_with(False)
        self.ops.list_top_level_windows.return_value = [window(rect=FULLSCREEN, is_minimized=True)]
        for _ in range(3):
            self.guard._guard_windows()
        self.assertFalse(self.guard.get_status()["fullscreen_yielding"])
        self.assertTrue(self.guard.should_capture_cabinet_keys())
        self.assertEqual(self.ui.desktop_visibility.call_args_list, [call(False), call(True)])
        self.assertEqual(self.ui.visibility.call_args_list, [call(False), call(True)])
        self.assertTrue(self.guard.work_area_locked)
        self.ops.set_work_area.assert_not_called()

    def test_whitelisted_fullscreen_yields_even_without_auto_move(self):
        self.guard.update_config(dict(auto_guard_enabled=False, auto_play_mode_on_sinmai=False))
        self.guard.set_hud_visible(False)
        self.ops.is_left_mouse_down.return_value = True
        self.ops.list_top_level_windows.return_value = [window(name="SINMAI.exe", rect=FULLSCREEN)]
        self.assertEqual(self.guard.get_windows(), [])
        self.guard._guard_windows()
        self.assertTrue(self.guard.fullscreen_yielding)
        self.ops.list_top_level_windows.return_value = []
        self.guard._guard_windows()
        self.assertTrue(self.guard.fullscreen_yielding)
        self.guard._guard_windows()
        self.assertFalse(self.guard.fullscreen_yielding)
        self.ui.visibility.assert_called_with(False)
        self.ui.desktop_visibility.assert_called_with(True)

    def test_fullscreen_excludes_own_windows_and_accepts_full_height_maximized(self):
        self.guard.set_work_area_locked(False)
        self.guard.register_app_hwnd(999)
        self.ops.list_top_level_windows.return_value = [
            window(999, rect=FULLSCREEN), window(102, rect=FULLSCREEN, pid=os.getpid()),
            window(103, rect=FULLSCREEN, is_maximized=True, is_foreground=False)]
        self.assertFalse(self.guard._has_fullscreen_window())
        self.assertEqual(self.guard.gather_all_windows()["moved_count"], 1)
        self.ops.list_top_level_windows.return_value = [
            window(rect=dict(FULLSCREEN, y=3, height=1913), is_maximized=True)]
        self.assertFalse(self.guard._has_fullscreen_window())
        self.ops.list_top_level_windows.return_value[0]["rect"]["height"] = 1914
        self.assertTrue(self.guard._has_fullscreen_window())
        self.guard.set_work_area_locked(True)
        self.assertTrue(self.guard._has_fullscreen_window())
        maximized = window(rect=CIRCLE.to_dict(), is_maximized=True)
        self.assertFalse(self.guard._is_fullscreen_window(maximized))
        self.assertTrue(self.guard._is_fullscreen_window(window(rect=dict(FULLSCREEN, y=6))))
        self.assertFalse(self.guard._is_fullscreen_window(window(rect=dict(FULLSCREEN, y=7))))

    def test_mode_change_clears_yield_and_rechecks_before_showing_shell(self):
        self.ops.list_top_level_windows.return_value = [window(rect=FULLSCREEN)]
        self.guard._guard_windows()
        self.guard.set_mode("play")
        self.assertFalse(self.guard.fullscreen_yielding)
        self.guard.set_mode("debug")
        self.assertTrue(self.guard.fullscreen_yielding)
        self.assertNotIn(call(True), self.ui.visibility.call_args_list)
        self.assertNotIn(call(True), self.ui.desktop_visibility.call_args_list)
        self.guard.set_mode("paused")
        self.assertFalse(self.guard.fullscreen_yielding)
        self.ui.desktop_visibility.assert_called_with(True)

    def test_guard_exclusions_mouse_and_cooldown(self):
        self.ops.list_top_level_windows.return_value = [
            window(), window(102, name="SINMAI.exe"), window(103, pid=os.getpid()),
            window(104), window(105, is_minimized=True), window(106, y=60)]
        self.guard.register_app_hwnd(104)
        self.assertEqual([w["zone"] for w in self.guard.get_windows()],
                         ["occluded", "minimized", "top"])
        self.ops.is_left_mouse_down.return_value = True
        self.guard._guard_windows()
        self.ops.move_window_to_rect.assert_not_called()
        self.ops.is_left_mouse_down.return_value = False
        with patch("backend.window_guard.time.monotonic", return_value=10) as clock:
            self.guard._guard_windows()
            fitted = fit_rect_into_zone(Rect.from_dict(window()["rect"]), CIRCLE)
            self.ops.move_window_to_rect.assert_called_once_with(
                101, fitted.to_dict(), unmaximize=True, activate=False)
            self.ops.list_top_level_windows.return_value = [window(y=570)]
            self.guard._guard_windows()
            self.assertEqual(self.ops.move_window_to_rect.call_count, 1)
            clock.return_value = 11.1
            self.guard._guard_windows()
            self.assertEqual(self.ops.move_window_to_rect.call_count, 2)
        self.guard.update_config({"auto_guard_enabled": False})
        self.ops.list_top_level_windows.return_value = [window(202)]
        self.guard._guard_windows()
        self.assertEqual(self.ops.move_window_to_rect.call_count, 2)

    def test_real_daemon_with_fake_desktop_stops_promptly(self):
        moved = Event()
        self.ops.move_window_to_rect.side_effect = lambda *a, **kw: moved.set() or True
        self.guard.start()
        self.guard.start()
        self.assertTrue(moved.wait(2))
        self.ops.set_native_taskbar_visible.assert_called_once_with(False)
        self.assertTrue(self.guard.get_status()["native_taskbar_hidden"])
        self.ops.set_work_area.assert_called_once_with(CIRCLE.to_dict())
        self.guard.update_config({"hotkeys": {"toggle_hud": "alt+H"}})
        self.keys.reload.assert_called_once_with(self.guard.config["hotkeys"])
        self.guard.stop()
        self.assertFalse(self.guard._thread.is_alive())
        self.ops.set_native_taskbar_visible.assert_called_with(True)
        self.assertFalse(self.guard.native_taskbar_hidden)
        self.keys.start.assert_called_once()
        self.keys.stop.assert_called_once()
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        self.guard.stop()
        self.assertEqual(self.ops.set_work_area.call_count, 2)

    def test_interrupted_exit_streak_keeps_ports_released_even_without_auto_play(self):
        self.guard.update_config({"auto_play_mode_on_sinmai": False})
        scan = self.ops.find_running_processes
        with patch.object(self.guard.hid_service, "resume") as resume:
            for pid in (1, 2):
                scan.return_value = [dict(pid=pid, name="Sinmai.exe")]
                self.guard._check_processes()
                scan.return_value = []
                self.guard._check_processes()
                self.assertTrue(self.guard.game_running)
                self.assertFalse(self.guard.get_status()["input_capture_allowed"])
                self.assertEqual(self.guard.sinmai_pids, [pid])
                resume.assert_not_called()
            self.guard._check_processes()
            self.assertFalse(self.guard.game_running)
            self.assertTrue(self.guard.get_status()["input_capture_allowed"])
            resume.assert_called_once()

    def test_custom_game_processes_and_last_exit(self):
        self.guard.add_game(dict(name="Custom", path="bin/MyCustomGame.exe"))
        self.guard.add_game(dict(name="Other", path="loader.exe", watch_process="Child.exe"))
        self.guard.set_mode("paused")
        scan = self.ops.find_running_processes
        scan.return_value = [dict(pid=1, name="MyCustomGame.exe")]
        self.guard._check_processes()
        self.assertCountEqual(scan.call_args.args[0], ["Sinmai.exe", "amdaemon.exe",
                              "MyCustomGame.exe", "loader.exe", "Child.exe"])
        status = self.guard.get_status()
        self.assertEqual(status["mode"], "play")
        self.assertTrue(status["game_running"] and status["sinmai_running"])
        self.assertEqual(status["active_game_names"], ["MyCustomGame.exe"])
        scan.return_value.extend([dict(pid=2, name="Child.exe"), dict(pid=3, name="child.EXE")])
        self.guard._check_processes()
        self.assertCountEqual(self.guard.active_game_names, ["MyCustomGame.exe", "Child.exe"])
        scan.return_value = [dict(pid=2, name="Child.exe")]
        self.guard._check_processes()
        self.assertEqual(self.guard.mode, "play")
        scan.return_value = []
        self.guard._check_processes()
        self.assertTrue(self.guard.game_running)
        self.guard._check_processes()
        self.assertEqual(self.guard.mode, "paused")
        self.assertFalse(self.guard.game_running or self.guard.sinmai_running)
        self.assertEqual(self.guard.active_game_names, [])

    def test_custom_game_whitelist_with_auto_play_disabled(self):
        self.guard.update_config(dict(auto_play_mode_on_sinmai=False, game_processes=["Legacy.exe"]))
        game = self.guard.add_game(dict(name="Custom", path="loader.EXE", watch_process="Game.exe"))[-1]
        self.ops.list_top_level_windows.return_value = [
            window(1, name="LOADER.exe"), window(2, name="game.exe"), window(3, name="legacy.exe")]
        self.guard._guard_windows()
        self.ops.move_window_to_rect.assert_not_called()
        self.guard.remove_game(game["id"])
        self.assertEqual([w["hwnd"] for w in self.guard.get_windows()], [1, 2])

    def test_shortcut_launch_without_observed_child_recovers(self):
        path = self.manager.config_path.with_name("game.lnk")
        path.touch()
        item = self.guard.add_game(dict(name="Game", path=str(path), watch_process="Game.exe"))[-1]
        self.ops.launch_program.return_value = 0
        with patch("backend.window_guard.time.monotonic", return_value=100) as clock:
            self.guard.launch_game(item["id"])
            self.guard._check_processes()
            self.assertEqual(self.guard.mode, "play")
            clock.return_value = 120
            self.guard._check_processes()
            self.assertEqual(self.guard.mode, "play")
            clock.return_value = 125
            self.guard._check_processes()
            self.assertEqual(self.guard.mode, "debug")
            self.assertIsNone(self.guard._launch_deadline)

    def test_launch_handoff_requires_two_scans_of_same_watched_pid(self):
        path = self.manager.config_path.with_name("loader.exe")
        path.touch()
        item = self.guard.add_game(dict(name="Game", path=str(path), watch_process="Game.exe"))[-1]
        loader = dict(pid=123, name="loader.exe")
        child = dict(pid=456, name="game.EXE")
        with patch("backend.window_guard.time.monotonic", return_value=100):
            self.guard.launch_game(item["id"])
            for sample in ([loader], [loader], [], [child], [], [child], [dict(child, pid=789)]):
                self.ops.find_running_processes.return_value = sample
                self.guard._check_processes()
                self.assertEqual(self.guard.mode, "play")
                self.assertEqual(self.guard._launch_deadline, 125)
            self.guard._check_processes()
            self.assertIsNone(self.guard._launch_deadline)
            self.assertTrue(self.guard.game_running)
            self.ops.find_running_processes.return_value = []
            self.guard._check_processes()
            self.assertTrue(self.guard.game_running)
            self.guard._check_processes()
            self.assertEqual(self.guard.mode, "debug")

    def test_sinmai_launcher_pid_does_not_confirm_watched_child(self):
        path = self.manager.config_path.with_name("loader.exe")
        path.touch()
        self.guard.update_config({"sinmai": {"exe_path": str(path)}})
        self.guard.launch_sinmai()
        child = dict(pid=456, name="Sinmai.exe")
        for sample in ([dict(pid=123, name="loader.exe")], [], [child]):
            self.ops.find_running_processes.return_value = sample
            self.guard._check_processes()
            self.assertIsNotNone(self.guard._launch_deadline)
            self.assertEqual(self.guard.mode, "play")
        self.guard._check_processes()
        self.assertIsNone(self.guard._launch_deadline)
        self.ops.find_running_processes.return_value = []
        self.guard._check_processes()
        self.assertTrue(self.guard.game_running)
        self.guard._check_processes()
        self.assertEqual(self.guard.mode, "debug")

    def test_both_launchers_arm_deadline_before_geometry_failure(self):
        path = self.manager.config_path.with_name("Sinmai.exe")
        path.touch()
        self.guard.update_config({"sinmai": {"exe_path": str(path)}})
        item = self.guard.add_game(dict(name="Game", path=str(path)))[-1]
        for launch in (self.guard.launch_sinmai, lambda: self.guard.launch_game(item["id"])):
            with self.subTest(launch=launch), patch(
                    "backend.window_guard.time.monotonic", return_value=100) as clock:
                with patch.object(self.guard, "_refresh_geometry", side_effect=OSError("geometry")):
                    with self.assertRaisesRegex(OSError, "geometry"):
                        launch()
                self.assertEqual(self.guard._launch_deadline, 125)
                self.guard._check_processes()
                self.assertEqual(self.guard.mode, "play")
                clock.return_value = 125
                self.guard._check_processes()
                self.assertEqual(self.guard.mode, "debug")

    def test_game_edges_and_work_area_restore(self):
        events = []
        self.guard.subscribe(events.append)
        self.guard.set_work_area_locked(True)
        circle = CIRCLE.to_dict()
        self.assertEqual(self.guard.original_work_area, ORIGINAL)
        self.ops.find_running_processes.return_value = [{"pid": 12, "name": "Sinmai.exe"}]
        self.guard._check_processes()
        self.guard._guard_windows()
        self.ops.move_window_to_rect.assert_not_called()
        self.assertEqual(self.guard.mode, "play")
        self.assertEqual(self.guard.sinmai_pids, [12])
        self.assertTrue(self.guard.sinmai_running)
        self.assertFalse(self.guard.work_area_locked)
        self.assertFalse(self.guard.hud_visible)
        self.ops.set_native_taskbar_visible.assert_called_with(True)
        self.assertFalse(self.guard.desktop_visible)
        self.assertEqual(self.manager.load()["mode"], "debug")
        self.guard._check_processes()
        self.ops.find_running_processes.return_value = []
        self.guard._check_processes()
        self.assertFalse(self.guard.work_area_locked)
        self.guard._check_processes()
        self.assertEqual(self.guard.mode, "debug")
        self.assertTrue(self.guard.hud_visible)
        self.assertTrue(self.guard.work_area_locked)
        self.assertEqual(self.ops.set_work_area.call_args_list,
                         [call(circle), call(ORIGINAL), call(circle)])
        self.ops.set_native_taskbar_visible.assert_called_with(False)
        self.assertEqual(self.ui.desktop_visibility.call_args_list, [call(False), call(True)])
        self.assertEqual(self.ui.visibility.call_args_list, [call(False), call(True)])
        self.assertEqual([e["toast"]["message"] for e in events if "toast" in e],
                         ["检测到 Sinmai.exe 运行，已自动切入游玩模式", "Sinmai.exe 已退出，已恢复调试模式"])
        self.guard.unsubscribe(events.append)
        count = len(events)
        self.guard.set_mode("paused")
        self.assertEqual(len(events), count)
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        self.assertFalse(self.guard.work_area_locked)

    def test_no_debug_lock_when_game_already_running_and_manual_override(self):
        self.ops.find_running_processes.return_value = [{"pid": 42, "name": "amdaemon.exe"}]
        self.guard.start()
        self.ops.set_work_area.assert_not_called()
        self.assertEqual(self.guard.mode, "play")
        self.guard.set_mode("paused")
        self.ops.find_running_processes.return_value = []
        self.guard._check_processes()
        self.assertEqual(self.guard.mode, "paused")
        self.guard.update_config({"auto_play_mode_on_sinmai": False})
        self.ops.find_running_processes.return_value = [{"pid": 7}]
        self.guard._check_processes()
        self.assertEqual(self.guard.mode, "paused")

    def test_scaled_work_area_on_secondary_monitor(self):
        self.ops.enumerate_monitors.return_value.append(
            dict(PRIMARY, index=1, left=-2160, top=50, width=2160, height=3840,
                 is_primary=False, work_left=-2160, work_right=0, work_top=50, work_bottom=3850))
        self.guard.update_config({"monitor_index": 1})
        self.guard.set_work_area_locked(True)
        self.ops.set_work_area.assert_called_with(dict(x=-1918, y=2182, width=1676, height=1256))
        self.guard.stop()
        self.ops.set_work_area.assert_called_with(dict(x=-2160, y=50, width=2160, height=3800))

    def test_reconfigure_and_change_monitor_preserves_correct_backup(self):
        self.ops.enumerate_monitors.return_value.append(
            dict(PRIMARY, index=1, left=-1080, is_primary=False, work_left=-1080,
                 work_right=0, work_top=8, work_bottom=1900))
        self.guard.set_work_area_locked(True)
        self.guard.update_config({"dock_bar": {"height": 65}})
        self.ops.get_primary_work_area.assert_called_once()
        self.assertEqual(self.guard.original_work_area, ORIGINAL)
        self.guard.update_config({"monitor_index": 1})
        self.assertEqual(self.ops.set_work_area.call_args_list[-2], call(ORIGINAL))
        self.ops.set_work_area.assert_called_with(dict(CIRCLE.to_dict(), x=-959))
        self.ui.geometry.assert_called_with(self.guard.get_zones(), False)
        self.guard.stop()
        self.ops.set_work_area.assert_called_with(dict(x=-1080, y=8, width=1080, height=1892))

    def test_backup_failure_never_applies_and_restore_failure_is_retryable(self):
        self.ops.get_primary_work_area.side_effect = OSError("read error")
        with self.assertLogs("backend.window_guard", "WARNING"):
            self.assertFalse(self.guard.set_work_area_locked(True)["work_area_locked"])
        self.ops.set_work_area.assert_not_called()
        self.ops.get_primary_work_area.side_effect = None
        self.guard.set_work_area_locked(True)
        self.ops.get_primary_work_area.return_value = CIRCLE.to_dict()
        self.ops.set_work_area.return_value = False
        with self.assertLogs("backend.window_guard", "WARNING"):
            self.guard.stop()
        self.assertTrue(self.guard.recovery_pending)
        self.assertTrue(self.guard.work_area_locked)
        self.assertEqual(self.guard.original_work_area, ORIGINAL)
        self.keys.stop.assert_called_once()
        self.ops.set_work_area.return_value = True
        self.guard.stop()
        self.assertIsNone(self.guard.original_work_area)
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        self.assertFalse(self.guard.recovery_pending)

    def test_rejected_first_lock_no_redundant_restore_or_crash_loop(self):
        monitor = dict(PRIMARY, width=2560, height=1440)
        self.ops.enumerate_monitors.return_value = [
            monitor, dict(monitor, index=1, left=-2560, name="second", is_primary=False)]
        self.ops.get_primary_work_area.return_value = dict(x=0, y=0, width=2560, height=1380)
        self.ops.set_work_area.side_effect = [False, OSError("denied")]
        for _ in range(2):
            with self.assertLogs("backend.window_guard", "WARNING"):
                self.guard.start()
            self.assertFalse(self.guard.get_status()["work_area_locked"])
            self.assertTrue(self.guard._thread.is_alive())
            self.assertFalse(self.guard.recovery_pending)
            self.guard.stop()
            self.assertFalse(self.guard._recovery_path.exists())
        target = dict(x=966, y=800, width=628, height=470)
        self.assertEqual(self.ops.set_work_area.call_args_list, [call(target), call(target)])
        self.ops.set_native_taskbar_visible.assert_not_called()

    def test_rejected_lock_and_rollback_retain_original_until_repaired(self):
        self.ops.get_primary_work_area.side_effect = [ORIGINAL, CIRCLE.to_dict(), CIRCLE.to_dict()]
        self.ops.set_work_area.side_effect = [False, False, True]
        with self.assertLogs("backend.window_guard", "WARNING"):
            self.guard.start()
        self.assertFalse(self.guard.work_area_locked)
        self.assertEqual(self.guard.original_work_area, ORIGINAL)
        self.assertEqual(json.loads(self.guard._recovery_path.read_text())["original_work_area"],
                         ORIGINAL)
        self.ops.get_primary_work_area.side_effect = None
        self.ops.get_primary_work_area.return_value = CIRCLE.to_dict()
        self.guard.stop()
        self.assertEqual(self.ops.set_work_area.call_args_list,
                         [call(CIRCLE.to_dict()), call(ORIGINAL), call(ORIGINAL)])
        self.assertFalse(self.guard._recovery_path.exists())

    def test_already_restored_stale_journal_does_not_require_spi_set(self):
        self.guard._recovery_path.write_text(json.dumps(dict(
            pid=os.getpid() + 1, original_work_area=ORIGINAL, native_taskbar_hidden=False)))
        self.ops.set_work_area.return_value = False
        with (patch("backend.window_guard.psutil.pid_exists", return_value=False),
              self.assertLogs("backend.window_guard", "WARNING")):
            self.guard.start()
        self.ops.set_work_area.assert_called_once_with(CIRCLE.to_dict())
        self.assertFalse(self.guard._recovery_path.exists())
        self.assertFalse(self.guard.work_area_locked)

    def test_resolution_shrink_replaces_incompatible_work_area_with_fresh_baseline(self):
        large = dict(PRIMARY, width=2160, height=3840)
        old = dict(x=0, y=80, width=2160, height=3760)
        self.ops.enumerate_monitors.return_value = [large]
        self.ops.get_primary_work_area.return_value = old
        self.guard.set_work_area_locked(True)
        self.assertEqual(self.guard.original_work_area, old)
        self.ops.set_work_area.reset_mock()
        self.ops.enumerate_monitors.return_value = [PRIMARY]
        self.ops.get_primary_work_area.return_value = ORIGINAL
        with self.assertLogs("backend.window_guard", "WARNING"):
            self.guard._refresh_geometry()
        self.assertIsNone(self.guard._retry_restore_at)
        self.assertTrue(self.guard.work_area_locked)
        self.assertEqual(self.guard.original_work_area, ORIGINAL)
        self.ops.set_work_area.assert_called_once_with(CIRCLE.to_dict())
        journal = json.loads(self.guard._recovery_path.read_text())
        self.assertEqual(journal["original_work_area"], ORIGINAL)
        self.assertEqual(journal["original_monitor"]["width"], PRIMARY["width"])
        self.guard.stop()
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        self.assertFalse(self.guard._recovery_path.exists())

    def test_legacy_journal_after_resolution_shrink_does_not_retry_forever(self):
        old = dict(ORIGINAL, width=2160, height=3800)
        self.guard._recovery_path.write_text(json.dumps(dict(
            pid=os.getpid(), original_work_area=old, native_taskbar_hidden=False)))
        with self.assertLogs("backend.window_guard", "WARNING"):
            self.guard._recover_stale_state()
        self.assertFalse(self.guard.recovery_pending)
        self.assertIsNone(self.guard._retry_restore_at)
        self.ops.set_work_area.assert_not_called()
        self.guard._sync_work_area()
        self.assertEqual(self.guard.original_work_area, ORIGINAL)
        self.ops.set_work_area.assert_called_once_with(CIRCLE.to_dict())

    def test_stale_shrunken_monitor_journal_distinguishes_missing_display(self):
        large = dict(PRIMARY, index=1, width=2160, height=3840)
        old = dict(x=0, y=40, width=2160, height=3800)
        self.guard._recovery_path.write_text(json.dumps(dict(
            pid=os.getpid(), original_monitor=large, original_work_area=old, native_taskbar_hidden=False)))
        with self.assertLogs("backend.window_guard", "WARNING"):
            self.guard._recover_stale_state()
        self.assertIsNotNone(self.guard._retry_restore_at)
        self.assertEqual(self.guard.original_work_area, old)
        self.ops.enumerate_monitors.return_value = [dict(PRIMARY, index=1)]
        with self.assertLogs("backend.window_guard", "WARNING"):
            self.assertTrue(self.guard.restore_work_area())
        self.assertFalse(self.guard.recovery_pending)
        self.assertIsNone(self.guard._retry_restore_at)
        self.ops.set_work_area.assert_not_called()

    def test_unplugged_monitor_backup_is_not_applied_to_primary_or_lost(self):
        area = dict(ORIGINAL, x=-1080)
        self.guard._recovery_path.write_text(json.dumps(dict(
            pid=os.getpid() + 1, original_work_area=area, native_taskbar_hidden=True)))
        with (patch("backend.window_guard.psutil.pid_exists", return_value=False),
              self.assertLogs("backend.window_guard", "WARNING")):
            self.guard.start()
        self.ops.set_work_area.assert_not_called()
        self.ops.set_native_taskbar_visible.assert_called_once_with(True)
        self.assertEqual(self.guard.original_work_area, area)
        self.assertFalse(self.guard.work_area_locked)
        self.ops.enumerate_monitors.return_value.append(
            dict(PRIMARY, index=1, name="second", left=-1080, is_primary=False,
                 work_left=-959, work_top=1066, work_right=-121, work_bottom=1694))
        self.guard.stop()
        self.ops.set_work_area.assert_called_once_with(area)
        self.assertFalse(self.guard._recovery_path.exists())

    def test_invalid_coordinates_still_repair_taskbar(self):
        self.guard._recovery_path.write_text(json.dumps(dict(
            pid=os.getpid() + 1, original_work_area=dict(ORIGINAL, width=-1),
            native_taskbar_hidden=True)))
        with (patch("backend.window_guard.psutil.pid_exists", return_value=False),
              self.assertLogs("backend.window_guard", "WARNING")):
            self.guard.start()
        self.ops.set_work_area.assert_called_once_with(CIRCLE.to_dict())
        self.assertEqual(self.ops.set_native_taskbar_visible.call_args_list, [call(True), call(False)])
        self.guard.stop()
        self.assertFalse(self.guard._recovery_path.exists())

    def test_unreadable_journal_is_not_overwritten(self):
        for contents in ("{bad", '{"pid":4294967295}'):
            with self.subTest(contents=contents):
                self.guard._recovery_path.write_text(contents)
                with self.assertLogs("backend.window_guard", "WARNING"):
                    self.guard.start()
                self.guard.stop()
                self.ops.set_work_area.assert_not_called()
                self.ops.set_native_taskbar_visible.assert_not_called()
                self.assertEqual(self.guard._recovery_path.read_text(), contents)

    def test_monitor_switch_cannot_replace_pending_primary_backup(self):
        self.guard.set_work_area_locked(True)
        self.ops.get_primary_work_area.return_value = CIRCLE.to_dict()
        self.ops.enumerate_monitors.return_value.append(
            dict(PRIMARY, index=1, name="second", left=-1080, is_primary=False,
                 work_left=-1080, work_top=0, work_right=0, work_bottom=1880))
        self.ops.set_work_area.side_effect = OSError("denied")
        with self.assertLogs("backend.window_guard", "WARNING"):
            self.guard.update_config({"monitor_index": 1})
        self.assertEqual(self.ops.set_work_area.call_args_list, [call(CIRCLE.to_dict()), call(ORIGINAL)])
        self.assertEqual(self.guard.original_work_area, ORIGINAL)
        self.ops.set_work_area.side_effect = None
        self.guard.stop()
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        self.assertFalse(self.guard._recovery_path.exists())

    def test_recovery_journal_replays_before_new_backup_then_cleans_up(self):
        journal = self.manager.config_path.with_name("recovery_state.json")
        stale = dict(pid=os.getpid() + 1, original_work_area=ORIGINAL, native_taskbar_hidden=True)
        journal.write_text(json.dumps(stale), encoding="utf-8")
        fresh = dict(ORIGINAL, height=1840)

        def backup():
            if not self.ops.set_work_area.called:
                return CIRCLE.to_dict()  # Stale lock is still present.
            self.ops.set_work_area.assert_called_once_with(ORIGINAL)
            self.ops.set_native_taskbar_visible.assert_called_once_with(True)
            self.assertFalse(journal.exists())
            return fresh

        def change_shell(value):
            if value == CIRCLE.to_dict() or value is False:
                self.assertEqual(json.loads(journal.read_text(encoding="utf-8")),
                                 dict(pid=os.getpid(), original_work_area=fresh,
                                      original_monitor={k: PRIMARY[k] for k in
                                                        ("index", "left", "top", "width", "height")},
                                      native_taskbar_hidden=value is False))
            return True

        self.ops.get_primary_work_area.side_effect = backup
        self.ops.set_work_area.side_effect = change_shell
        self.ops.set_native_taskbar_visible.side_effect = change_shell
        with patch("backend.window_guard.psutil.pid_exists", return_value=False) as exists:
            self.guard.start()
            exists.assert_called_once_with(stale["pid"])
        self.assertTrue(journal.exists())
        self.guard.stop()
        self.ops.set_work_area.assert_called_with(fresh)
        self.assertFalse(journal.exists())

    def test_recovery_never_overwrites_live_owner_or_failed_repair(self):
        journal = self.manager.config_path.with_name("recovery_state.json")
        stale = dict(pid=os.getpid() + 1, original_work_area=ORIGINAL, native_taskbar_hidden=True)
        journal.write_text(json.dumps(stale), encoding="utf-8")
        with patch("backend.window_guard.psutil.pid_exists", return_value=True):
            with self.assertRaises(RuntimeError):
                self.guard.start()
        self.ops.set_work_area.assert_not_called()
        self.ops.set_native_taskbar_visible.assert_not_called()
        self.ops.set_work_area.return_value = False
        self.ops.get_primary_work_area.return_value = CIRCLE.to_dict()
        with (patch("backend.window_guard.psutil.pid_exists", return_value=False),
              self.assertLogs("backend.window_guard", "WARNING")):
            self.guard.start()
        self.ops.set_native_taskbar_visible.assert_called_once_with(True)
        self.ops.set_work_area.assert_called_once_with(ORIGINAL)
        self.assertFalse(self.guard.work_area_locked)
        self.assertEqual(json.loads(journal.read_text(encoding="utf-8")),
                         dict(stale, pid=os.getpid(), native_taskbar_hidden=False))
        self.ops.set_work_area.return_value = True
        self.guard.stop()
        self.assertFalse(journal.exists())

    def test_journal_replace_failure_prevents_desktop_mutation(self):
        directory = self.manager.config_path.parent
        before = set(directory.iterdir())
        with patch("backend.window_guard.os.replace", side_effect=OSError("write failed")):
            with self.assertLogs("backend.window_guard", "ERROR"):
                self.guard.start()
            self.guard.stop()
            self.guard.config["work_area_lock_enabled"] = False
            with self.assertLogs("backend.window_guard", "ERROR"):
                self.guard.start()
        self.ops.set_work_area.assert_not_called()
        self.ops.set_native_taskbar_visible.assert_not_called()
        self.assertEqual(set(directory.iterdir()), before)

    def test_stop_restores_even_when_hotkey_cleanup_fails(self):
        self.guard.set_work_area_locked(True)
        self.keys.stop.side_effect = OSError("hotkey error")
        with self.assertLogs("backend.window_guard", "ERROR"):
            self.guard.stop()
        self.keys.stop.side_effect = None
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        self.assertFalse(self.guard.work_area_locked)

    def test_auto_sweeps_ignore_other_monitors_and_minimized_windows(self):
        self.ops.enumerate_monitors.return_value.append(
            dict(PRIMARY, index=1, left=-1080, top=50, is_primary=False,
                 work_left=-1080, work_top=50, work_right=0, work_bottom=1970))
        self.guard.update_config({"monitor_index": 1})
        self.ops.list_top_level_windows.return_value = [
            window(1, rect=Rect(0, 600, 300, 200).to_dict()),
            window(2, rect=Rect(-1080, -50, 300, 100).to_dict()),
            window(3, rect=Rect(-400, 600, 200, 200).to_dict(), is_minimized=True),
            window(4, rect=Rect(-1, 600, 300, 200).to_dict()),
            window(5, rect=Rect(-1000, 600, 300, 200).to_dict())]
        move = self.ops.move_window_to_rect
        self.guard._guard_windows()
        self.assertEqual([c.args[0] for c in move.call_args_list], [4, 5])
        move.reset_mock()
        move.side_effect = [True, False]
        self.assertEqual(self.guard.gather_all_windows(only_occluded=True, tile=True),
                         dict(ok=True, moved=1, attempted_count=2, moved_count=1, failed_count=1))
        self.assertEqual([c.args[0] for c in move.call_args_list], [4, 5])
        move.reset_mock(side_effect=True)
        self.assertEqual(self.guard.gather_all_windows()["attempted_count"], 5)
        self.assertEqual([c.args[0] for c in move.call_args_list], [1, 2, 3, 4, 5])

    def test_gather_stacked_tiled_and_only_occluded(self):
        self.ops.list_top_level_windows.return_value = [window(), window(102, 60)]
        self.assertEqual(self.guard.gather_all_windows(),
                         dict(ok=True, moved=2, attempted_count=2, moved_count=2, failed_count=0))
        for move in self.ops.move_window_to_rect.call_args_list:
            rect = Rect.from_dict(move.args[1])
            self.assertTrue(CIRCLE.x <= rect.x < rect.right <= CIRCLE.right)
            self.assertTrue(CIRCLE.y <= rect.y < rect.bottom <= CIRCLE.bottom)
            self.assertFalse(move.kwargs["activate"])
        self.guard.gather_all_windows(tile=True)
        self.assertEqual([c.args[1] for c in self.ops.move_window_to_rect.call_args_list[-2:]],
                         [r.to_dict() for r in tile_rects_in_zone(2, CIRCLE)])
        self.assertEqual(self.guard.gather_all_windows(only_occluded=True)["moved_count"], 1)

    def test_taskbar_toggle_and_play_without_work_area_lock(self):
        self.guard.update_config({"work_area_lock_enabled": False, "hide_native_taskbar": True})
        setter = self.ops.set_native_taskbar_visible
        setter.assert_called_once_with(False)
        self.assertFalse(self.guard.update_config({"hide_native_taskbar": False})["native_taskbar_hidden"])
        setter.assert_called_with(True)
        self.assertTrue(self.guard.update_config({"hide_native_taskbar": True})["native_taskbar_hidden"])
        setter.assert_called_with(False)
        self.assertFalse(self.guard.set_mode("play")["native_taskbar_hidden"])
        setter.assert_called_with(True)
        self.ops.set_work_area.assert_not_called()

    def test_stop_retries_failed_taskbar_restore(self):
        self.guard.set_mode("debug")
        journal = self.manager.config_path.with_name("recovery_state.json")
        setter = self.ops.set_native_taskbar_visible
        setter.return_value = False
        with self.assertLogs("backend.window_guard", level="WARNING"):
            self.guard.stop()
        self.assertTrue(self.guard.native_taskbar_hidden)
        self.assertEqual(json.loads(journal.read_text(encoding="utf-8")),
                         dict(pid=os.getpid(), original_work_area=None, native_taskbar_hidden=True))
        setter.return_value = True
        self.guard.stop()
        self.assertFalse(self.guard.native_taskbar_hidden)
        self.assertFalse(journal.exists())
        self.assertEqual(setter.call_args_list, [call(False), call(True), call(True)])

    def test_recovery_restores_taskbar_even_if_work_area_fails(self):
        for action in ("emergency_recover", "stop"):
            with self.subTest(action=action):
                guard = fake_service(self)
                guard.set_mode("debug")
                self.assertTrue(guard.native_taskbar_hidden)
                self.ops.get_primary_work_area.return_value = CIRCLE.to_dict()
                self.ops.set_work_area.return_value = False
                with self.assertLogs("backend.window_guard", "WARNING"):
                    getattr(guard, action)()
                self.ops.set_native_taskbar_visible.assert_called_with(True)
                self.assertFalse(guard.native_taskbar_hidden)
                self.assertEqual(guard.original_work_area, ORIGINAL)
                self.ops.set_work_area.return_value = True
                guard.stop()
                self.assertFalse(guard._recovery_path.exists())

    def test_emergency_unlocks_and_rescues_only_hidden(self):
        self.ops.list_top_level_windows.return_value = [window(), window(102, 60)]
        self.guard.set_mode("debug")
        self.guard.set_hud_visible(False)
        status = self.guard.emergency_recover()
        self.assertFalse(status["native_taskbar_hidden"])
        self.assertFalse(self.manager.load()["hide_native_taskbar"])
        self.ops.set_native_taskbar_visible.assert_called_with(True)
        self.assertTrue(status["hud_visible"])
        self.assertFalse(status["work_area_locked"])
        self.ops.set_work_area.assert_called_with(ORIGINAL)
        self.ops.move_window_to_rect.assert_called_once()
        self.assertEqual(self.ops.move_window_to_rect.call_args.args[0], 101)
        self.guard.set_mode("play")
        self.assertEqual(self.guard.emergency_recover()["mode"], "debug")

    def test_focus_restores_before_rescue_and_validates_handle(self):
        self.ops.list_top_level_windows.side_effect = [[window(is_minimized=True)], [window()], []]
        self.assertTrue(self.guard.focus_window(101))
        self.ops.move_window_to_rect.assert_called_once()
        self.ops.focus_window.assert_called_with(101)
        with self.assertRaises(LookupError):
            self.guard.close_window(999)
        self.ops.close_window.assert_not_called()

    def test_launch_and_hotkeys(self):
        game = self.manager.config_path.with_name("Sinmai.exe")
        self.guard.update_config({"sinmai": {"exe_path": str(game), "args": "-test"}})
        with self.assertRaises(ValueError):
            self.guard.launch_sinmai()
        game.touch()
        self.assertEqual(self.guard.launch_sinmai(), {"ok": True, "pid": 123})
        self.ops.launch_program.assert_called_once_with(str(game), "-test", "")
        self.assertEqual(self.guard.mode, "play")
        self.guard.handle_hotkey("toggle_mode")
        self.assertEqual(self.guard.mode, "debug")
        self.guard.handle_hotkey("toggle_hud")
        self.assertFalse(self.guard.hud_visible)
        for action in ("gather_all", "move_active_top", "move_active_circle", "emergency_recover"):
            self.guard.handle_hotkey(action)
        self.assertEqual(self.ops.move_window_to_rect.call_count, 4)
        self.assertGreater(self.ops.move_window_to_rect.call_args_list[2].args[1]["y"], 840)
        self.assertTrue(self.guard.hud_visible)
