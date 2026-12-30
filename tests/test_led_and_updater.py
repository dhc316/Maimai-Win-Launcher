"""Protocol fixtures, mocked native I/O and fully offline update staging."""

import base64
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, call, patch

from backend import hid_input as hid, led_output as led, updater as up, winusb_input as usb
from backend.config import DEFAULT_CONFIG
from tests.test_hid_input import Port


class LEDTests(unittest.TestCase):
    def test_sega_commands_and_escaping(self):
        self.assertEqual(led.set_button(3, led.WHITE), bytes.fromhex("e0 11 01 05 31 03 ff ff ff 48"))
        self.assertEqual(led.set_all((1, 2, 3)), bytes.fromhex("e0 11 01 08 32 00 20 00 01 02 03 00 72"))
        self.assertEqual(led.set_fet(5), bytes.fromhex("e0 11 01 04 39 05 00 00 54"))
        self.assertEqual(led.set_top((224, 208, 0)), bytes.fromhex("e0 11 01 04 3a d0 df d0 cf 00 00"))
        self.assertEqual(led.packet(0xBD), bytes.fromhex("e0 11 01 01 bd d0 cf"))
        self.assertEqual(led.UPDATE, bytes.fromhex("e0 11 01 01 3c 4f"))
        self.assertEqual(led.KEEPALIVE, bytes.fromhex("e0 11 01 01 f1 04"))

    def test_output_report_layout(self):
        colors = [tuple(range(i, i + 3)) for i in range(1, 25, 3)]
        report = led.maimoller_report(colors, (25, 26, 27), (28, 29, 30), 1)
        self.assertEqual(report, b"\x01" + bytes(range(1, 31)) + b"\x01" + bytes(32))
        self.assertEqual(led.sega_frame(colors),
                         b"".join(led.set_button(i, v) for i, v in enumerate(colors)) + led.UPDATE)
        with self.assertRaises(ValueError):
            led.maimoller_report(colors[:-1])

    def test_brightness_preview_and_press_deadlines(self):
        now = Mock(return_value=10.0)
        service = led.CabinetLEDService(None, None, clock=now)
        service.start(dict(DEFAULT_CONFIG["led_output"], brightness=1))
        self.addCleanup(service.release_sync, "end")
        guide = service._colors(10)
        for i, rgb in led.GUIDE.items():
            self.assertEqual(guide[i], rgb)
        self.assertNotEqual(guide[1], service._colors(11)[1])
        service.flash_button(4)
        self.assertEqual(service._colors(10.179)[3], led.WHITE)
        self.assertEqual(service._colors(10.181)[3], guide[3])
        service.test("flash")
        self.assertEqual(service._colors(10.05), (led.WHITE,) * 8)
        service.test("off")
        self.assertEqual(service._colors(10.05), (led.BLACK,) * 8)
        service.test("rainbow")
        self.assertEqual(len(set(service._colors(11))), 8)
        self.assertEqual(service._colors(14)[0], guide[0])
        self.assertEqual(led.button_colors("prism_guide", 0, 1, [0] * 8), (led.BLACK,) * 8)

    def test_serial_default_keepalive_and_blackout(self):
        factory, h, u = Mock(), Mock(), Mock()
        service = led.CabinetLEDService(h, u, serial_factory=factory)
        for instant in (0, 0.2, 0.99, 1.0, 1.5):
            service._send((led.WHITE,) * 8, instant)
        self.assertEqual(u.send_npro_led.call_args_list.count(call(led.KEEPALIVE)), 2)
        factory.assert_not_called()
        written = Event()
        port = factory.return_value
        port.write.side_effect = lambda data: written.set()
        service.start(dict(DEFAULT_CONFIG["led_output"], serial_port="COM4"))
        self.addCleanup(service.release_sync, "end")
        self.assertTrue(written.wait(1))
        self.assertTrue(service.release_sync("play_mode"))
        factory.assert_called_once_with("COM4", 115200)
        port.open.assert_called_once()
        port.close.assert_called_once()
        off = led.sega_frame((led.BLACK,) * 8)
        self.assertEqual(port.method_calls[-2:], [call.write(off), call.close()])
        u.send_npro_led.assert_called_with(off)
        h.send_maimoller_led.assert_called_with(b"\x01" + bytes(63))
        status = service.get_status()
        self.assertTrue(status["released"])
        self.assertEqual(status["release_reason"], "play_mode")
        self.assertFalse(status["connected_backends"])

    def test_serial_reconnect_and_failure_isolation(self):
        port = Mock()
        port.open.side_effect = [OSError("busy"), None]
        factory = Mock(return_value=port)
        usb_service = Mock()
        cfg = dict(DEFAULT_CONFIG["led_output"], serial_port="COM5", serial_baudrate=9600)
        service = led.CabinetLEDService(None, usb_service, serial_factory=factory, config=cfg)
        colors = service._colors(0)
        for now in (0, 1):
            service._send(colors, now)
            self.assertIn("busy", service.get_status()["last_error"])
            self.assertEqual(service.get_status()["connected_backends"], ["npro_winusb"])
        factory.assert_called_once_with("COM5", 9600)
        self.assertGreater(service._send(colors, 2), 0.05)
        self.assertEqual(service.get_status()["last_error"], "")
        self.assertEqual(service.get_status()["connected_backends"], ["npro_winusb", "serial"])
        service._send((led.BLACK,) * 8, 3, final=True)
        self.assertEqual(port.close.call_count, 2)

    def test_blackout_write_errors_warn_without_wedging_release(self):
        written, port, usb_service = Event(), Mock(), Mock()
        off = led.sega_frame((led.BLACK,) * 8)

        def write(data):
            if data == off:
                raise OSError("last frame")
            written.set()
            return True

        port.write.side_effect = usb_service.send_npro_led.side_effect = write
        service = led.CabinetLEDService(None, usb_service, serial_factory=lambda *a: port)
        service.start(dict(DEFAULT_CONFIG["led_output"], serial_port="COM4"))
        self.addCleanup(service.release_sync, "end")
        self.assertTrue(written.wait(1))
        with self.assertLogs("backend.led_output", "WARNING"):
            self.assertTrue(service.release_sync("game_launch"))
        port.close.assert_called_once()
        self.assertTrue(service.release_sync("game_launch"))
        status = service.get_status()
        self.assertTrue(status["released"])
        self.assertEqual(status["last_error"], "")
        self.assertIn("serial: last frame", status["blackout_error"])
        self.assertIn("npro_winusb: last frame", status["blackout_error"])
        port.write.side_effect = usb_service.send_npro_led.side_effect = None
        self.assertTrue(service.resume())
        self.assertEqual(service.get_status()["blackout_error"], "")

    def test_blackout_warning_does_not_mask_a_fatal_close_failure(self):
        port = Mock()
        port.write.side_effect = OSError("write failed")
        port.close.side_effect = OSError("still open")
        service = led.CabinetLEDService(None, None)
        service._serial = port
        with self.assertLogs("backend.led_output", "WARNING"):
            service._send((led.BLACK,) * 8, 0, final=True)
        self.assertFalse(service.release_sync("game_launch"))
        status = service.get_status()
        self.assertIn("write failed", status["blackout_error"])
        self.assertIn("still open", status["last_error"])
        self.assertFalse(status["released"])
        self.assertFalse(service.resume())
        port.close.assert_called_once()

    def test_serial_unconfirmed_close_is_latched(self):
        written, port = Event(), Mock()
        port.write.side_effect = lambda data: written.set()
        port.close.return_value = False
        service = led.CabinetLEDService(None, None, serial_factory=lambda *a: port)
        service.start(dict(DEFAULT_CONFIG["led_output"], serial_port="COM4"))
        self.addCleanup(service.release_sync, "end")
        self.assertTrue(written.wait(1))
        self.assertFalse(service.release_sync("play_mode"))
        self.assertFalse(service.release_sync("game_launch"))
        self.assertFalse(service.resume())
        self.assertIn("close", service.get_status()["last_error"])

    def test_blocked_output_cannot_confirm_handoff(self):
        entered, resume, h = Event(), Event(), Mock()

        def blocked(report):
            entered.set()
            return resume.wait(2)

        h.send_maimoller_led.side_effect = blocked
        service = led.CabinetLEDService(h, None)
        service.start(DEFAULT_CONFIG["led_output"])
        self.addCleanup(service.release_sync, "end")
        self.addCleanup(resume.set)
        self.assertTrue(entered.wait(1))
        self.assertFalse(service.release_sync("game_launch", timeout=0.01))
        self.assertFalse(service.get_status()["released"])
        self.assertIn("timed out", service.get_status()["last_error"])
        self.assertFalse(service.resume())
        resume.set()
        self.assertTrue(service.release_sync("game_launch"))
        self.assertEqual(service.get_status()["last_error"], "")

    def test_hid_reader_reuses_handle_and_reports_releases(self):
        device = hid.identify_device("vid_0e8f&pid_1224")
        port, events = Port(device), Queue()
        port.write_output = Mock(return_value=True)
        factory = Mock(return_value=port)
        service = hid.CabinetHIDService(factory, lambda: [device])
        self.addCleanup(service.stop)
        service.start({"release_settle_ms": 0}, {"w": "menu"}, lambda *args: events.put(args),
                      lambda *args: events.put(args), with_source=True)
        self.assertTrue(port.reading.wait(1))
        for frame in (bytes(8), b"\x01\x01\0\0\0\0\x01\0", bytes(8)):
            port.reports.put(frame)
        self.assertEqual(events.get(timeout=1), ("w", "menu", "maimoller"))
        self.assertEqual(events.get(timeout=1), (["A1"], ["A1"], "maimoller"))
        self.assertEqual(events.get(timeout=1), ([], [], "maimoller"))
        report = led.maimoller_report((led.WHITE,) * 8)
        self.assertTrue(service.send_maimoller_led(report))
        self.assertTrue(service.release_sync("play_mode"))
        self.assertFalse(service.send_maimoller_led(report))
        port.write_output.assert_called_once_with(report)
        factory.assert_called_once()

    def test_hid_overlapped_write_and_partial_transfer(self):
        api = Mock()
        api.CreateEventW.return_value = 45
        with patch.object(hid, "_api", return_value=api):
            transport = hid.Win32HIDTransport(hid.identify_device("vid_0e8f&pid_1224"))
        transport._file = 44
        report = led.maimoller_report((led.WHITE,) * 8)
        self.assertFalse(transport.write_output(report))
        transport._writable = True
        def complete(handle, ov, count, wait):
            count._obj.value = 64
            return True
        api.GetOverlappedResult.side_effect = complete
        self.assertTrue(transport.write_output(report))
        self.assertEqual(api.WriteFile.call_args.args[1].raw, report)
        api.CloseHandle.assert_called_once_with(45)
        api.GetOverlappedResult.side_effect = None
        with self.assertRaises(OSError):
            transport.write_output(report)

    def test_npro_input_and_output_share_filtered_reader(self):
        device = usb.identify_device("vid_2e3c&pid_5751")
        port, events = Port(device), Queue()
        port.write_pipe = Mock(return_value=True)
        factory = Mock(return_value=port)
        service = usb.CabinetWinUsbService(factory, lambda: [device])
        self.addCleanup(service.stop)
        service.start({"release_settle_ms": 0}, {"w": "menu"}, lambda *args: events.put(args),
                      lambda *args: events.put(args), with_source=True)
        self.assertTrue(port.reading.wait(1))
        port.reports.put(bytes(8) + b"\x01\0\0\0\0\0\x01\0" + bytes(8))
        self.assertEqual(events.get(timeout=1), ("w", "menu", "npro_winusb"))
        self.assertEqual(events.get(timeout=1), (["A1"], ["A1"], "npro_winusb"))
        self.assertEqual(events.get(timeout=1), ([], [], "npro_winusb"))
        self.assertTrue(service.send_npro_led(led.KEEPALIVE))
        self.assertTrue(service.release_sync("game_launch"))
        self.assertFalse(service.send_npro_led(led.KEEPALIVE))
        port.write_pipe.assert_called_once_with(led.KEEPALIVE)
        factory.assert_called_once()

    def test_npro_discovers_bulk_out_after_in(self):
        api = Mock()
        api.CreateFileW.return_value = 35
        def init(handle, ptr):
            ptr._obj.value = 36
            return True
        def desc(handle, alt, ptr):
            ptr._obj.number, ptr._obj.endpoints = 0, 3
            return True
        def query(handle, alt, index, ptr):
            ptr._obj.type, ptr._obj.id = [(2, 0x81), (3, 2), (2, 5)][index]
            return True
        def write(handle, pipe, data, length, count, ov):
            count._obj.value = length
            return True
        api.WinUsb_Initialize.side_effect = init
        api.WinUsb_QueryInterfaceSettings.side_effect = desc
        api.WinUsb_QueryPipe.side_effect = query
        api.WinUsb_WritePipe.side_effect = write
        with patch.object(usb, "_api", return_value=api):
            port = usb.WinUsbTransport(usb.identify_device("vid_2e3c&pid_5751"))
        port.open()
        self.assertTrue(port.write_pipe(led.KEEPALIVE))
        self.assertEqual(api.WinUsb_WritePipe.call_args.args[:2], (36, 5))
        self.assertEqual(bytes(api.WinUsb_WritePipe.call_args.args[2]), led.KEEPALIVE)
        api.CreateFileW.assert_called_once()
        port.close()
        self.assertFalse(port.write_pipe(led.KEEPALIVE))


class UpdateTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.path = Path(root) / "launcher ' & test.exe"
        self.new = self.path.with_name(self.path.name + ".new")
        self.path.write_bytes(b"old")
        self.data = bytes(range(256)) * 1025
        self.digest = sha256(self.data).hexdigest()
        self.url = f"https://github.com/{up.GITHUB_REPO}/releases/download/v2.1.0/{up.ASSET}"
        self.asset = dict(name=up.ASSET, size=len(self.data), browser_download_url=self.url)
        self.release = dict(tag_name="v2.1.0", assets=[self.asset], body="SHA256: " + self.digest.upper())
        self.network = Mock(side_effect=self.open_url)
        self.restart = Mock()
        self.updater = up.Updater(executable=self.path, frozen=True, opener=self.network, restart=self.restart)

    def open_url(self, url, *, timeout):
        self.assertEqual(timeout, 10)
        if url == up.API_URL:
            return BytesIO(json.dumps(self.release).encode())
        self.assertEqual(url, self.url)
        return BytesIO(self.data)

    def test_semver_rules(self):
        versions = ["1.0.0-alpha", "1.0.0-alpha.3", "1.0.0-alpha.11", "1.0.0-alpha.beta",
                    "1.0.0-beta", "1.0.0-rc.1", "v1.0.0", "1.2.0", "1.12.0", "2.0.0"]
        keys = [up.semver(v) for v in versions]
        self.assertEqual(keys, sorted(set(keys)))
        self.assertEqual(up.semver("v1.3.0+test"), up.semver("1.3.0"))
        for tag in ("1.2", "1.3.0-03", "01.3.0", "1.2.3-"):
            with self.assertRaises(ValueError):
                up.semver(tag)

    def test_metadata_and_update_eligibility(self):
        info = self.updater.check()
        self.assertEqual(up.APP_VERSION, "2.0.1")
        self.assertEqual(info, dict(current_version="2.0.1", latest_version="2.1.0", has_update=True,
                         release_url=f"https://github.com/{up.GITHUB_REPO}/releases/latest",
                         asset_name=up.ASSET, asset_size=len(self.data), sha256=self.digest,
                         notes=self.release["body"], can_self_update=True))
        self.release["tag_name"] = "v2.0.1"
        self.assertFalse(self.updater.check()["has_update"])
        with self.assertRaises(ValueError):
            self.updater.apply(True)
        self.release["tag_name"] = "v2.1.0"
        self.asset["name"] = "setup.exe"
        self.assertFalse(self.updater.check()["can_self_update"])

    def test_no_download_without_confirm_frozen_and_checksum(self):
        source = up.Updater(frozen=False, opener=self.network, restart=self.restart)
        for client, value in ((source, True), (self.updater, 1), (self.updater, False), (self.updater, "true")):
            with self.assertRaises(ValueError):
                client.apply(value)
        self.network.assert_not_called()
        self.assertFalse(source.check()["can_self_update"])
        for notes in ("", self.digest + "a", self.digest + "\n" + "a" * 64):
            self.release["body"] = notes
            with self.assertRaises(ValueError):
                self.updater.apply(True)
        self.assertFalse(self.new.exists())
        self.restart.assert_not_called()

    def test_host_and_redirect_checks(self):
        for host in up.ASSET_HOSTS:
            self.asset["browser_download_url"] = f"https://{host}/file"
            self.assertTrue(self.updater.check()["can_self_update"])
        for url in ("http://github.com/file", "file:///tmp/foo", "https://github.com.evil.com/file",
                    "https://evil.com@github.com/file", "https://github.com:1234/file",
                    "https://api.github.com/file", "https://github.com\\@evil.com/file"):
            self.asset["browser_download_url"] = url
            self.assertFalse(self.updater.check()["can_self_update"])
            with self.assertRaises(ValueError):
                up._Redirects(up.ASSET_HOSTS).redirect_request(None, None, 302, "", {}, url)
        self.asset["browser_download_url"] = self.url
        self.assertTrue(self.updater.check()["can_self_update"])
        bad = BytesIO(self.data)
        bad.url = "https://outside.invalid/file"
        self.network.side_effect = [BytesIO(json.dumps(self.release).encode()), bad]
        with self.assertRaises(ValueError):
            self.updater.apply(True)
        self.assertTrue(bad.closed)
        self.assertFalse(self.new.exists())

    def test_checksum_list_and_metadata_limits(self):
        self.release["body"] = "a" * 64 + "  source.zip\n" + self.digest + "  " + up.ASSET
        self.assertEqual(self.updater.check()["sha256"], self.digest)
        with patch.object(up, "MAX_METADATA", 64), self.assertRaisesRegex(ValueError, "metadata"):
            self.updater.apply(True)
        self.assertFalse(self.new.exists())
        self.restart.assert_not_called()

    def test_stream_and_restart_only_once(self):
        self.assertTrue(self.updater.apply(True)["restarting"])
        self.assertEqual(self.path.read_bytes(), b"old")
        self.assertEqual(self.new.read_bytes(), self.data)
        self.restart.assert_called_once_with(self.path, self.digest)
        with self.assertRaises(RuntimeError):
            self.updater.apply(True)
        self.assertEqual(self.network.call_args_list, [call(up.API_URL, timeout=10), call(self.url, timeout=10)])

    def test_mismatch_oversize_and_interrupted_download(self):
        for size in (up.MAX_SIZE + 1, 0, -1, True, len(self.data) - 1, len(self.data) + 1):
            self.asset["size"] = size
            with self.assertRaises(ValueError):
                self.updater.apply(True)
            self.assertFalse(self.new.exists())
        self.asset["size"] = len(self.data)
        self.data = b"x" * len(self.data)
        with self.assertRaisesRegex(ValueError, "SHA256"):
            self.updater.apply(True)
        self.assertFalse(self.new.exists())
        self.network.side_effect = [BytesIO(json.dumps(self.release).encode()), TimeoutError()]
        with self.assertRaises(TimeoutError):
            self.updater.apply(True)
        self.assertFalse(self.new.exists())
        self.restart.assert_not_called()

    def test_preserve_existing_stage_and_clean_up_failed_schedule(self):
        self.restart.side_effect = OSError("unavailable")
        with self.assertRaises(OSError):
            self.updater.apply(True)
        self.assertFalse(self.new.exists())
        self.new.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            self.updater.apply(True)
        self.assertEqual(self.new.read_bytes(), b"existing")
        self.assertEqual(self.path.read_bytes(), b"old")

    def test_apply_rejects_changed_release_asset_or_digest_before_download(self):
        self.asset["digest"] = "sha256:" + "0" * 64
        self.assertFalse(self.updater.check()["can_self_update"])
        del self.asset["digest"]
        self.assertTrue(self.updater.check()["can_self_update"])
        for obj, key, changed in [
            (self.release, "tag_name", "v2.2.0"),
            (self.release, "body", "SHA256: " + "1" * 64),
            (self.asset, "size", len(self.data) + 1),
            (self.asset, "browser_download_url", self.url + "?different"),
        ]:
            with self.subTest(key=key), patch.dict(obj, {key: changed}):
                with self.assertRaisesRegex(ValueError, "Release changed"):
                    self.updater.apply(True)
        self.assertFalse(self.new.exists())
        self.restart.assert_not_called()
        self.assertTrue(all(c.args == (up.API_URL,) for c in self.network.call_args_list))

    def test_stale_cleanup_is_limited_to_owned_regular_files_and_keeps_backup(self):
        older, newest, unrelated, other = [
            self.path.with_name(self.path.name + suffix)
            for suffix in ("." + "a" * 32 + ".bak", "." + "b" * 32 + ".bak",
                           ".manual.bak", ".other.new")]
        for i, file in enumerate((self.new, older, newest, unrelated, other)):
            file.write_bytes(b"stale")
            os.utime(file, (1000000000 + i, 1000000000 + i))
        self.updater.apply(True)
        self.assertEqual(self.new.read_bytes(), self.data)
        self.assertFalse(older.exists())
        for file in (newest, unrelated, other):
            self.assertEqual(file.read_bytes(), b"stale")

    def test_locked_stage_is_not_truncated(self):
        self.new.write_bytes(b"locked")
        os.utime(self.new, (1000000000, 1000000000))
        with patch.object(Path, "unlink", side_effect=PermissionError), self.assertRaises(FileExistsError):
            self.updater.apply(True)
        self.assertEqual(self.new.read_bytes(), b"locked")
        self.restart.assert_not_called()

    def test_script_restarts_verified_backup_after_startup_failure(self):
        launch = Mock()
        up.schedule_restart(self.path, self.digest, spawn=launch)
        script = base64.b64decode(launch.call_args.args[0][-1]).decode("utf-16le")
        self.assertEqual(launch.call_args.kwargs["env"]["MWL_OLD_SHA"], sha256(b"old").hexdigest())
        steps = ["[IO.File]::Replace($new, $exe, $bak)", "Invalid installed update",
                 "$proc = Start-Process -FilePath $exe @launch -PassThru",
                 "$proc.WaitForExit(3000)", "$proc.HasExited -and $proc.ExitCode -ne 0",
                 "throw 'Launcher startup failed'", "if (!$stopped) { throw }",
                 "[IO.File]::Replace($bak, $exe, $new)", "[IO.File]::Move($bak, $exe)",
                 "$env:MWL_OLD_SHA", "Start-Process -FilePath $exe @launch"]
        index = 0
        for step in steps:
            index = script.index(step, index) + len(step)

    def test_script_does_not_interpolate_paths(self):
        launch = Mock()
        up.schedule_restart(self.path, self.digest, spawn=launch)
        args, options = launch.call_args.args[0], launch.call_args.kwargs
        self.assertNotIn(str(self.path), base64.b64decode(args[-1]).decode("utf-16le"))
        self.assertEqual(options["env"]["MWL_TARGET"], str(self.path))
        self.assertEqual(options["env"]["MWL_SHA"], self.digest)
        self.assertFalse(options.get("shell"))
