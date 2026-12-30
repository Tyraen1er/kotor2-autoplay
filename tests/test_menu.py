"""Du fichier natif aux décisions du Joueur, sans jeu ni inférence réelle."""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent))
import isolated_runtime  # noqa: F401,E402
from PIL import Image

from core import perception
from core.specialist_runner import load_nest_module
from core.ui_knowledge import UIKnowledge
from driver import _telemetry as telemetry
from driver._menu import parse_menu


def snapshot(screen="inventory_p", tick=500, **fields):
    pairs = dict(tick=tick, menu_version=1, menu_screen=screen, **fields, snapshot_tick=tick)
    return "".join(f"{key}={value}\r\n" for key, value in pairs.items()).encode("cp1252")


def alert(tick=500):
    return snapshot("message_box", tick, menu_alert_text="Réglage = 3. Continuer ?",
                    control_BTN_OK_enabled=1, control_BTN_OK_label="OK",
                    control_BTN_CANCEL_enabled=0, control_BTN_CANCEL_label="Annuler")


def sheet(skills=False, tick=500, focus=0):
    attrs = [("str", "STR"), ("dex", "DEX"), ("con", "CON"),
             ("wis", "WIS"), ("int", "INT"), ("cha", "CHA")]
    ranks = [("computer_use", "COM"), ("demolitions", "DEM"), ("stealth", "STE"),
             ("awareness", "AWA"), ("persuade", "PER"), ("repair", "REP"),
             ("security", "SEC"), ("treat_injury", "TRE")]
    rows = ranks if skills else attrs
    fields = dict(menu_points=2, menu_title="Compétences" if skills else "Attributs",
                  menu_row_count=len(rows))
    if focus is not None:
        fields["menu_focus_index"] = focus
    for tag in ("BTN_ACCEPT", "BTN_BACK", "BTN_RECOMMENDED"):
        fields[f"control_{tag}_enabled"] = int(tag != "BTN_ACCEPT")
        fields[f"control_{tag}_label"] = tag
    for i, (name, tag) in enumerate(rows, 1):
        key = f"menu_row_{i}_"
        fields[key + "id"] = name
        fields[key + "label"] = "Réparation" if name == "repair" else name.title()
        fields[key + "value"] = 1 if skills else 12
        fields[key + "min"] = 0 if skills else 8
        fields[key + "max"] = 2 if skills else 18
        fields[f"control_{name.upper()}_POINTS_BTN_enabled"] = 1
        fields[f"control_{tag}_PLUS_BTN_enabled"] = 1
        fields[f"control_{tag}_MINUS_BTN_enabled"] = 0
    return snapshot("skchrgen_p" if skills else "abchrgen_p", tick, **fields)


