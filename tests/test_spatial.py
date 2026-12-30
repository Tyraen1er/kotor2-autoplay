"""Spatial regression tests. Static assets and simulated inputs only."""
from pathlib import Path
import math
import tempfile
import unittest
from unittest.mock import patch, Mock

from tests import isolated_runtime  # noqa: F401
from PIL import Image
from shapely import LineString, Point, box, union_all
from core import objectives
from core.paths import KOTOR2_DIR
from driver import kotor2_driver as drv, _macros_nav as nav
from driver import _telemetry as telemetry
from driver.camera import Camera, CameraUnavailable, delta
from driver.walkmesh import RouteBlocked, Surface

HUD = dict(module="001ebo", fresh=True, leader_valid=True, ingame=True, paused=True, pause_mask=2,
           x=1., y=2., combat=False, hud_visible=True, tick=300, dlg_active=False, hp=40, max_hp=40)


class TestWalkmesh(unittest.TestCase):
    def setUp(self):
        self.floor = union_all([box(0, 0, 3, 10), box(2, 0, 10, 3)])
        self.surface = Surface(self.floor)

    def test_no_corner_cut_and_endpoint_near_wall(self):
        start, end = (1.5, 9.9), (9.94, 1.5)
        self.assertFalse(self.surface.visible(start, end))
        route, margin = self.surface.plan(start, end)
        self.assertGreaterEqual(margin, .32)
        self.assertTrue(self.floor.covers(LineString([start, *route])))
        self.assertLess(math.dist(route[-1], end), 2.2)
        self.assertNotEqual(route[-1], end)

    def test_disconnected_does_not_fall_back_to_direct(self):
        mesh = Surface(union_all([box(0, 0, 3, 3), box(4, 0, 9, 3)]))
        with self.assertRaises(RouteBlocked):
            mesh.plan((1., 1.), (7., 1.))
        with self.assertRaises(RouteBlocked):
            mesh.plan((2.8, 1.), (4.2, 1.))

    def test_objective_on_other_side_of_wall(self):
        from types import SimpleNamespace
        area = SimpleNamespace(module="001ebo", surface=Surface(union_all([box(0,0,2,3),box(2.5,0,5,3)])),
                               pois=[dict(x=2.8, y=2., kind="terminal", tag="one", poi_key="key")])
        obj = dict(kind="ATTEINDRE", target="terminal:one", module="001ebo", success="test")
        poi = objectives.exact_poi(obj, HUD, area)
        self.assertTrue(poi["behind_wall"])
        self.assertIsNone(objectives.assess(obj, {}, HUD, "HUD_INGAME", poi, "", []))
        self.assertEqual(objectives.pilot_action(obj, HUD, "HUD_INGAME", poi, [])["gesture"], "navigate")


