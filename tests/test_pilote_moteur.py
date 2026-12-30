"""Tests unitaires dédiés au périmètre Pilote-Moteur (DPI/multi-écran, macros UI, façade, prepare_save, sector_map)."""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


from tests import isolated_runtime  # noqa: F401


class TestPiloteMoteur(unittest.TestCase):
    def test_facade_unified_identity_and_reexports(self) -> None:
        """`driver.kotor2_driver` et `kotor2_driver` pointent sur le meme objet module et re-exportent l'API publique."""
        import driver.kotor2_driver as drv_pkg
        import kotor2_driver as drv_top

        self.assertIs(drv_pkg, drv_top)
        for symbol in (
            "SCANCODES",
            "EQUIP_SLOTS_1024",
            "CROP_REGIONS_1024",
            "send_key",
            "send_click",
            "_move_cursor_abs",
            "release_all_inputs",
            "find_kotor2_window",
            "focus_kotor2",
            "capture_client",
            "crop_image_region",
            "detect_ui_mode",
            "screen_change",
            "scan_list_titles",
            "probe_key",
            "read_game_state",
            "format_game_state_digest",
            "smart_step",
            "heartbeat",
            "navigate_to",
            "advance_and_scan",
            "run_combat_rounds",
            "run_ui_macro",
            "scale_coords_1024",
        ):
            self.assertTrue(hasattr(drv_pkg, symbol), f"Symbole manquant sur la facade : {symbol}")

    def test_move_cursor_abs_multiscreen_virtualdesk(self) -> None:
        """_move_cursor_abs normalise sur le bureau virtuel multi-ecran (2e ecran 4K & coordonnees negatives)."""
        import driver.kotor2_driver as drv

        sent_inputs: list[tuple[int, int, int]] = []
        cursor_pos: list[tuple[int, int]] = []

        class FakeUser32:
            def __init__(self, vx: int, vy: int, vw: int, vh: int) -> None:
                self._metrics = {
                    drv.SM_XVIRTUALSCREEN: vx,
                    drv.SM_YVIRTUALSCREEN: vy,
                    drv.SM_CXVIRTUALSCREEN: vw,
                    drv.SM_CYVIRTUALSCREEN: vh,
                }

            def GetSystemMetrics(self, idx: int) -> int:
                return self._metrics.get(idx, 0)

            def SetCursorPos(self, x: int, y: int) -> int:
                cursor_pos.append((x, y))
                return 1

            def SendInput(self, n: int, inp_ptr: object, _size: int) -> int:
                self.assert_n = n
                inp = ctypes.cast(inp_ptr, ctypes.POINTER(drv.INPUT)).contents
                mi = inp.union.mi
                sent_inputs.append((mi.dx, mi.dy, mi.dwFlags))
                return n

        # Cas 1 : 2 ecrans 4K cote a cote (0..7680 x 2160), clic sur le 2e ecran a x=4800, y=1080
        fake_u32 = FakeUser32(vx=0, vy=0, vw=7680, vh=2160)
        with mock.patch.object(drv, "user32", fake_u32):
            drv._move_cursor_abs(4800, 1080)

        self.assertEqual(cursor_pos[-1], (4800, 1080))
        dx, dy, flags = sent_inputs[-1]
        self.assertTrue(flags & drv.MOUSEEVENTF_VIRTUALDESK)
        self.assertTrue(flags & drv.MOUSEEVENTF_ABSOLUTE)
        self.assertTrue(flags & drv.MOUSEEVENTF_MOVE)
        self.assertEqual(dx, int(4800 * 65535 / 7679))
        self.assertEqual(dy, int(1080 * 65535 / 2159))
        self.assertGreater(dx, 32768)

        # Cas 2 : ecran secondaire a gauche (vx=-1920, vw=5760), clic a x=-960
        fake_u32_left = FakeUser32(vx=-1920, vy=0, vw=5760, vh=1080)
        with mock.patch.object(drv, "user32", fake_u32_left):
            drv._move_cursor_abs(-960, 540)

        dx2, dy2, _ = sent_inputs[-1]
        self.assertEqual(dx2, int((-960 - (-1920)) * 65535 / 5759))
        self.assertEqual(dy2, int(540 * 65535 / 1079))

    def test_scale_coords_1024(self) -> None:
        """scale_coords_1024 gere 1024x768, 1280x720 (overrides + proportionnel) et tailles arbitraires."""
        import driver.kotor2_driver as drv

        self.assertEqual(drv.scale_coords_1024(708, 618, [1024, 768]), (708, 618))
        self.assertEqual(drv.scale_coords_1024(620, 355, [1280, 720]), (770, 333))
        self.assertEqual(drv.scale_coords_1024(708, 618, [1280, 720]), (round(708 * 1.25), round(618 * 0.9375)))
        self.assertEqual(drv.scale_coords_1024(500, 573, [2048, 1536]), (1000, 1146))
        self.assertEqual(drv.scale_coords_1024(500, 573, None), (500, 573))

    def test_ui_macros_scaling_and_odyssey_timing(self) -> None:
        """Verifie dismiss_popup, select_feat, recommended_feat, toggle_solo, equip_slot et l'ordre clic->sleep->park de new_game."""
        import driver.kotor2_driver as drv

        # 1. dismiss_popup & select_feat & recommended_feat en 1280x720
        clicks: list[tuple[float, float]] = []
        with (
            mock.patch.object(drv, "find_kotor2_window", return_value={"width": 1280, "height": 720, "left": 0, "top": 0}),
            mock.patch.object(drv, "do_click", side_effect=lambda x, y, **kw: clicks.append((x, y)) or {"ok": True}),
            mock.patch.object(drv.time, "sleep"),
        ):
            with mock.patch.object(drv, "locate_popup_ok_1024", return_value=(500, 573)):
                drv.run_ui_macro("dismiss_popup", args={"image": object(), "max_dismiss": 1, "wait_s": 0.0})
            drv.run_ui_macro("select_feat", args={"wait_s": 0.0})
            drv.run_ui_macro("recommended_feat", args={"wait_s": 0.0})
            drv.run_ui_macro("toggle_solo")

        self.assertEqual(
            clicks,
            [
                (round(500 * 1.25), round(573 * 0.9375)),  # dismiss_popup
                (round(708 * 1.25), round(618 * 0.9375)),  # select_feat
                (round(520 * 1.25), round(678 * 0.9375)),  # recommended_feat -> RECOMMANDE
                (round(330 * 1.25), round(678 * 0.9375)),  # recommended_feat -> OK
                (round(832 * 1.25), round(740 * 0.9375)),  # toggle_solo
            ],
        )

        # 2. equip_slot passe bien par menu_click (scaling 1280x720)
        eq_clicks: list[tuple[float, float]] = []
        with (
            mock.patch.object(drv, "find_kotor2_window", return_value={"width": 1280, "height": 720, "left": 0, "top": 0}),
            mock.patch.object(drv, "do_press"),
            mock.patch.object(drv, "do_click", side_effect=lambda x, y, **kw: eq_clicks.append((x, y)) or {"ok": True}),
            mock.patch.object(drv.time, "sleep"),
            mock.patch.object(drv, "heartbeat", return_value={"ok": True}),
        ):
            drv.run_ui_macro("equip_slot", args={"slot": "arme_droite", "row": 2})

        self.assertEqual(
            eq_clicks,
            [
                (round(790 * 1.25), round(445 * 0.9375)),
                (round(280 * 1.25), round(235 * 0.9375)),
                (round(312 * 1.25), round(678 * 0.9375)),
            ],
        )

        # 3. new_game : le sleep (>= 1.2s) DOIT arriver APRES do_click et AVANT _move_cursor_abs (invariant Odyssey)
        events: list[tuple[str, object]] = []
        with (
            mock.patch.object(drv, "find_kotor2_window", return_value={"width": 1024, "height": 768, "left": 100, "top": 50}),
            mock.patch.object(drv, "do_click", side_effect=lambda x, y, **kw: events.append(("click", (x, y))) or {"ok": True}),
            mock.patch.object(drv.time, "sleep", side_effect=lambda s: events.append(("sleep", round(s, 2)))),
            mock.patch.object(drv, "_move_cursor_abs", side_effect=lambda x, y: events.append(("park", (x, y)))),
            mock.patch.object(drv, "read_game_state", return_value={}),
        ):
            drv.run_ui_macro("new_game", args={"wait_s": 1.5})

        self.assertEqual(events[0], ("click", (620, 355)))
        park_idx = next(i for i, e in enumerate(events) if e[0] == "park")
        self.assertEqual(events[park_idx], ("park", (140, 90)))
        sleep_before_park = sum(float(e[1]) for e in events[1:park_idx] if e[0] == "sleep")
        sleep_after_park = sum(float(e[1]) for e in events[park_idx + 1 :] if e[0] == "sleep")
        self.assertAlmostEqual(sleep_before_park, 1.2, places=2)
        self.assertAlmostEqual(sleep_after_park, 0.3, places=2)

    def test_prepare_save_guard_blocks_user_slots(self) -> None:
        """_assert_safe_target refuse toute ecriture hors 000099 - TEST_AUTO (protege 000000..000008)."""
        import driver.prepare_save as ps

        # Autorise uniquement 000099 - TEST_AUTO
        ps._assert_safe_target(ps.TARGET_DIR)

        for forbidden in (
            ps.CLOUDSAVES_DIR / "000000 - QUICKSAVE",
            ps.CLOUDSAVES_DIR / "000007 - Game6",
            ps.CLOUDSAVES_DIR / "000008 - Game7",
            ps.CLOUDSAVES_DIR / "000099 - TEST_AUTO" / "..",
        ):
            with self.assertRaises(RuntimeError):
                ps._assert_safe_target(forbidden)

    def test_sector_map_projections_and_astar(self) -> None:
        """AreaSectorMap projette world<->uv (north_axis 0 et 2) et planifie un chemin A* contournant un mur."""
        import driver.sector_map as sm

        # Projection north_axis=0 et north_axis=2
        for na in (0, 2):
            amap = sm.AreaSectorMap(
                {
                    "module": "test_mod",
                    "grid_cols": 10,
                    "grid_rows": 10,
                    "map_calib": {
                        "north_axis": na,
                        "world_pt1_x": 0.0,
                        "world_pt1_y": 0.0,
                        "world_pt2_x": 100.0,
                        "world_pt2_y": 100.0,
                        "map_pt1_x": 0.0,
                        "map_pt1_y": 0.0,
                        "map_pt2_x": 1.0,
                        "map_pt2_y": 1.0,
                    },
                }
            )
            u, v = amap.world_to_uv(25.0, 75.0)
            wx, wy = amap.uv_to_world(u, v)
            self.assertAlmostEqual(wx, 25.0, places=4)
            self.assertAlmostEqual(wy, 75.0, places=4)

        # A* sur fine_grid avec un mur vertical bloquant le centre (col=4, rows 0..7)
        cells = [[1] * 10 for _ in range(10)]
        for r in range(8):
            cells[r][4] = 0
        amap_grid = sm.AreaSectorMap(
            {
                "module": "test_astar",
                "grid_cols": 10,
                "grid_rows": 10,
                "map_calib": {
                    "north_axis": 0,
                    "world_pt1_x": 0.0,
                    "world_pt1_y": 0.0,
                    "world_pt2_x": 100.0,
                    "world_pt2_y": 100.0,
                    "map_pt1_x": 0.0,
                    "map_pt1_y": 0.0,
                    "map_pt2_x": 1.0,
                    "map_pt2_y": 1.0,
                },
                "fine_grid": {"cols": 10, "rows": 10, "cells": cells},
            }
        )
        path = amap_grid.plan_path((15.0, 15.0), (85.0, 15.0))
        self.assertGreaterEqual(len(path), 3)
        # Le contournement doit descendre loin de y=15 (sous-echantillonage tous les 3 pas) pour contourner le mur
        self.assertTrue(any(wy >= 70.0 for _wx, wy in path), f"Chemin attendu sous le mur, obtenu: {path}")
        self.assertEqual(path[-1], (85.0, 15.0))

    def test_p0_1_quicksave_confirmation_and_lastmodule_priority(self) -> None:
        """P0 #1 : quicksave refuse un SAVEGAME.sav inchange, valide apres 2 lectures stables, et LASTMODULE prime sur le nom de dossier."""
        import driver.kotor2_driver as drv
        import driver.kotor2_driver_server as drv_srv
        from core.kotor_io import resolve_kotor_save_dir

        drv_srv.clear_emergency_stop()
        tmp = Path(tempfile.mkdtemp(prefix="k2_p01_"))
        try:
            qs_dir = tmp / "000000 - QUICKSAVE"
            qs_dir.mkdir(parents=True)
            sav_f = qs_dir / "SAVEGAME.sav"
            nfo_f = qs_dir / "savenfo.res"
            sav_f.write_bytes(b"OLD_SAVE_BYTES")
            os.utime(sav_f, (1700000000, 1700000000))
            nfo_f.write_bytes(b"OLD_NFO_BYTES")

            # Cas 1 : F4 sans effet (SAVEGAME.sav inchange) -> ok=False
            with (
                mock.patch.object(drv, "CLOUDSAVES_DIR", tmp),
                mock.patch.object(drv, "do_press"),
                mock.patch.object(drv.time, "sleep"),
                mock.patch.object(drv.time, "monotonic", side_effect=[0.0, 0.1, 0.2, 0.6]),
            ):
                res_fail = drv.run_ui_macro("quicksave", args={"wait_s": 0.5, "poll_s": 0.05})
            self.assertFalse(res_fail["ok"])
            self.assertFalse(res_fail["mtime_updated"])
            self.assertFalse(res_fail["savegame_updated"])

            # Cas 2 : F4 reecrit SAVEGAME.sav + savenfo.res, puis 2 lectures stables -> ok=True
            def _simulate_f4(_k: str, **_kw: object) -> None:
                sav_f.write_bytes(b"NEW_SAVE_BYTES_LONGER")
                nfo_f.write_bytes(b"NEW_NFO_BYTES_LONGER")

            with (
                mock.patch.object(drv, "CLOUDSAVES_DIR", tmp),
                mock.patch.object(drv, "do_press", side_effect=_simulate_f4),
                mock.patch.object(drv.time, "sleep"),
                mock.patch.object(drv.time, "monotonic", side_effect=[0.0, 0.1, 0.2, 0.3, 0.4]),
            ):
                res_ok = drv.run_ui_macro("quicksave", args={"wait_s": 1.0, "poll_s": 0.05})
            self.assertTrue(res_ok["ok"])
            self.assertTrue(res_ok["mtime_updated"])
            self.assertTrue(res_ok["savegame_updated"])
            self.assertGreaterEqual(res_ok["stable_reads"], 2)

            # Cas 3 : resolve_kotor_save_dir donne priorite au LASTMODULE lisible sur le nom du dossier
            cloud = tmp / "cloudsaves"
            wrong_named = cloud / "000100 - AUTO_101per"
            right_older = cloud / "000099 - OLD_SLOT"
            wrong_named.mkdir(parents=True)
            right_older.mkdir(parents=True)
            (right_older / "SAVEGAME.sav").write_bytes(b"SAV1")
            (right_older / "savenfo.res").write_bytes(b"NFO1")
            (wrong_named / "SAVEGAME.sav").write_bytes(b"SAV2")
            (wrong_named / "savenfo.res").write_bytes(b"NFO2")
            # Rendre wrong_named plus recent
            os.utime(right_older / "SAVEGAME.sav", (1000, 1000))
            os.utime(wrong_named / "SAVEGAME.sav", (2000, 2000))

            def _fake_read_last_mod(d: Path) -> str:
                return "005ebo" if d.name == wrong_named.name else "101per"

            with mock.patch("core.kotor_io.read_save_last_module", side_effect=_fake_read_last_mod):
                chosen = resolve_kotor_save_dir("latest", cloudsaves_dir=cloud, module_hint="101per")
            self.assertEqual(chosen, right_older)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_p0_2_immediate_stop_during_type_text_and_macros(self) -> None:
        """P0 #2 : F12 / stop.request coupe immediatement do_type_text, recommended_feat et equip_slot."""
        import driver.kotor2_driver as drv
        import driver.kotor2_driver_server as drv_srv

        drv_srv.clear_emergency_stop()
        try:
            # 1. Arret apres le 1er effacement dans do_type_text("abc", clear_first=True)
            emitted_keys: list[str] = []

            def _send_and_stop(key: str, **_kw: object) -> None:
                emitted_keys.append(key)
                drv_srv.trigger_emergency_stop("hotkey:F12", finalize=False)

            with (
                mock.patch.object(drv, "focus_kotor2", return_value={"width": 1024, "height": 768, "left": 0, "top": 0}),
                mock.patch.object(drv, "send_key", side_effect=_send_and_stop),
                mock.patch.object(drv.time, "sleep"),
            ):
                res_type = drv.do_type_text("abc", clear_first=True)

            self.assertEqual(emitted_keys, ["backspace"])
            self.assertFalse(res_type["ok"])
            self.assertTrue(res_type["stopped"])
            self.assertEqual(res_type["stop_reason"], "hotkey:F12")

            # 2. Arret entre les 2 clics de recommended_feat
            drv_srv.clear_emergency_stop()
            rec_clicks: list[tuple[float, float]] = []

            def _click_and_stop(x: float, y: float, **_kw: object) -> dict[str, object]:
                rec_clicks.append((x, y))
                drv_srv.trigger_emergency_stop("hotkey:Pause", finalize=False)
                return {"ok": True}

            with (
                mock.patch.object(drv, "find_kotor2_window", return_value={"width": 1024, "height": 768, "left": 0, "top": 0}),
                mock.patch.object(drv, "do_click", side_effect=_click_and_stop),
                mock.patch.object(drv.time, "sleep"),
            ):
                res_rec = drv.run_ui_macro("recommended_feat", args={"wait_s": 0.5})

            self.assertEqual(len(rec_clicks), 1)
            self.assertFalse(res_rec["ok"])
            self.assertTrue(res_rec["stopped"])
            self.assertEqual(res_rec["stop_reason"], "hotkey:Pause")
        finally:
            drv_srv.clear_emergency_stop()

    def test_p1_4_homonymous_pois_exact_vs_partial_and_env_map_path(self) -> None:
        """P1 #4 : poi_key, exclude_keys, exact vs partiel, type strict et KOTOR2_AREA_MAP_PATH dynamique."""
        import driver.sector_map as sm

        amap = sm.AreaSectorMap(
            {
                "module": "101per",
                "grid_cols": 10,
                "grid_rows": 10,
                "map_calib": {
                    "north_axis": 0,
                    "world_pt1_x": 0.0,
                    "world_pt1_y": 0.0,
                    "world_pt2_x": 100.0,
                    "world_pt2_y": 100.0,
                    "map_pt1_x": 0.0,
                    "map_pt1_y": 0.0,
                    "map_pt2_x": 1.0,
                    "map_pt2_y": 1.0,
                },
                "pois": [
                    {"kind": "door", "tag": "PeragusDoor1", "x": 10.0, "y": 10.0, "sector": "B2"},
                    {"kind": "door", "tag": "PeragusDoor1", "x": 40.0, "y": 10.0, "sector": "E2"},
                    {"kind": "door", "tag": "Hatch_X2", "x": 12.0, "y": 10.0, "sector": "B2"},
                    {"kind": "door", "tag": "Hatch_X", "x": 30.0, "y": 10.0, "sector": "D2"},
                    {"kind": "container", "tag": "Case_B", "x": 11.0, "y": 10.0, "sector": "B2"},
                ],
                "waypoints": [],
            }
        )

        # 1. Chaque POI a une cle stable distincte + exclude_keys n'ecarte que l'instance marquee
        g1 = amap.resolve_target("door:PeragusDoor1", from_xy=(0.0, 10.0))
        self.assertEqual(g1["poi_key"], "101per:door:peragusdoor1@10.0,10.0")
        self.assertFalse(g1["substituted"])
        self.assertEqual(g1["ambiguous_candidates"], ["101per:door:peragusdoor1@40.0,10.0"])

        g2 = amap.resolve_target("door:PeragusDoor1", from_xy=(0.0, 10.0), exclude_keys={g1["poi_key"]})
        self.assertEqual(g2["poi_key"], "101per:door:peragusdoor1@40.0,10.0")
        self.assertEqual(g2["ambiguous_candidates"], [])

        # Ciblage direct par poi_key
        g_direct = amap.resolve_target(g2["poi_key"])
        self.assertEqual(g_direct["poi_key"], g2["poi_key"])

        # 2. Exact bat partiel meme si partiel est plus proche
        g_hatch = amap.resolve_target("door:Hatch_X", from_xy=(11.5, 10.0))
        self.assertEqual(g_hatch["tag"], "Hatch_X")
        self.assertFalse(g_hatch["substituted"])

        # 3. Type strict : door:Case_B ne retourne JAMAIS le container Case_B (se replie sur une door avec substituted=True)
        g_case = amap.resolve_target("door:Case_B", from_xy=(11.0, 10.0))
        self.assertEqual(g_case["kind"], "door")
        self.assertTrue(g_case["substituted"])

        # 4. KOTOR2_AREA_MAP_PATH resolu dynamiquement a l'appel
        custom = Path(tempfile.gettempdir()) / "custom_isolated_map.json"
        with mock.patch.dict(os.environ, {"KOTOR2_AREA_MAP_PATH": str(custom)}):
            self.assertEqual(sm.get_default_map_json(), custom)

    def test_p1_8_resolve_remote_url_require_server_and_health_watcher(self) -> None:
        """P1 #8 (point 3) : require_server=True exige :8081 + desktop_ok=True, et /health expose hotkey_watcher_active."""
        import driver.kotor2_driver as drv
        import driver.kotor2_driver_server as drv_srv

        with self.assertRaises(RuntimeError):
            drv.resolve_remote_url("local", require_server=True)

        class FakeResp:
            def __init__(self, code: int, payload: dict[str, object]) -> None:
                self.status_code = code
                self.content = b"{}"
                self._payload = payload

            def json(self) -> dict[str, object]:
                return self._payload

        with mock.patch("driver._win32_input.requests.get", return_value=FakeResp(200, {"desktop_ok": False})):
            with self.assertRaises(RuntimeError):
                drv.resolve_remote_url("auto", require_server=True)

        with mock.patch("driver._win32_input.requests.get", return_value=FakeResp(200, {"service": "kotor2-driver", "desktop_ok": True, "hotkey_watcher_active": True})):
            self.assertEqual(drv.resolve_remote_url("auto", require_server=True), drv.DEFAULT_SERVER_URL)

        with mock.patch("driver._win32_input.requests.get", side_effect=OSError("offline")):
            self.assertIsNone(drv.resolve_remote_url("auto", require_server=False))
            with self.assertRaises(RuntimeError):
                drv.resolve_remote_url("auto", require_server=True)

        srv_src = Path(drv_srv.__file__).read_text(encoding="utf-8")
        self.assertIn("hotkey_watcher_active", srv_src)

    def test_send_click_emits_directinput_relative_nudge_before_leftdown(self) -> None:
        """send_click envoie un micro-mouvement relatif MOUSEEVENTF_MOVE (dx=+1/-1) avant LEFTDOWN/LEFTUP."""
        import driver.kotor2_driver as drv

        sent_inputs: list[tuple[int, int, int]] = []

        class FakeUser32:
            def GetSystemMetrics(self, idx: int) -> int:
                return {drv.SM_CXVIRTUALSCREEN: 1920, drv.SM_CYVIRTUALSCREEN: 1080}.get(idx, 0)

            def SetCursorPos(self, _x: int, _y: int) -> int:
                return 1

            def SendInput(self, n: int, inp_ptr: object, _size: int) -> int:
                inp = ctypes.cast(inp_ptr, ctypes.POINTER(drv.INPUT)).contents
                mi = inp.union.mi
                sent_inputs.append((mi.dx, mi.dy, mi.dwFlags))
                return n

        with (
            mock.patch.object(drv, "user32", FakeUser32()),
            mock.patch("driver._win32_input.interruptible_sleep", return_value=True),
        ):
            drv.send_click(631, 400, hold=0.05)

        # Sequence attendue : move absolu -> nudge relatif (+1, 0) -> nudge relatif (-1, 0) -> LEFTDOWN -> LEFTUP
        self.assertEqual(len(sent_inputs), 5)
        self.assertEqual(sent_inputs[1], (1, 0, drv.MOUSEEVENTF_MOVE))
        self.assertEqual(sent_inputs[2], (-1, 0, drv.MOUSEEVENTF_MOVE))
        self.assertEqual(sent_inputs[3][2], drv.MOUSEEVENTF_LEFTDOWN)
        self.assertEqual(sent_inputs[4][2], drv.MOUSEEVENTF_LEFTUP)

    def test_do_capture_404_surfaces_driver_error_message(self) -> None:
        """do_capture sur HTTP 404 remonte le message JSON du serveur ('Fenêtre KotOR 2 introuvable') et HTTP 404."""
        import driver.kotor2_driver as drv

        class Fake404:
            status_code = 404
            content = b'{"error": "Fen\\u00eatre KotOR 2 introuvable."}'

            def json(self) -> dict[str, str]:
                return {"error": "Fenêtre KotOR 2 introuvable."}

            def raise_for_status(self) -> None:
                raise AssertionError("raise_for_status ne doit pas masquer le detail 404")

        with mock.patch("driver._win32_input.requests.get", return_value=Fake404()):
            with self.assertRaises(RuntimeError) as ctx:
                drv.do_capture(remote_url="http://127.0.0.1:8081")
        self.assertIn("introuvable", str(ctx.exception).lower())
        self.assertIn("404", str(ctx.exception))

    def test_navigation_fixes_repause_target_not_found_bounce_and_poi_key_precision(self) -> None:
        """Verifie les 7 correctifs navigation (re-pause, TARGET_NOT_FOUND, StoppedByUser, _bounce, .2f/.1f, graphe)."""
        import driver.kotor2_driver as drv
        import driver.sector_map as sm

        amap = sm.AreaSectorMap(
            {
                "module": "101per",
                "grid_cols": 10,
                "grid_rows": 10,
                "map_calib": {
                    "north_axis": 0,
                    "world_pt1_x": 0.0,
                    "world_pt1_y": 0.0,
                    "world_pt2_x": 100.0,
                    "world_pt2_y": 100.0,
                    "map_pt1_x": 0.0,
                    "map_pt1_y": 0.0,
                    "map_pt2_x": 1.0,
                    "map_pt2_y": 1.0,
                },
                "pois": [
                    {"kind": "door", "tag": "PeragusDoor1", "x": 10.0, "y": 10.0, "sector": "B2", "locked": False},
                    {"kind": "door", "tag": "LockedDoor", "x": 15.0, "y": 15.0, "sector": "B2", "locked": True},
                    {"kind": "enemy", "tag": "Droid1", "x": 15.0, "y": 15.0, "sector": "B2"},
                ],
                "waypoints": [
                    {"kind": "waypoint", "tag": "wp_mid", "x": 3.0, "y": 3.0, "sector": "A1"},
                ],
            }
        )

        # 1. poi_key .2f matche la cle .1f en ciblage direct ET en exclude_keys
        g_2f = amap.resolve_target("101per:door:peragusdoor1@10.00,10.00")
        self.assertEqual(g_2f["poi_key"], "101per:door:peragusdoor1@10.0,10.0")
        with self.assertRaises(ValueError):
            amap.resolve_target("PeragusDoor1", exclude_keys={"101per:door:peragusdoor1@10.00,10.00"})

        # 2. _try_sector ignore les portes verrouillees et les ennemis
        g_sec = amap.resolve_target("B2")
        self.assertEqual(g_sec["poi_key"], "101per:door:peragusdoor1@10.0,10.0")

        # 3. _plan_on_waypoint_graph n'ecrase plus par une ligne droite au-dela de 3.5 m
        wps = amap._plan_on_waypoint_graph((0.0, 0.0), (6.0, 6.0))
        self.assertGreaterEqual(len(wps), 2)
        self.assertEqual(wps[0], (3.0, 3.0))

        # 4. navigate_to attrape TARGET_NOT_FOUND et StoppedByUser proprement, et remet en pause a la sortie
        base_gs = {
            "available": True,
            "fresh": True,
            "age_s": 0.05,
            "ingame": True,
            "leader_valid": True,
            "hud_visible": True,
            "module": "101per",
            "paused": True,
            "pause_mask": 2,
            "combat": False,
            "tick": 100,
            "x": 0.0,
            "y": 0.0,
            "yaw_deg": 45.0,
        }
        tmp_map = Path(tempfile.mkdtemp(prefix="k2_nav_fix_")) / "map.json"
        try:
            amap.save(tmp_map)
            with (
                mock.patch.object(drv, "mark_all_logs"),
                mock.patch.object(drv, "diff_all_logs", return_value={"combat_log": "", "feedback_log": ""}),
                mock.patch.object(drv, "read_game_state", return_value=dict(base_gs)),
                mock.patch.object(drv, "find_kotor2_window", return_value=None),
            ):
                res_nf = drv.navigate_to(target="InexistantXYZ", map_path=tmp_map)
            self.assertFalse(res_nf["ok"])
            self.assertEqual(res_nf["stop_reason"], "TARGET_NOT_FOUND")
            self.assertIn("error", res_nf)

            pause_calls: list[bool] = []

            def _fake_set_pause(gs: dict[str, object], paused: bool, *_a: object, **_kw: object) -> dict[str, object]:
                pause_calls.append(paused)
                return {**gs, "paused": paused, "pause_mask": 2 if paused else 0}

            states = [
                dict(base_gs),
                dict(base_gs),
                dict(base_gs, paused=False, pause_mask=0, x=10.0, y=10.0),
                dict(base_gs, paused=True, pause_mask=2, x=10.0, y=10.0),
            ]
            with (
                mock.patch.object(drv, "mark_all_logs"),
                mock.patch.object(drv, "diff_all_logs", return_value={"combat_log": "", "feedback_log": ""}),
                mock.patch.object(drv, "read_game_state", side_effect=states),
                mock.patch.object(drv, "_set_pause", side_effect=_fake_set_pause),
                mock.patch.object(drv, "find_kotor2_window", return_value=None),
                mock.patch("driver._macros_nav._motion_key", side_effect=drv.StoppedByUser("hotkey:F12")),
            ):
                res_stop = drv.navigate_to(target="door:PeragusDoor1", map_path=tmp_map)
            self.assertTrue(res_stop["stopped"])
            self.assertEqual(res_stop["stop_reason"], "STOPPED_BY_USER")
            self.assertEqual(pause_calls, [False, True])
        finally:
            shutil.rmtree(tmp_map.parent, ignore_errors=True)

        # 5. _bounce ne presse JAMAIS 'r' sur un compagnon ou une creature vivante
        pressed_keys: list[str] = []

        def _fake_mkey(k: str, _hold: float, **_kw: object) -> dict[str, object]:
            pressed_keys.append(k)
            return {
                "target_valid": True,
                "combat": False,
                "target_name": "Atton",
                "target_hp": 40,
                "target_max_hp": 40,
                "party_members": [{"name": "Atton"}],
            }

        with mock.patch("driver._macros_nav._motion_key", side_effect=_fake_mkey):
            drv._bounce(1, interact=True, module="101per", backend="scan", remote_url=None)
        self.assertNotIn("r", pressed_keys)
        self.assertEqual(pressed_keys, ["e", "s", "a"])

    def test_locate_popup_ok_and_dismiss_stacked_popups(self) -> None:
        """locate_popup_ok_1024 detecte les popups courtes (y~400) et hautes (y~446), rejette les 2-boutons, et dismiss_popup ferme les popups empilees."""
        from PIL import Image, ImageDraw
        import driver.kotor2_driver as drv

        def _make_popup_frame(*, btn_y_top: int | None, cyan: bool = True, two_buttons: bool = False) -> Image.Image:
            im = Image.new("RGB", (1024, 768), (24, 18, 22))
            draw = ImageDraw.Draw(im)
            border = (35, 175, 155) if cyan else (225, 225, 220)
            if btn_y_top is not None:
                draw.rectangle([(250, 310), (720, btn_y_top + 48)], outline=(35, 175, 155), width=2)
                if two_buttons:
                    draw.rectangle([(360, btn_y_top), (485, btn_y_top + 26)], outline=border, width=2)
                    draw.rectangle([(535, btn_y_top), (660, btn_y_top + 26)], outline=border, width=2)
                else:
                    draw.rectangle([(448, btn_y_top), (574, btn_y_top + 26)], outline=border, width=2)
            return im

        # 1. Popup courte "NOUVELLE ENTREE DANS LE JOURNAL" (y=387..413 -> centre ~ (511, 400))
        short_popup = _make_popup_frame(btn_y_top=387, cyan=True)
        pos_short = drv.locate_popup_ok_1024(short_popup)
        self.assertIsNotNone(pos_short)
        assert pos_short is not None
        self.assertTrue(495 <= pos_short[0] <= 525 and 395 <= pos_short[1] <= 405, f"pos_short={pos_short}")

        # 2. Popup didacticielle blanche (y=432..458 -> centre ~ (511, 445))
        tall_popup = _make_popup_frame(btn_y_top=432, cyan=False)
        pos_tall = drv.locate_popup_ok_1024(tall_popup)
        self.assertIsNotNone(pos_tall)
        assert pos_tall is not None
        self.assertTrue(495 <= pos_tall[0] <= 525 and 440 <= pos_tall[1] <= 450, f"pos_tall={pos_tall}")

        # 3. Boite de confirmation a 2 boutons ([ OK ] + [ ANNULER ]) -> rejetee
        confirm_2btn = _make_popup_frame(btn_y_top=400, cyan=True, two_buttons=True)
        self.assertIsNone(drv.locate_popup_ok_1024(confirm_2btn))

        # 4. dismiss_popup ferme 2 popups empilees d'un seul coup (tutoriel haut -> notification journal courte -> HUD)
        clean_hud = _make_popup_frame(btn_y_top=None)
        captures = [short_popup, clean_hud]
        clicked: list[tuple[int, int]] = []
        with (
            mock.patch.object(drv, "find_kotor2_window", return_value={"hwnd": 12345, "width": 1024, "height": 768, "left": 0, "top": 0}),
            mock.patch.object(drv, "do_capture", side_effect=lambda **_kw: captures.pop(0) if captures else clean_hud),
            mock.patch.object(drv, "do_click", side_effect=lambda x, y, **_kw: clicked.append((int(x), int(y))) or {"ok": True}),
            mock.patch.object(drv.time, "sleep"),
        ):
            res = drv.run_ui_macro("dismiss_popup", args={"image": tall_popup, "wait_s": 0.0})
        self.assertTrue(res["ok"])
        self.assertTrue(res["detected"])
        self.assertEqual(res["dismissed_count"], 2)
        self.assertEqual(len(clicked), 2)
        self.assertTrue(440 <= clicked[0][1] <= 450)
        self.assertTrue(395 <= clicked[1][1] <= 405)


if __name__ == "__main__":
    unittest.main()
