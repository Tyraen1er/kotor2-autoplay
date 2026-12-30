"""Régressions de création et de montée sans jeu ni inférence réelle."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent))
import isolated_runtime  # noqa: F401,E402
from PIL import Image, ImageDraw

from core import perception
from core.character_progress import CharacterProgress, load_progress
from core.specialist_runner import load_nest_module
from driver._menu import parse_menu
from test_menu import sheet

CG = load_nest_module("Joueur", "content/chargen_controller.py")
LU = load_nest_module("Joueur", "content/levelup_controller.py")


def cmd(step, key="enter", **fields):
    return {"step": step, "actions": [{"action": "press", "args": {"key": key}}], **fields}


def observation(panel="", *, points=None, focus=0, hud=False, image=None):
    gs = {"fresh": hud, "ingame": hud, "leader_valid": hud, "hud_visible": hud}
    if panel:
        gs["menu"] = {"screen_id": panel}
    if points is not None:
        gs["menu"] = parse_menu(sheet(skills=panel == "skchrgen_p", focus=focus))[1]
        gs["menu"]["points"] = points
    return {"game_state": gs, "ui_mode": "HUD_INGAME" if hud else "CHARGEN", "image": image}


class ProgressTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.file = self.base / "progress.json"
        self.img = Image.new("RGB", (1024, 768), (31, 51, 60))

    def play(self, controller, obs, decisions, **kw):
        self.backend = Mock(last_profile={})
        self.prompts = []

        def answer(**args):
            if args["agent_name"] == "Sondeur":
                return {"done": True, "learned": [], "thought": "inspecté"}
            self.prompts.append(args["user_text"])
            return decisions[len(self.prompts) - 1]

        self.backend.chat_json.side_effect = answer
        self.adapter = SimpleNamespace(sessions_dir=self.base, observe=Mock(side_effect=obs),
                                       execute=Mock(return_value={"ok": True}))
        self.ctrl = controller(self.backend, max_steps=len(obs), driver_adapter=self.adapter, dry_run=True,
                               progress_path=self.file, **kw)
        return self.ctrl.run()

    def test_december_28_regression(self):
        # 15 décisions attributes, 14 skills, puis confusion pendant trois pas au récapitulatif.
        seq = ([cmd("attributes", "right")] * 14 + [cmd("attributes")] +
               [cmd("skills", "right")] * 12 + [cmd("skills"), cmd("skills", "3")] +
               [cmd("attributes", k) for k in ("3", "2", "3")] +
               [dict(step="feats", actions=[{"action": "scan_feats", "args": {"count": 12}}])])
        result = self.play(CG.CharacterCreationController, [observation()] * len(seq), seq)
        self.assertEqual(result["status"], "MAX_STEPS_REACHED")
        self.assertEqual(self.adapter.execute.call_args.args[0], "scan_feats")
        self.assertIn("vérifier feats", self.prompts[-1])
        self.assertNotIn("skills", result["choices"]["submitted"])

    def test_transfers_creation_and_two_levels(self):
        creation = [observation("abchrgen_p", points=0), observation("skchrgen_p", points=0),
                    observation("maincg_p"), observation("ftchrgen_p"), observation(hud=True)]
        result = self.play(CG.CharacterCreationController, creation, [
            cmd("attributes"), cmd("attributes"), cmd("overview"), cmd("feats", choice="Robustesse I", complete=True)
        ], archetype="guardian_melee")
        self.assertTrue(result["ok"])
        self.assertIn("skills", result["choices"]["exited"])
        self.assertIn("computer_use=1", self.prompts[2])
        self.assertIn("vérifier feats", self.prompts[2])
        for lvl, name in [(2, "Soin"), (3, "Onde de Force")]:
            result = self.play(LU.LevelUpController, [
                observation("pwrlvlup_p"), observation("leveluppnl_p"), observation(hud=True)
            ], [cmd("powers", choice=name, complete=True), cmd("confirm", complete=True)])
            self.assertEqual(result["plan"]["archetype"], "guardian_melee")
            self.assertEqual(result["plan"]["current_level"], lvl)
            self.assertIn("Robustesse I", self.prompts[0])
            self.assertIn(name, self.prompts[1])
            self.assertEqual(load_progress(self.file)["last_level"], lvl)
        lu = LU.LevelUpController(Mock(), progress_path=self.file, dry_run=True)
        self.assertEqual(lu.plan["current_level"], 4)
        self.assertTrue(lu.plan["attribute_point_due"])
        self.assertIn("Soin", self.prompts[0])
        self.assertIn("N2", self.prompts[0])

    def test_creation_resumes_only_in_same_build_and_resets_at_main_menu(self):
        self.play(CG.CharacterCreationController, [observation("ftchrgen_p")],
                  [cmd("feats", choice="Don observé", complete=True)])
        self.assertFalse(self.file.exists())
        self.play(CG.CharacterCreationController, [observation("maincg_p")], [cmd("overview", "down")])
        self.assertIn("Don observé", self.prompts[0])
        self.play(CG.CharacterCreationController, [dict(observation(), ui_mode="MAIN_MENU")],
                  [cmd("main_menu", "down")])
        self.assertNotIn("Don observé", self.prompts[0])

    def test_interrupted_level_returns_to_same_choices(self):
        self.play(LU.LevelUpController, [observation("ftchrgen_p")],
                  [cmd("feats", choice="Duel II", complete=True)], current_level=4)
        self.assertFalse(self.file.exists())
        self.play(LU.LevelUpController, [observation("leveluppnl_p")], [cmd("overview", "down")], current_level=4)
        self.assertIn("Duel II", self.prompts[0])
        self.play(LU.LevelUpController, [observation("leveluppnl_p")], [cmd("overview", "down")], current_level=3)
        self.assertNotIn("Duel II", self.prompts[0])

    def test_cancel_does_not_increment_level(self):
        self.play(LU.LevelUpController, [observation("leveluppnl_p"), observation(hud=True)],
                  [cmd("confirm", "esc")], current_level=2)
        self.assertFalse(self.file.exists())

    def test_positive_points_reopen_skill_panel(self):
        result = self.play(LU.LevelUpController, [observation("skchrgen_p", points=p) for p in (0, 2)],
                           [cmd("skills"), cmd("skills", "right")])
        self.assertNotIn("skills", result["choices"]["submitted"])
        self.assertNotIn("vérifier feats", self.prompts[-1])

    def test_new_native_values_beat_same_pixels_and_same_step(self):
        for controller in (CG.CharacterCreationController, LU.LevelUpController):
            result = self.play(controller, [observation("skchrgen_p", points=p, image=self.img)
                                            for p in range(22, 0, -1)], [cmd("skills", "right")] * 22)
            self.assertEqual(result["status"], "MAX_STEPS_REACHED")
            self.assertEqual(self.adapter.execute.call_count, 22)
            self.assertEqual(self.backend.chat_json.call_count, 22)

    def test_a_loop_gets_a_probe_before_giving_up(self):
        for ctrl in (CG.CharacterCreationController, LU.LevelUpController):
            result = self.play(ctrl, [observation("skchrgen_p", points=2, focus=i % 2) for i in range(30)],
                               [cmd(("skills", "attributes")[i % 2], "down") for i in range(30)])
            self.assertEqual(result["status"], "STAGE_STUCK")
            self.assertTrue(self.ctrl.progress.probed)
            self.assertEqual(self.ctrl.progress.last, "skills")
            self.assertTrue(any(c.kwargs["agent_name"] == "Sondeur" for c in self.backend.chat_json.call_args_list))

    def test_expired_menu_noise_and_local_changes(self):
        state = observation("skchrgen_p", points=3)["game_state"]
        noise = self.img.copy()
        noise.putpixel((15, 20), (255, 255, 255))
        self.assertEqual(perception.menu_check(state, {}, self.img, lambda: noise), "expired_verified")
        self.assertEqual(perception.menu_check(state, {}, self.img, lambda: self.img.point(lambda v: v+4)),
                         "expired_verified")
        ImageDraw.Draw(noise).rectangle((390, 201, 395, 214), fill="white")
        self.assertEqual(perception.menu_check(state, {}, self.img, lambda: noise), "image_changed")
        changed = observation("skchrgen_p", points=2)["game_state"]
        self.assertEqual(perception.menu_check(state, changed, self.img, self.img.copy), "controls_changed")
        self.assertTrue(perception.menu_changed(state, {}, self.img, lambda: None))

    def test_no_choice_from_failed_validation_or_target(self):
        memory = CharacterProgress({"current_level": 2, "feats_priority": ["Arme exotique"]}, self.file)
        memory.decide({}, cmd("feats", choice="Duel II", complete=True))
        self.assertIn("Duel II", memory.brief())
        self.assertNotIn("Arme exotique", memory.brief())
        self.assertEqual(memory.record["submitted"], [])
        memory.finish()
        self.assertFalse(self.file.exists())

    def test_invalid_file_ignored(self):
        self.file.write_text("{", encoding="utf-8")
        self.assertEqual(load_progress(self.file), {})
        self.assertEqual(LU.LevelUpController(Mock(), dry_run=True, progress_path=self.file).plan["current_level"], 2)

    def test_animation_tolerated_but_changed_digit_behind_it_rejected(self):
        def frame(offset, digit=False):
            frame = self.img.copy()
            draw = ImageDraw.Draw(frame)
            draw.rectangle((offset, 60, offset + 13, 75), fill="white")
            if digit:
                draw.rectangle((480, 321, 490, 337), fill="white")
            return frame

        gs = observation("skchrgen_p", points=3)["game_state"]
        for digit, expected in ((False, "expired_motion"), (True, "image_changed")):
            before, sample = frame(40), frame(48)
            take = Mock(side_effect=[frame(52, digit), frame(44, digit)])
            self.assertEqual(perception.menu_check(gs, {}, before, take, sample), expected)
        self.assertTrue(perception.menu_changed(gs, observation("message_box")["game_state"], before, before.copy))

    def test_dry_runs_do_not_share_live_memory(self):
        with patch("core.paths.RUNTIME_DIR", self.base):
            cg = CG.CharacterCreationController(Mock(), dry_run=True)
            lu = LU.LevelUpController(Mock(), dry_run=True)
            self.assertIsNone(cg.progress_path)
            self.assertIsNone(lu.progress_path)

    def test_old_confirm_then_cancel_does_not_increment_level(self):
        self.play(LU.LevelUpController, [observation("leveluppnl_p"), observation("leveluppnl_p"), observation(hud=True)],
                  [cmd("confirm"), cmd("confirm", "esc")], current_level=2)
        self.assertFalse(self.file.exists())

    def test_alternate_character_does_not_overwrite_prior_choices(self):
        self.play(CG.CharacterCreationController, [observation("ftchrgen_p"), observation(hud=True)],
                  [cmd("feats", choice="Duel II", complete=True)], archetype="guardian_melee")
        before = self.file.read_bytes()
        self.play(LU.LevelUpController, [observation("leveluppnl_p"), observation(hud=True)],
                  [cmd("confirm")], archetype="consular_force")
        self.assertNotIn("Duel II", self.prompts[0])
        self.assertEqual(before, self.file.read_bytes())

    def test_expiration_in_both_controllers_with_simulated_driver(self):
        for ctrl in (CG.CharacterCreationController, LU.LevelUpController):
            driver = Mock()
            driver.resolve_remote_url.return_value = None
            driver.find_kotor2_window.return_value = {"width": 1024, "height": 768}
            driver.detect_ui_mode.return_value = "CHARGEN" if ctrl is CG.CharacterCreationController else "MODAL_GUI"
            first = observation("skchrgen_p", points=3)["game_state"]
            driver.read_game_state.side_effect = [first, observation()["game_state"]]
            noise = self.img.copy()
            noise.putpixel((11, 12), (121, 209, 250))
            driver.capture_crop_hd.side_effect = [self.img, self.img.copy(), noise]
            driver.do_press.return_value = {"ok": True}
            backend = Mock(last_profile={})
            backend.chat_json.return_value = cmd("skills", "right")
            with patch.dict(sys.modules, {"kotor2_driver": driver}):
                controller = ctrl(backend, max_steps=1, progress_path=self.file)
                controller.run()
            driver.do_press.assert_called_once()
            backend.chat_json.assert_called_once()
            self.assertIn("points restants=3", backend.chat_json.call_args.kwargs["user_text"])
            if ctrl is LU.LevelUpController:
                self.assertEqual(controller.checks[-1]["menu_check"], "expired_verified")
            else:
                log = [json.loads(line) for line in controller._log_path.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(next(e["menu_check"] for e in log if e["event"] == "decision"),
                                 "expired_verified")