class TestCameraTelemetry(unittest.TestCase):
    raw = (b"tick=1000\ntelemetry_version=5\ningame=1\nleader_valid=1\ntarget_valid=0\n"
           b"leader_x_mm=300\nleader_y_mm=900\nleader_z_mm=0\nleader_ox_milli=1000\nleader_oy_milli=0\n"
           b"leader_hp=35\nleader_hp_max=40\nleader_fp=0\nleader_fp_max=0\n"
           b"paused=0\npause_mask=0\nsolo=0\nhud_visible=1\ngui_panels=2\nmodule=001EBO\n"
           b"combat=0\nunpaused_samples=29\ndlg_active=0\ncamera_valid=1\n"
           b"camera_yaw_mrad=-1571\nsnapshot_tick=1000\n")

    def test_native_snapshot_distinct_from_leader_and_never_reused(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/"game_state.txt"
            facade = SimpleNamespace(GAME_STATE_FILE=path, _tick_ms=lambda: 1200)
            with patch.object(telemetry, "_facade", return_value=facade):
                path.write_bytes(self.raw)
                state = telemetry.read_game_state()
                self.assertAlmostEqual(state["camera_yaw_deg"], -90.)
                self.assertEqual(state["yaw_deg"], 0.)
                self.assertEqual(state["unpaused_samples"], 29)
                facade._tick_ms = lambda: 1820
                self.assertIsNone(telemetry.read_game_state()["camera_yaw_deg"])
                facade._tick_ms = lambda: 1250
                path.write_bytes(self.raw.replace(b"camera_valid=1\ncamera_yaw_mrad=-1571",
                                                  b"camera_valid=0").replace(b"paused=0\npause_mask=0",
                                                                            b"paused=1\npause_mask=2"))
                paused = telemetry.read_game_state()
                self.assertTrue(paused["paused"])
                self.assertIsNone(paused["camera_yaw_deg"])
                path.write_bytes(self.raw.replace(b"combat=0", b"combat=1"))
                self.assertIsNone(telemetry.read_game_state()["camera_yaw_deg"])

    def test_integrity(self):
        self.assertTrue(telemetry._snapshot_fields(
            b"tick=600\ntelemetry_version=5\ningame=0\nleader_valid=0\ntarget_valid=0\ncamera_valid=0\nsnapshot_tick=600\n"))
        for old, new in ((b"camera_valid=1\n", b""), (b"camera_valid=1", b"camera_valid=0"),
                         (b"camera_yaw_mrad=-1571\n", b""), (b"-1571", b"3143"), (b"-1571", b"2.4"),
                         (b"snapshot_tick=1000", b"snapshot_tick=999"), (b"pause_mask=0", b"pause_mask=4"),
                         (b"telemetry_version=5", b"telemetry_version=4")):
            self.assertFalse(telemetry._snapshot_fields(self.raw.replace(old, new)), old)


class TestCamera(unittest.TestCase):
    def setUp(self):
        self.drv = Mock()
        self.drv.is_stop_requested.return_value = False
        self.drv.find_kotor2_window.return_value = {"foreground": True}
        self.gs = dict(HUD, camera_yaw_deg=169., paused=False, pause_mask=0, telemetry_version="5")
        def read():
            self.gs["tick"] += 1
            return dict(self.gs)
        def rotate(key, hold, **kw):
            self.assertIn(key, ("a", "d"))
            self.gs["camera_yaw_deg"] = delta(self.gs["camera_yaw_deg"] + (1 if key=="a" else -1)*hold*155, 0)
        self.drv.read_game_state.side_effect = read
        self.drv.do_press.side_effect = rotate
        self.drv.interruptible_sleep.return_value = True
        self.drv.do_capture.return_value = Image.new("RGB", (512, 384))
        self.drv.detect_ui_mode.return_value = "HUD_INGAME"
        self.drv.locate_popup_ok_1024.return_value = None
        self.camera = Camera(self.drv)

    def test_sweep_wraps_and_restores(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)/"test.png"
            headings = self.camera.panorama(out)
            self.assertEqual(len(set(headings)), 8)
            for i, yaw in enumerate(headings):
                self.assertAlmostEqual(delta(yaw, 169+45*i), 0.)
            self.assertAlmostEqual(self.gs["camera_yaw_deg"], 169.)
            with Image.open(out) as sheet:
                self.assertEqual(sheet.size, (1024, 448))
            self.assertEqual(self.drv.do_capture.call_count, 8)
            self.assertEqual(self.drv.do_press.call_count, 8)

    def test_panorama_with_keyboard_ramp_and_reversed_bindings(self):
        for reversed_keys in (False, True):
            for rate in (130, 155, 200, 300):
                with self.subTest(rate=rate, reversed_keys=reversed_keys), tempfile.TemporaryDirectory() as td:
                    self.gs["camera_yaw_deg"] = 169.
                    def turn(key, hold, **kwargs):
                        peak = min(500 * hold, rate)
                        amount = peak ** 2 / 800 + max(0., hold - peak / 500) * rate
                        sign = 1 if (key == "a") != reversed_keys else -1
                        self.gs["camera_yaw_deg"] = round(delta(self.gs["camera_yaw_deg"] + sign * amount, 0), 1)
                    self.drv.do_press.side_effect = turn
                    camera = Camera(self.drv)
                    headings = camera.panorama(Path(td)/"test.png")
                    self.assertEqual(len(headings), 8)
                    for i, yaw in enumerate(headings):
                        self.assertLessEqual(abs(delta(yaw, 169 + 45 * i)), 4.)
                    self.assertLessEqual(abs(delta(self.gs["camera_yaw_deg"], 169)), 4.)
                    self.assertLessEqual(len(camera.log), 12)

    def test_opposite_turn_and_absolute(self):
        self.assertAlmostEqual(self.camera.rotate(-2), 79.)
        self.assertAlmostEqual(self.camera.face(159.), 159.)
        with self.assertRaises(ValueError):
            self.camera.rotate(9)

    def test_no_guessing_from_leader_or_on_invalid_hud(self):
        for change in (dict(camera_yaw_deg=None, yaw_deg=80.), dict(fresh=False), dict(combat=True),
                       dict(paused=False, pause_mask=4), dict(telemetry_version="4"), dict(dlg_active=True), dict(hud_visible=False),
                       dict(menu=dict(screen_id="equipment")), dict(_popup_ok=True)):
            self.gs = dict(HUD, camera_yaw_deg=45., paused=False, pause_mask=0, telemetry_version="5")
            self.gs.update(change)
            with self.assertRaises(CameraUnavailable):
                self.camera.rotate(1)
        self.drv.do_press.assert_not_called()

    def test_stop_aborts_without_recapture_or_restore(self):
        def stop(*args, **kwargs):
            self.drv.is_stop_requested.return_value = True
        self.drv.do_press.side_effect = stop
        with self.assertRaisesRegex(CameraUnavailable, "STOPPED_BY_USER"):
            self.camera.panorama(Path("never.png"))
        self.drv.do_press.assert_called_once()
        self.drv.do_capture.assert_called_once()

    def test_lift_manual_pause_once_and_restore_even_when_camera_missing(self):
        for initial in (45., None):
            self.gs.update(paused=True, pause_mask=2, camera_yaw_deg=None)
            def pause(state, desired, *args):
                self.gs.update(paused=desired, pause_mask=2 if desired else 0,
                               camera_yaw_deg=None if desired else initial)
                return dict(self.gs)
            self.drv._set_pause.side_effect = pause
            self.drv.reset_mock()
            if initial is None:
                with self.assertRaisesRegex(CameraUnavailable, "CAMERA_UNAVAILABLE"):
                    self.camera.rotate(1)
                self.drv.do_press.assert_not_called()
            else:
                self.assertAlmostEqual(self.camera.rotate(2), 135.)
            self.assertTrue(self.gs["paused"])
            self.assertEqual([call.args[1] for call in self.drv._set_pause.call_args_list], [False, True])

    def test_do_not_lift_a_pause_on_v4_or_popup(self):
        for version in ("4", "5"):
            self.gs.update(paused=True, pause_mask=2, telemetry_version=version, camera_yaw_deg=None)
            self.drv.locate_popup_ok_1024.return_value = (42, 42) if version == "5" else None
            with self.assertRaises(CameraUnavailable):
                self.camera.rotate(1)
        self.drv._set_pause.assert_not_called()

    def test_focus_lost_no_press(self):
        self.drv.find_kotor2_window.return_value = {"foreground": False}
        with self.assertRaisesRegex(CameraUnavailable, "FOCUS"):
            self.camera.rotate(1)
        self.drv.do_press.assert_not_called()


@unittest.skipUnless((KOTOR2_DIR / "Modules/001ebo.rim").is_file(), "Local installation required")
class TestPrologue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = drv.sector_map.extract_from_installation("001ebo", map_out=None)
        cls.merged = drv.sector_map.extract_from_installation("001ebo", save_path="auto", map_out=None)

    def test_same_canonical_id_from_template_tag_and_save(self):
        for area in (self.raw, self.merged):
            for target in ("terminal:comppnl002", "terminal:comcon", "container:comcon",
                           "001ebo:terminal:comppnl002@56.0,62.5", "001ebo:container:comcon@56.0,62.5"):
                poi = objectives.exact_poi(dict(target=target,module="001ebo"), HUD, area)
                self.assertEqual(poi["conversation"], "comcon")
                self.assertEqual(area.resolve_target(target)["poi_key"], "001ebo:terminal:comcon@56.0,62.5")
            with self.assertRaises(ValueError):
                area.resolve_target("001ebo:terminal:comppnl002@56.0,62.5",
                                    exclude_keys=["001ebo:terminal:comcon@56.0,62.5"])

    def test_static_paths_avoid_both_walls(self):
        for pos in [(53.39,72.026), (48.892,67.197), (53.642,78.933)]:
            path = self.raw.plan_path(pos,(56.,62.53))
            route = LineString([pos,*path])
            self.assertEqual(self.raw.planner, "wok")
            self.assertTrue(self.raw.surface.floor.covers(route))
            self.assertGreater(route.distance(self.raw.surface.floor.boundary), .30)
            self.assertFalse(self.raw.surface.visible(pos, (56.,62.53)))

    def test_simulated_motion_from_prologue(self):
        for pos, angle in [((53.39,72.026),-88.9), ((48.892,67.197),-162.1), ((53.642,78.933),-103.8)]:
            for camera in (False, True):
                for acceleration in (False, True):
                    for speed in (4.5, 6.):
                        for rate in (130., 160., 200.):
                            with self.subTest(pos=pos, camera=camera, acceleration=acceleration, speed=speed, rate=rate):
                                self.simulate(pos, angle, camera, acceleration, speed, rate)

    def simulate(self, start, heading, camera, acceleration, speed, rate):
        surface = self.raw.surface
        clock = 0.
        gs = dict(HUD, x=start[0], y=start[1], yaw_deg=heading, camera_yaw_deg=None,
                  telemetry_version="5" if camera else "4")

        def press(key,hold,**kw):
            nonlocal heading, clock
            clock += hold+.14
            if key in ("a","d"):
                # Optional ramp model using Keyboard Camera Acceleration/Deceleration
                # (500 / 2000 deg/s² on the test PC). This is not a game replay.
                peak = min(500 * hold, rate) if acceleration else 0
                rotation = peak**2 / 1000 + peak**2 / 4000 + max(0., hold - peak / 500) * rate
                heading += (1 if key=="a" else -1) * rotation
                if camera:
                    gs["camera_yaw_deg"] = heading
            elif key in ("w","s"):
                if key=="w":
                    gs["yaw_deg"] = heading
                distance = speed * hold * (1 if key=="w" else -1)
                dx,dy = math.cos(math.radians(heading)),math.sin(math.radians(heading))
                for _ in range(10):
                    point = (gs["x"]+distance*.1*dx, gs["y"]+distance*.1*dy)
                    if not surface.floor.covers(Point(point)):
                        break
                    gs.update(x=point[0],y=point[1])
            gs["tick"]+=1
            if kw.get("on_sample"):
                kw["on_sample"](gs,key,hold)
            return dict(gs)

        def pause(state,value,*args):
            gs.update(paused=value, pause_mask=2 if value else 0,
                      camera_yaw_deg=heading if camera and not value else None)
            return dict(gs)

        with (patch.object(drv.sector_map.AreaSectorMap,"load",return_value=self.raw),
              patch.object(drv,"read_game_state",side_effect=lambda: dict(gs)),
              patch.object(drv,"mark_all_logs"), patch.object(drv,"do_click",side_effect=AssertionError),
              patch.object(drv,"diff_all_logs",return_value={"combat_log":"","feedback_log":""}),
              patch.object(nav,"_resolve_client_size",return_value=(1024,768)),
              patch.object(nav,"is_stop_requested",return_value=False),
              patch.object(nav,"_motion_key",side_effect=press), patch.object(drv,"_set_pause",side_effect=pause),
              patch.object(nav.time,"monotonic",side_effect=lambda:clock)):
            out = drv.navigate_to(target="terminal:comppnl002",map_path=Path(__file__))
        self.assertEqual(out["stop_reason"],"ARRIVED")
        self.assertEqual(out["planner"],"wok")
        self.assertTrue(gs["paused"])
        self.assertGreater(len(out["trace"]), 3)
        self.assertLessEqual(math.dist(out["end_pos"],(56.,62.53)),2.2)