class TestMenuReader(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.hud = self.base / "game_state.txt"
        self.menu = self.base / "menu_state.txt"
        self.now = 600
        facade = SimpleNamespace(GAME_STATE_FILE=self.hud, _tick_ms=lambda: self.now)
        facade_patch = patch.object(telemetry, "_facade", return_value=facade)
        facade_patch.start()
        self.addCleanup(facade_patch.stop)

    def test_before_hud_and_independent_expiration(self):
        self.menu.write_bytes(sheet(skills=True, focus=5))
        for hud in (None, b"", b"tick=30\r\n"):
            if hud is not None:
                self.hud.write_bytes(hud)
            state = telemetry.read_game_state()
            self.assertFalse(state["fresh"])
            self.assertNotIn("ingame", state)
            self.assertEqual(state["menu"]["focus"], "repair")
            self.assertEqual(len(state["menu"]["rows"]), 8)
            self.assertEqual(state["menu_age_s"], 0.1)
            self.assertIn("Réparation", telemetry.format_game_state_digest(state))
        self.now = 1501
        self.assertNotIn("menu", telemetry.read_game_state())

    def test_tick_wrap_restart_and_future_tick(self):
        self.menu.write_bytes(snapshot(tick=0xFFFFFFC0))
        self.now = 16
        self.assertEqual(telemetry.read_menu_state()["menu_age_s"], 0.08)
        past = time.time() - 180
        os.utime(self.menu, (past, past))
        self.assertEqual(telemetry.read_menu_state(), {})
        self.menu.write_bytes(snapshot(tick=self.now + 1))
        self.assertEqual(telemetry.read_menu_state(), {})

    def test_stale_hud_valid_menu_and_legacy_game(self):
        legacy = b"tick=130\r\ningame=0\r\nleader_valid=0\r\ntarget_valid=0\r\n"
        self.hud.write_bytes(legacy)
        self.menu.write_bytes(alert())
        self.assertNotIn("menu", telemetry.read_game_state())
        self.hud.write_bytes(legacy + b"telemetry_version=4\r\nsnapshot_tick=130\r\n")
        self.now = 5000
        self.menu.write_bytes(alert(tick=4900))
        gs = telemetry.read_game_state()
        self.assertFalse(gs["fresh"])
        self.assertEqual(gs["menu_tick"], 4900)
        self.assertIn("Réglage = 3", perception.menu_brief(gs))
        self.assertIn("Annuler=inactif", perception.menu_brief(gs))
        self.assertNotIn("menu", telemetry.read_game_state(max_age_s=0.05))

    def test_partial_retry_and_no_caching(self):
        self.menu.write_bytes(alert())
        original = Path.open
        reads = []

        def split_write(path, *args, **kwargs):
            from io import BytesIO
            if path == self.menu:
                reads.append(path)
                return BytesIO(alert()[:32] if len(reads) == 1 else alert())
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", split_write):
            self.assertIn("menu", telemetry.read_menu_state())
            self.assertEqual(len(reads), 2)
        for payload in (snapshot("unknown"), snapshot("none"), snapshot("hud"),
                        snapshot("future_panel"), b"", alert()[:-1], snapshot("skchrgen_p")):
            self.menu.write_bytes(payload)
            self.assertEqual(telemetry.read_menu_state(), {})
        self.menu.unlink()
        self.assertEqual(telemetry.read_menu_state(), {})

    def test_reject_mixed_invalid_or_oversized_data(self):
        good = sheet()
        for bad in (good[:-2], good + b"x=y\r\n", good + good, b"x" * 4097,
                    good.replace(b"snapshot_tick=500", b"snapshot_tick=23"),
                    good.replace(b"menu_version=1", b"menu_version=2"),
                    good.replace(b"menu_row_count=6", b"menu_row_count=7"),
                    good.replace(b"menu_focus_index=0", b"menu_focus_index=6"),
                    good.replace(b"_min=8", b"_min=19"),
                    good.replace(b"_enabled=0", b"_enabled=9"),
                    good.replace(b"_id=dex", b"_id=str"),
                    good.replace(b"menu_title=", b"menu_title=old\r\nmenu_title="),
                    good.replace(b"menu_points=2", b"menu_points=-2"),
                    snapshot(tick=2**32), snapshot("container_p", menu_object_id=0x7F000000)):
            with self.subTest(sample=bad[:65]):
                self.assertIsNone(parse_menu(bad))

    def test_focus_optional_bounds_and_container(self):
        data = sheet(focus=None)
        for i in range(1, 7):
            data = data.replace(f"menu_row_{i}_max=18\r\n".encode(), b"")
        self.menu.write_bytes(data)
        state = telemetry.read_game_state()
        brief = perception.menu_brief(state)
        self.assertIn("sélection=inconnue", brief)
        self.assertIn("12 [8..?]", brief)
        self.assertEqual(len(state["menu"]["rows"]), 6)
        self.menu.write_bytes(snapshot("container_p", menu_object_id=2147491842))
        brief = perception.menu_brief(telemetry.read_game_state())
        self.assertIn("2147491842", brief)
        self.assertNotIn("Attributs", brief)

    def test_decision_revalidation(self):
        before = {"menu": parse_menu(sheet())[1], "menu_tick": 500}
        self.assertFalse(perception.menu_changed(before, dict(before, menu_tick=900)))
        self.assertTrue(perception.menu_changed(before, {"menu": parse_menu(sheet(focus=1))[1]}))
        self.assertTrue(perception.menu_changed(before, {}))
        image = Image.new("RGB", (4, 4))
        self.assertFalse(perception.menu_changed(before, {}, image, image.copy))
        self.assertTrue(perception.menu_changed(before, {}, image, lambda: Image.new("RGB", (4, 4), "red")))
        self.assertTrue(perception.menu_changed(before, None, image, image.copy))


class TestMenuAgents(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.img = Image.new("RGB", (320, 240), "#164637")
        self.state = {"fresh": False, "ingame": False, "menu": parse_menu(sheet(True, focus=5))[1],
                      "menu_tick": 500, "raw": {"marker": "NE_PAS_DUPLIQUER"}}
        self.pilot = SimpleNamespace(
            sessions_dir=self.base,
            observe=lambda: dict(game_state=self.state, ui_mode="CHARGEN", image=self.img),
            peek_state=lambda: dict(self.state, menu_tick=700),
            execute=Mock(return_value={"ok": True}),
        )
        self.backend = Mock(last_profile={})
        self.backend.chat_json.return_value = {"step": "skills", "actions": [
            {"action": "press", "args": {"key": "down"}}]}

    def create(self):
        ctrl = load_nest_module("Joueur", "content/chargen_controller.py")
        ctrl.CharacterCreationController(self.backend, max_steps=1, driver_adapter=self.pilot,
                                         sessions_dir=self.base, dry_run=True).run()

    def level(self):
        ctrl = load_nest_module("Joueur", "content/levelup_controller.py")
        ctrl.LevelUpController(self.backend, max_steps=1, driver_adapter=self.pilot, dry_run=True).run()

    def test_creation_and_levelup_send_menu_with_image_once(self):
        for run in (self.create, self.level):
            self.backend.chat_json.reset_mock()
            self.pilot.execute.reset_mock()
            run()
            self.backend.chat_json.assert_called_once()
            kwargs = self.backend.chat_json.call_args.kwargs
            self.assertTrue(kwargs["image_b64"])
            prompt = kwargs["user_text"]
            self.assertIn("sélection=repair", prompt)
            self.assertIn("Réparation (repair)=1 [0..2]", prompt)
            self.assertIn("points restants=2", prompt)
            self.assertNotIn("NE_PAS_DUPLIQUER", prompt)
            self.pilot.execute.assert_called_once()

    def test_no_menu_keeps_vision(self):
        del self.state["menu"]
        self.create()
        kwargs = self.backend.chat_json.call_args.kwargs
        self.assertTrue(kwargs["image_b64"])
        self.assertNotIn("MENU MOTEUR", kwargs["user_text"])

    def test_modal_during_inference_cancels_input(self):
        self.pilot.peek_state = lambda: {"menu": parse_menu(alert())[1]}
        self.create()
        self.level()
        self.pilot.execute.assert_not_called()

    def test_player_keeps_vision_and_discards_changed_menu(self):
        self.state.update(menu=parse_menu(alert())[1], ingame=True, leader_valid=True,
                          module="101PER", paused=True, pause_mask=2, fresh=True)
        self.pilot.observe = lambda: dict(game_state=self.state, ui_mode="MODAL_GUI", image=self.img)
        self.pilot.get_state = lambda: dict(self.state, menu=parse_menu(snapshot("inventory_p"))[1])
        mod = load_nest_module("Joueur", "content/player_agent.py")
        # Après un passage par le Sondeur, le Joueur reprend la main sur ce menu.
        mod.run_player_turn(self.backend, session_id="run", next_seq=1, max_steps=1,
                            input_report={"from_nest": "Sondeur", "directive": "Examiner la fenêtre"},
                            driver_adapter=self.pilot, continuous=True, dry_run=True)
        kwargs = self.backend.chat_json.call_args.kwargs
        self.assertTrue(kwargs["image_b64"])
        self.assertIn("Réglage = 3", kwargs["user_text"])
        self.pilot.execute.assert_not_called()

    def test_live_probe_gets_text_and_refuses_enter_on_save(self):
        mod = load_nest_module("Sondeur", "content/probe_agent.py")
        drv = Mock()
        drv.do_capture.return_value = self.img
        drv.read_menu_state.return_value = {"menu": parse_menu(snapshot("saveload_p"))[1]}
        pilot = mod.LiveProbeDriver(drv, None)
        self.backend.chat_json.return_value = {"next_key": "enter"}
        mod.explore_screen(self.backend, objective="Examiner", probe_driver=pilot, first_key="enter",
                           knowledge=UIKnowledge(self.base / "ui.json"), max_probes=2)
        drv.probe_key.assert_not_called()
        self.assertIn("saveload_p", self.backend.chat_json.call_args.kwargs["user_text"])

    def test_report_contains_only_a_historical_summary(self):
        report = perception.report_state(self.state)
        self.assertIn("sélection=repair", report["menu_lors_du_rapport"])
        for key in ("menu", "menu_tick", "raw"):
            self.assertNotIn(key, report)
        self.assertIn("menu", self.state)
