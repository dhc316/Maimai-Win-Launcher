import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from itertools import combinations, product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.config import ConfigManager, DEFAULT_CONFIG
from backend.geometry import (
    DISPLAY_PRESETS, Rect, classify_window_zone, compute_circle_inscribed_4_3, compute_circle_inscribed_square,
    compute_circle_inscribed_wide, compute_zones, fit_rect_into_zone,
    point_in_circle, rect_in_circle, tile_rects_in_zone,
)


MONITOR = {"width": 1080, "height": 1920, "left": 0, "top": 0}


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.zones = compute_zones(DEFAULT_CONFIG, MONITOR)

    def test_rect(self):
        rect = Rect(-5, 10, 40, 20)
        self.assertEqual((rect.right, rect.bottom, rect.area), (35, 30, 800))
        self.assertEqual(rect.offset(5, -10), Rect(0, 0, 40, 20))
        self.assertEqual(Rect.from_dict(rect.to_dict()), rect)

    def test_reference(self):
        rel = self.zones["relative"]
        self.assertEqual(self.zones["scale"], 1.0)
        self.assertEqual(self.zones["logical_screen"], dict(width=1080, height=1920))
        self.assertEqual(rel["canvas"], rel["desktop_full"])
        self.assertEqual(rel["bottom_circle"], DEFAULT_CONFIG["bottom_circle"])
        self.assertEqual(rel, self.zones["absolute"])
        self.assertEqual(rel["top_full"], Rect(0, 0, 1080, 450).to_dict())
        self.assertEqual(rel["dock_bar"], Rect(0, 0, 1080, 56).to_dict())
        self.assertEqual(rel["top"], Rect(0, 56, 1080, 394).to_dict())
        self.assertEqual(rel["desktop_full"], Rect(0, 0, 1080, 1920).to_dict())
        self.assertEqual(rel["circle_4_3"], Rect(121, 1066, 838, 628).to_dict())
        self.assertEqual(rel["circle_square"], Rect(170, 1010, 740, 740).to_dict())
        # The nominal 913x513 example exceeds the effective radius at (83,1123).
        self.assertFalse(rect_in_circle(Rect(83, 1123, 913, 513), 540, 1380, 540, 16))
        self.assertEqual(rel["circle_wide"], Rect(84, 1123, 912, 513).to_dict())
        for name in ("circle_4_3", "circle_square", "circle_wide"):
            rect = Rect.from_dict(rel[name])
            for x, y in product((rect.x, rect.right), (rect.y, rect.bottom)):
                self.assertLessEqual((x - 540) ** 2 + (y - 1380) ** 2, 524 ** 2)
            self.assertEqual(classify_window_zone(rect, self.zones), (name, False))

    def test_portrait_4k(self):
        zones = compute_zones(DEFAULT_CONFIG, dict(width=2160, height=3840))
        self.assertEqual(zones["scale"], 2.0)
        rel = zones["relative"]
        self.assertEqual(rel["bottom_circle"], dict(cx=1080, cy=2760, radius=1080, margin=32))
        for key, expected in {
            "canvas": Rect(0, 0, 2160, 3840),
            "top_full": Rect(0, 0, 2160, 900),
            "dock_bar": Rect(0, 0, 2160, 112),
            "top": Rect(0, 112, 2160, 788),
            "circle_4_3": Rect(242, 2132, 1676, 1256),
            "circle_square": Rect(340, 2020, 1480, 1480),
            "circle_wide": Rect(167, 2246, 1826, 1027),
        }.items():
            self.assertEqual(rel[key], expected.to_dict(), key)
        wide = Rect.from_dict(rel["circle_wide"])
        for x, y in product((wide.x, wide.right), (wide.y, wide.bottom)):
            self.assertLess((x - 1080)**2 + (y - 2760)**2, 1048**2)

    def test_adaptive_canvas(self):
        for w, h, canvas, top_h, dock_h, circle in [
            (1440, 2560, Rect(0, 0, 1440, 2560), 600, 75, (720, 1840, 720, 21)),
            (720, 1280, Rect(0, 0, 720, 1280), 300, 37, (360, 920, 360, 11)),
            (1920, 1080, Rect(656, 0, 608, 1080), 253, 32, (960, 776, 304, 9)),
            (1368, 632, Rect(506, 0, 356, 632), 148, 18, (684, 454, 178, 5)),
            (540, 1000, Rect(0, 20, 540, 960), 225, 28, (270, 710, 270, 8)),
        ]:
            with self.subTest(w=w, h=h):
                zones = compute_zones(DEFAULT_CONFIG, dict(width=w, height=h))
                rel = zones["relative"]
                self.assertEqual(zones["scale"], canvas.width / 1080)
                self.assertEqual(rel["canvas"], canvas.to_dict())
                self.assertLessEqual(abs(canvas.width - canvas.height * 9 / 16), 0.5)
                self.assertEqual(rel["desktop_full"], Rect(0, 0, w, h).to_dict())
                self.assertEqual(rel["top_full"]["height"], top_h)
                self.assertEqual(rel["dock_bar"]["height"], dock_h)
                self.assertEqual(rel["top"]["height"], top_h - dock_h)
                cx, cy, r, margin = circle
                self.assertEqual(rel["bottom_circle"], dict(cx=cx, cy=cy, radius=r, margin=margin))
                self.assertTrue(canvas.x <= cx - r < cx + r <= canvas.right)
                self.assertTrue(canvas.y <= cy - r < cy + r <= canvas.bottom)
                for key in ("top_full", "dock_bar", "top", "circle_4_3", "circle_square", "circle_wide"):
                    rect = Rect.from_dict(rel[key])
                    self.assertTrue(canvas.x <= rect.x < rect.right <= canvas.right)
                    self.assertTrue(canvas.y <= rect.y < rect.bottom <= canvas.bottom)
                    if key.startswith("circle_"):
                        self.assertTrue(rect_in_circle(rect, *circle))

    def test_scaled_tolerance(self):
        for w, h, limit in [(540, 960, 6), (2160, 3840, 24)]:
            zones = compute_zones(DEFAULT_CONFIG, dict(width=w, height=h))
            top = Rect.from_dict(zones["absolute"]["top"])
            self.assertEqual(classify_window_zone(top.offset(0, limit), zones), ("top", False))
            self.assertEqual(classify_window_zone(top.offset(0, limit + 1), zones), ("occluded", True))

    def test_native_resolution_matrix(self):
        # Reference coordinates on a single half, including non-integer 2K scaling.
        cases = [
            ("1080p", 1080, 1920, 450, 56, 1380, 16, Rect(121, 1066, 838, 628),
             Rect(170, 1010, 740, 740), Rect(84, 1123, 912, 513)),
            ("2k", 1440, 2560, 600, 75, 1840, 21, Rect(161, 1421, 1118, 838),
             Rect(226, 1346, 988, 988), Rect(111, 1497, 1218, 685)),
            ("4k", 2160, 3840, 900, 112, 2760, 32, Rect(242, 2132, 1676, 1256),
             Rect(340, 2020, 1480, 1480), Rect(167, 2246, 1826, 1027)),
        ]
        self.assertEqual(len(DISPLAY_PRESETS), 7)
        self.assertIsNone(DISPLAY_PRESETS["auto"][0])
        for resolution, w, h, top, dock, cy, margin, normal, square, wide in cases:
            for players, side, auto in product((1, 2), ("left", "right"), (False, True)):
                dual = players == 2
                width = w * players
                preset = f"{resolution}_{players}p"
                self.assertEqual(DISPLAY_PRESETS[preset][:3], (dual, width, h))
                preset = "auto" if auto else preset
                with self.subTest(resolution=resolution, players=players, preset=preset, side=side):
                    cfg = dict(DEFAULT_CONFIG, display_preset=preset, dual_primary_side=side)
                    zones = compute_zones(cfg, dict(width=width, height=h))
                    self.assertIs(zones["is_dual_screen"], dual)
                    self.assertEqual(zones["display_preset"], preset)
                    self.assertEqual(zones["primary_side"], side)
                    self.assertEqual(zones["stage_logical"], dict(width=1080 * players, height=1920))
                    rel = zones["relative"]
                    self.assertEqual(rel, zones["absolute"])
                    self.assertEqual(rel["stage"], Rect(0, 0, width, h).to_dict())
                    self.assertEqual(rel["desktop_full"], rel["stage"])
                    primary_x = w if dual and side == "right" else 0
                    self.assertEqual(rel["dock_bar"], Rect(primary_x, 0, w, dock).to_dict())
                    self.assertNotIn("secondary_dock_bar", rel)
                    if not dual:
                        self.assertFalse(any(key.startswith("secondary_") for key in rel))
                    for i in range(players):
                        prefix = "secondary_" if i else ""
                        x = w - primary_x if i else primary_x
                        self.assertEqual(rel[prefix + "bottom_circle"],
                                         dict(cx=x + w // 2, cy=cy, radius=w // 2, margin=margin))
                        for key, rect in {
                            "canvas": Rect(0, 0, w, h), "top_full": Rect(0, 0, w, top),
                            "top": Rect(0, 0, w, top) if i else Rect(0, dock, w, top - dock),
                            "circle_square": square,
                            "circle_4_3": normal, "circle_wide": wide,
                        }.items():
                            expected = rect.offset(x, 0)
                            self.assertEqual(rel[prefix + key], expected.to_dict())
                            if key == "top_full" and not i:
                                self.assertEqual(classify_window_zone(expected, zones), ("occluded", True))
                            elif key != "canvas":
                                name = "top" if key == "top_full" else key
                                self.assertEqual(classify_window_zone(expected, zones),
                                                 (prefix + name, False))

    def test_auto_boundaries_and_forced_preset(self):
        for w, h, dual in [(1920, 1080, False), (2560, 1440, False), (1080, 1080, False),
                           (1350, 1000, True), (1351, 1000, False), (2181, 1920, True)]:
            with self.subTest(w=w, h=h):
                zones = compute_zones(DEFAULT_CONFIG, dict(width=w, height=h))
                self.assertIs(zones["is_dual_screen"], dual)
                if not dual:
                    self.assertEqual(zones["relative"]["canvas"], zones["relative"]["stage"])
        for preset, w, h, expected in [
            ("1080p_1p", 2160, 1920, Rect(540, 0, 1080, 1920)),
            ("4k_2p", 1920, 1080, Rect(352, 0, 1216, 1080)),
            ("2k_2p", 2001, 1920, Rect(0, 71, 2000, 1778)),
            ("auto", 2181, 1920, Rect(10, 0, 2160, 1920)),
        ]:
            zones = compute_zones(dict(DEFAULT_CONFIG, display_preset=preset), dict(width=w, height=h))
            rel = zones["relative"]
            self.assertEqual(rel["stage"], expected.to_dict())
            if zones["is_dual_screen"]:
                self.assertEqual(Rect.from_dict(rel["canvas"]).right, rel["secondary_canvas"]["x"])

    def test_secondary_offsets_hidden_hud_and_circle_edge(self):
        zones = compute_zones(dict(DEFAULT_CONFIG, dual_primary_side="right"),
                              dict(width=2160, height=1920, left=-2160, top=80), False)
        absolute = zones["absolute"]
        self.assertEqual(absolute["secondary_top"], absolute["secondary_top_full"])
        for name, rel in zones["relative"].items():
            if name.endswith("bottom_circle"):
                expected = dict(rel, cx=rel["cx"] - 2160, cy=rel["cy"] + 80)
            else:
                expected = Rect.from_dict(rel).offset(-2160, 80).to_dict()
            self.assertEqual(absolute[name], expected)
        self.assertEqual(classify_window_zone(Rect(-1090, 100, 10, 50), zones), ("secondary_top", False))
        # Inside the real circle but outside the primary half-margin.
        edge = Rect(-1620 + 470, 1460 - 32, 68, 64)
        self.assertEqual(classify_window_zone(edge, zones), ("secondary_circle_square", False))
        self.assertEqual(classify_window_zone(edge.offset(2, 0), zones), ("occluded", True))
        self.assertEqual(classify_window_zone(Rect(-1250, 1400, 300, 100), zones), ("occluded", True))

    def test_circle_4_3(self):
        self.assertEqual(compute_circle_inscribed_4_3(540, 1380, 540), Rect(121, 1066, 838, 628))
        for r in range(2, 601):
            rect = compute_circle_inscribed_4_3(-100, 200, r + 7, margin=7)
            self.assertEqual((rect.width % 2, rect.height % 2), (0, 0))
            self.assertEqual((rect.x + rect.right, rect.y + rect.bottom), (-200, 400))
            self.assertTrue(rect_in_circle(rect, -100, 200, r))
        with self.assertRaises(ValueError):
            compute_circle_inscribed_4_3(0, 0, 17)

    def test_circle_edges(self):
        self.assertTrue(point_in_circle(3, 4, 0, 0, 5))
        self.assertFalse(point_in_circle(3, 4.01, 0, 0, 5))
        for radius in range(100, 601):
            for compute in (compute_circle_inscribed_square, compute_circle_inscribed_wide):
                rect = compute(-100, 200, radius)
                self.assertTrue(rect_in_circle(rect, -100, 200, radius, 16))

    def test_offsets(self):
        for dx, dy, factor in [(1920, 0, 1), (-1080, -450, 1), (-2160, 50, 2), (0, 0, 2)]:
            monitor = dict(width=1080 * factor, height=1920 * factor)
            zones = compute_zones(DEFAULT_CONFIG, dict(monitor, left=dx, top=dy))
            self.assertEqual(zones["relative"], compute_zones(DEFAULT_CONFIG, monitor)["relative"])
            for key, data in zones["relative"].items():
                if key == "bottom_circle":
                    expected = dict(data, cx=540 * factor + dx, cy=1380 * factor + dy)
                else:
                    expected = Rect.from_dict(data).offset(dx, dy).to_dict()
                self.assertEqual(zones["absolute"][key], expected)
            for key in ("top", "circle_4_3", "circle_square", "circle_wide"):
                rect = Rect.from_dict(zones["absolute"][key])
                self.assertEqual(classify_window_zone(rect, zones), (key, False))

    def test_hidden_and_clamped(self):
        hidden = compute_zones(DEFAULT_CONFIG, MONITOR, False)["relative"]
        self.assertEqual(hidden["top"], hidden["top_full"])
        config = deepcopy(DEFAULT_CONFIG)
        config["top_zone"].update(x=-20, y=300)
        for w, h in [(800, 500), (400, 300), (40, 30)]:
            rel = compute_zones(config, dict(MONITOR, width=w, height=h))["relative"]
            self.assertEqual(rel["top_full"]["x"], rel["canvas"]["x"])
            self.assertEqual(rel["top_full"]["y"], round(300 * (rel["canvas"]["width"] / 1080)))
            self.assertEqual(rel["desktop_full"], Rect(0, 0, w, h).to_dict())
            for name in ("dock_bar", "top_full", "top"):
                r = Rect.from_dict(rel[name])
                self.assertTrue(0 <= r.x < r.right <= w)
                self.assertTrue(0 <= r.y < r.bottom <= h)

    def test_dock_occludes_primary_only_while_visible(self):
        monitor = dict(MONITOR, left=-2160, width=2160, top=80)
        for visible in (True, False):
            zones = compute_zones(DEFAULT_CONFIG, monitor, visible)
            areas = zones["absolute"]
            self.assertEqual(areas["secondary_top"], areas["secondary_top_full"])
            bar = Rect.from_dict(areas["dock_bar"])
            self.assertEqual(classify_window_zone(bar, zones),
                             ("occluded", True) if visible else ("top", False))
            self.assertEqual(classify_window_zone(Rect.from_dict(areas["secondary_top"]), zones),
                             ("secondary_top", False))

    def test_classification(self):
        cases = [
            (Rect(20, 65, 800, 350), "top"),
            (Rect(-12, -12, 1104, 474), "occluded"),
            (Rect(-12, 44, 1104, 418), "top"),
            (Rect(0, 13, 500, 450), "occluded"),
            (Rect(0, 500, 500, 200), "occluded"),
            (Rect(0, 1600, 400, 320), "occluded"),
            (Rect(340, 1180, 400, 400), "circle_square"),
            (Rect(340, 1280, 230, 200), "circle_square"),
            (Rect(340, 1280, 231, 200), "circle_4_3"),
            (Rect(340, 1280, 310, 200), "circle_4_3"),
            (Rect(340, 1280, 311, 200), "circle_wide"),
            (Rect(340, 1280, 400, 200), "circle_wide"),
            # The far corner crosses the 532px classification radius by one pixel step.
            (Rect(1007, 1348, 64, 64), "circle_square"),
            (Rect(1007, 1348, 64, 65), "occluded"),
            (Rect(440, 850, 200, 300), "occluded"),
            (Rect(0, 0, 1080, 1920), "occluded"),
        ]
        for rect, expected in cases:
            with self.subTest(rect=rect):
                self.assertEqual(classify_window_zone(rect, self.zones),
                                 (expected, expected == "occluded"))

    def test_fit(self):
        zone = Rect(-100, 56, 1080, 394)
        inside = Rect(10, 100, 400, 200)
        self.assertEqual(fit_rect_into_zone(inside, zone), inside)
        self.assertEqual(fit_rect_into_zone(Rect(900, 350, 300, 200), zone),
                         Rect(680, 250, 300, 200))
        self.assertEqual(fit_rect_into_zone(Rect(0, 500, 300, 200), zone),
                         Rect(290, 153, 300, 200))
        self.assertEqual(fit_rect_into_zone(Rect(0, 0, 1920, 1080), zone), zone)
        self.assertEqual(fit_rect_into_zone(Rect(0, 80, 1, 1), zone),
                         Rect(0, 80, 240, 160))
        tiny = Rect(1, 2, 20, 30)
        self.assertEqual(fit_rect_into_zone(inside, tiny), tiny)

    def test_split(self):
        zone = Rect(20, 10, 1080, 394)
        self.assertEqual(tile_rects_in_zone(0, zone), [])
        self.assertEqual(tile_rects_in_zone(1, zone), [zone])
        self.assertEqual(tile_rects_in_zone(2, zone),
                         [Rect(20, 10, 537, 394), Rect(563, 10, 537, 394)])
        self.assertEqual(tile_rects_in_zone(2, Rect(0, 0, 50, 100)),
                         [Rect(0, 0, 50, 47), Rect(0, 53, 50, 47)])

    def test_grid(self):
        for z in (Rect(-42, 50, 741, 741), Rect(0, 0, 1080, 394), Rect(1, 1, 3, 5)):
            for n in range(3, min(z.area, 25) + 1):
                tiles = tile_rects_in_zone(n, z)
                self.assertEqual(len(tiles), n)
                for t in tiles:
                    self.assertTrue(z.x <= t.x < t.right <= z.right)
                    self.assertTrue(z.y <= t.y < t.bottom <= z.bottom)
                for a, b in combinations(tiles, 2):
                    self.assertTrue(a.right <= b.x or b.right <= a.x
                                    or a.bottom <= b.y or b.bottom <= a.y)
        with self.assertRaises(ValueError):
            tile_rects_in_zone(5, Rect(0, 0, 2, 2))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.json"
        self.manager = ConfigManager(self.path)

    def test_legacy_game_migration_and_intentional_empty_library(self):
        legacy = dict(exe_path="start.cmd", args="-cab", working_dir="game")
        for extra in ({}, {"games": []}):
            self.path.write_text(json.dumps(dict(sinmai=legacy, **extra)), encoding="utf-8")
            expected = dict(DEFAULT_CONFIG["games"][0], path="start.cmd", args="-cab",
                            working_dir="game")
            self.assertEqual(self.manager.get_games(), [expected])
            self.assertEqual(json.loads(self.path.read_bytes())["games"], [expected])
            self.assertEqual(self.manager.remove_game("sinmai_default"), [])
            self.assertEqual(ConfigManager(self.path).get_games(), [])
            self.assertEqual(self.manager.reset()["games"], [])
            self.assertEqual(self.manager.reset(False), DEFAULT_CONFIG)

    def test_game_crud_watch_defaults_and_reset(self):
        item = self.manager.add_game({"name": "Test", "path": "bin/Test.EXE"})[-1]
        key = item["id"]
        self.assertTrue(key)
        self.assertEqual(item, dict(id=key, name="Test", path="bin/Test.EXE", tag="GAME",
                                    subtitle="", args="", working_dir="", cover_path="",
                                    watch_process="Test.EXE", accent="#38bdf8", run_as_admin=False))
        update = self.manager.update_game
        self.assertEqual(update(key, {"path": "new.exe"})[-1]["watch_process"], "new.exe")
        self.assertEqual(update(key, {"path": "start.cmd"})[-1]["watch_process"], "")
        games = update(key, {"path": "loader.exe", "watch_process": "child.exe"})
        self.assertEqual(games[-1]["watch_process"], "child.exe")
        self.assertEqual(self.manager.reset()["games"], games)
        self.assertEqual(self.manager.remove_game(key), DEFAULT_CONFIG["games"])
        with self.assertRaises(KeyError):
            update(key, {})
        with self.assertRaises(KeyError):
            self.manager.remove_game(key)

    def test_game_validation_and_atomicity(self):
        original = self.manager.get_games()
        for games in ({}, [None], [{}], original * 2, [dict(original[0], id=" ")],
                      [dict(original[0], name="")], [dict(original[0], watch_process=0)]):
            with self.subTest(games=games), self.assertRaises(ValueError):
                self.manager.update({"games": games})
        for bad in ({"name": " "}, {"id": "x"}, {"args": []}, {"path": None}):
            with self.assertRaises(ValueError):
                self.manager.update_game("sinmai_default", bad)
        with patch("backend.config.os.replace", side_effect=OSError), self.assertRaises(OSError):
            self.manager.add_game(dict(name="Game", path="g.exe"))
        self.assertEqual(self.manager.get_games(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_concurrent_game_additions(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.manager.add_game, [dict(name=str(i), path="g.exe") for i in range(8)]))
        games = self.manager.get_games()[1:]
        self.assertEqual(len({g["id"] for g in games}), 8)
        self.assertCountEqual([g["name"] for g in games], map(str, range(8)))

    def test_v2_defaults_and_v1_merge(self):
        config = self.manager.load()
        self.assertEqual(config["default_target_zone"], "circle_4_3")
        self.assertEqual(config["work_area_zone"], "circle_4_3")
        self.assertIs(config["hide_native_taskbar"], True)
        self.assertEqual(config["appearance"], {
            "theme": "sky_light", "wallpaper_path": "", "center_logo": "prism_star",
            "wallpaper_opacity": 0.4, "show_top_clock": True,
        })
        self.assertEqual(config["shortcuts"], [])
        self.assertEqual([app["id"] for app in config["desktop_apps"]],
                         ["explorer", "powershell", "notepad", "taskmgr", "osk", "settings"])
        self.assertEqual(config["desktop_apps"][-1]["path"], "ms-settings:")
        legacy = {"default_target_zone": "top", "shortcuts": [
            {"id": "explorer", "name": "Explorer", "path": "explorer.exe"},
        ]}
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        self.assertEqual(self.manager.load(), {**config, **legacy})

    def test_v2_validation(self):
        for zone in ("top", "circle_4_3", "circle_square", "circle_wide"):
            self.manager.update({"default_target_zone": zone, "work_area_zone": zone})
        for theme in ("sky_light", "sakura_light", "mint_light", "mist_gray"):
            self.manager.update({"appearance": {"theme": theme}})
        for opacity in (0.0, 1.0):
            self.manager.update({"appearance": {"wallpaper_opacity": opacity}})
        before = self.manager.update({"hide_native_taskbar": False,
                                      "appearance": {"show_top_clock": False}})
        for invalid in (
            {"work_area_zone": "desktop_full"}, {"default_target_zone": "top_full"},
            {"hide_native_taskbar": 1}, {"appearance": {"show_top_clock": "false"}},
            {"appearance": {"theme": "unknown"}}, {"appearance": {"wallpaper_path": None}},
            {"appearance": {"wallpaper_opacity": -0.01}},
            {"appearance": {"wallpaper_opacity": 1.01}},
            {"appearance": {"wallpaper_opacity": True}},
            {"appearance": {"wallpaper_opacity": "0.4"}},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.manager.update(invalid)
        self.assertEqual(self.manager.load(), before)

    def test_desktop_app_crud(self):
        original = self.manager.get_desktop_apps()
        apps = self.manager.add_desktop_app({"name": "Tool", "path": "tool.exe"})
        app_id = apps[-1]["id"]
        self.assertTrue(app_id)
        self.assertEqual(apps[-1], {
            "id": app_id, "name": "Tool", "path": "tool.exe", "args": "",
            "working_dir": "", "icon": "app", "color": "#0ea5e9",
            "icon_path": "", "run_as_admin": False,
        })
        updated = self.manager.update_desktop_app(app_id, {"name": "Test", "args": "-v"})
        self.assertEqual(updated[-1], dict(apps[-1], name="Test", args="-v"))
        self.assertEqual(ConfigManager(self.path).get_desktop_apps(), updated)
        self.assertEqual(self.manager.remove_desktop_app(app_id), original)
        self.assertEqual(self.manager.get_desktop_apps(), original)
        with self.assertRaises(KeyError):
            self.manager.update_desktop_app(app_id, {"name": "Gone"})
        with self.assertRaises(KeyError):
            self.manager.remove_desktop_app(app_id)

    def test_desktop_app_validation_and_atomicity(self):
        before = self.manager.get_desktop_apps()
        for invalid in ({"name": " "}, {"path": ""}, {"name": None}, {"id": "powershell"}):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    self.manager.add_desktop_app({"name": "App", "path": "app.exe", **invalid})
                with self.assertRaises(ValueError):
                    self.manager.update_desktop_app("explorer", invalid)
        with patch("backend.config.os.replace", side_effect=OSError), self.assertRaises(OSError):
            self.manager.remove_desktop_app("explorer")
        self.assertEqual(self.manager.get_desktop_apps(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_concurrent_desktop_apps(self):
        self.manager.update({"desktop_apps": []})
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.manager.add_desktop_app,
                          [{"name": str(i), "path": "tool.exe"} for i in range(8)]))
        apps = self.manager.get_desktop_apps()
        self.assertEqual(len({item["id"] for item in apps}), 8)
        self.assertCountEqual([item["name"] for item in apps], [str(i) for i in range(8)])

    def test_load_merge_and_recover(self):
        self.assertEqual(self.manager.load(), DEFAULT_CONFIG)
        self.assertIn("记事本", self.path.read_text(encoding="utf-8"))
        self.path.write_text('{"top_zone":{"x":5}}', encoding="utf-8")
        self.assertEqual(self.manager.load()["top_zone"], dict(DEFAULT_CONFIG["top_zone"], x=5))
        self.path.write_bytes(b"{broken")
        self.assertEqual(self.manager.load(), DEFAULT_CONFIG)
        self.assertEqual(next(self.path.parent.glob("*.bak")).read_bytes(), b"{broken")
        self.assertEqual(json.loads(self.path.read_bytes()), DEFAULT_CONFIG)

    def test_validation_and_atomicity(self):
        before = self.manager.update({"mode": "paused", "dock_bar": {"height": 36}})
        for invalid in (
            {"mode": "other"}, {"default_target_zone": "other"}, {"top_zone": None},
            {"top_zone": {"width": 0}}, {"screen": {"height": -1}},
            {"dock_bar": {"height": 35}}, {"dock_bar": {"height": 371}},
            {"bottom_circle": {"radius": 99}}, {"bottom_circle": {"margin": -1}},
            {"bottom_circle": {"margin": 480}}, {"bottom_circle": {"cx": True}},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.manager.update(invalid)
        with patch("backend.config.os.replace", side_effect=OSError), self.assertRaises(OSError):
            self.manager.update({"mode": "play"})
        self.assertEqual(self.manager.load(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_shortcuts_and_reset(self):
        self.manager.update({"sinmai": {"exe_path": "X.exe"}, "mode": "play",
                             "appearance": {"wallpaper_path": "a.png", "theme": "mint_light"}})
        apps = self.manager.add_desktop_app({"id": "custom", "name": "App", "path": "app.exe"})
        self.assertEqual(apps[-1]["id"], "custom")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.manager.add_shortcut,
                          [{"name": str(i), "path": "tool.exe"} for i in range(6)]))
        reset = self.manager.reset()
        self.assertEqual(reset["mode"], "debug")
        self.assertEqual(reset["sinmai"]["exe_path"], "X.exe")
        self.assertEqual(len(reset["shortcuts"]), 6)
        self.assertEqual(reset["desktop_apps"], apps)
        self.assertEqual(reset["appearance"], dict(DEFAULT_CONFIG["appearance"], wallpaper_path="a.png"))
        self.assertEqual(self.manager.remove_shortcut(reset["shortcuts"][-1]["id"]),
                         reset["shortcuts"][:-1])
        self.assertEqual(self.manager.reset(False), DEFAULT_CONFIG)
