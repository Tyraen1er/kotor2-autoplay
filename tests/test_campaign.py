"""Régressions hors jeu. Toutes les entrées sont simulées, y compris les sondes."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

for p in (Path(__file__).parent, Path(__file__).resolve().parents[1] / "driver"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import isolated_runtime  # noqa: F401
from PIL import Image, ImageDraw

from core import basalt_manager, perception, procedures
from core.campaign import Campaign, snapshot, verify
from core.specialist_runner import load_nest_module
from core.ui_knowledge import UIKnowledge, screen_signature
from driver import _telemetry as telemetry


HUD = dict(fresh=True, module="101PER", ingame=True, leader_valid=True, hud_visible=True,
           paused=True, pause_mask=2, x=10.0, y=5.0, hp=40, max_hp=42, combat=False,
           dlg_active=False, target_valid=True, target_id="31", target_hp=20)
PRESS = {"action": "press", "args": {"key": "e"}}
INTERACT = {"action": "press", "args": {"key": "r"}}
STEP = {"action": "step", "args": {"duration": 1.0}}
DONE = {"actions": [{"action": "done"}]}


def image_at(n):
    img = Image.new("RGB", (320, 240), "#111111")
    y = 30 + 28 * n
    ImageDraw.Draw(img).rectangle((68, y, 132, y + 9), fill="white")
    return img


class TestCampaign(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.state = dict(HUD)
        self.pilot = SimpleNamespace(
            sessions_dir=self.base,
            observe=lambda: dict(game_state=self.state.copy(), ui_mode="HUD_INGAME", image=image_at(0)),
            get_state=lambda: self.state.copy(),
            execute=Mock(return_value={"ok": True}),
        )
        self.backend = Mock(last_profile={})
        self.player = load_nest_module("Joueur", "content/player_agent.py")

    def turn(self, steps=1, seq=1):
        return self.player.run_player_turn(self.backend, session_id="run", next_seq=seq,
                                           max_steps=steps, driver_adapter=self.pilot,
                                           continuous=True, dry_run=True)

    def test_space_wait_is_a_single_verified_resume_under_thinking_pause(self):
        actions = [{"action": "press", "args": {"key": "space", "repeat": 1, "hold": 0.08}},
                   {"action": "wait", "args": {"seconds": 1}}]
        self.backend.chat_json.side_effect = [{"actions": actions, "expected_result": "ui_changed"}, DONE]
        self.pilot.execute.return_value = {"ok": True, "world_ran": True}
        self.player.run_player_turn(
            self.backend, session_id="run", next_seq=13, max_steps=2, driver_adapter=self.pilot,
            continuous=True, dry_run=True, tactics_memory=Mock(),
            input_report={"from_nest": "Resolveur", "incident_id": "pause", "directive_ttl_steps": 4,
                          "directive": "Lever la pause avec Espace et attendre. Ne lance pas R."})
        self.pilot.execute.assert_called_once_with("step", {"duration": 1.0})
        prompt = self.backend.chat_json.call_args.kwargs["user_text"]
        self.assertIn("world_resumed [observed]", prompt)
        self.assertIn("Reprise confirmée", prompt)
        self.assertIn("Ne lance pas R", prompt)
        self.assertEqual(actions[0]["action"], "press")

    def test_pause_resume_requires_evidence(self):
        a = snapshot(dict(HUD, tick=100, unpaused_samples=397), "HUD_INGAME")
        for new, result in [(397, "unknown"), (0, "unknown"), (407, "observed")]:
            b = dict(a, tick=5000, unpaused_samples=new)
            self.assertEqual(verify("world_resumed", a, b, False), result)
        for override in (dict(fresh=False), dict(module="other")):
            self.assertEqual(verify("world_resumed", a, dict(b, **override), False), "unknown")
        self.assertEqual(verify("world_resumed", dict(a, pause_mask=6), b, False), "unknown")

    def test_unsafe_space_never_reaches_driver(self):
        space = {"action": "press", "args": {"key": "space"}}
        self.assertEqual(self.player._resume_duration([space], HUD, "HUD_INGAME"), 1.0)
        self.assertEqual(self.player._resume_duration(
            [space, {"action": "wait", "args": {"seconds": 30}}], HUD, "HUD_INGAME"), 2.0)
        for changes in (dict(age_s=1), dict(fresh=False), dict(pause_mask=6), dict(_popup_ok=True),
                        dict(leader_valid=False), dict(paused=False, pause_mask=0), dict(dlg_active=True)):
            self.assertIsNone(self.player._resume_duration([space], dict(HUD, **changes), "HUD_INGAME"))
        self.assertIsNone(self.player._resume_duration([space], HUD, "TERMINAL"))
        self.state.update(pause_mask=6)
        self.backend.chat_json.return_value = {"actions": [space, INTERACT]}
        self.turn()
        self.pilot.execute.assert_not_called()

    def test_console_cancels_step_and_confirms_ui_without_fresh_hud(self):
        self.backend.chat_json.return_value = {"actions": [INTERACT, STEP], "expected_result": "dialogue_opened"}
        frozen = dict(self.state, fresh=False, age_s=93)
        self.pilot.get_state = Mock(side_effect=[self.state.copy(), {"game_state": frozen, "ui_mode": "TERMINAL"}])
        self.turn()
        self.pilot.execute.assert_called_once_with("press", {"key": "r"})
        mem = Campaign("run", self.base)
        self.assertEqual(mem.observe(frozen, "TERMINAL", "")["result"], "observed")
        self.assertIn("ui_changed [observed]", mem.brief())

    def test_console_is_not_character_creation_or_a_pause_error(self):
        from driver._vision_ui import detect_ui_mode
        console = Image.new("RGB", (1024, 768))
        draw = ImageDraw.Draw(console)
        for y in (80, 291, 337, 548):
            draw.rectangle((166, y, 860, y + 3), fill=(64, 156, 188))
        frozen = dict(self.state, fresh=False, age_s=94)
        for state in (self.state, frozen):
            self.assertEqual(detect_ui_mode(state, console), "TERMINAL")
        self.assertNotEqual(detect_ui_mode(frozen, Image.new("RGB", console.size, "cyan")), "TERMINAL")
        self.assertNotEqual(detect_ui_mode(dict(frozen, ingame=False), console), "TERMINAL")
        changed = console.copy()
        draw = ImageDraw.Draw(changed)
        draw.rectangle((899, 82, 915, 98), fill="white")
        self.assertTrue(perception.same_terminal_image(console, changed))
        draw.rectangle((260, 350, 280, 362), fill="white")
        self.assertFalse(perception.same_terminal_image(console, changed))
        self.backend.chat_json.return_value = {"actions": [INTERACT, STEP, PRESS]}
        self.pilot.execute.side_effect = [{"ok": True}, RuntimeError("Pause non confirmée")]
        self.pilot.get_state = Mock(side_effect=[self.state.copy(), self.state.copy(),
                                                {"game_state": frozen, "ui_mode": "TERMINAL"}])
        self.turn()
        self.assertEqual(self.pilot.execute.call_count, 2)
        mem = Campaign("run", self.base)
        self.assertEqual(mem.observe(frozen, "TERMINAL", "")["result"], "observed")

    def test_mistral_vision_payloads_and_budget(self):
        import base64
        import io

        img = Image.new("RGB", (1024, 768), "navy")
        backend = basalt_manager.BasaltHTTPBackend(base_url="http://127.0.0.1:8080")
        response = Mock(status_code=200)
        response.json.return_value = {"choices": [{"message": {"content": '{"actions":[]}'}}]}
        probe = load_nest_module("Sondeur", "content/probe_agent.py")
        dialog = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
        chargen = load_nest_module("Joueur", "content/chargen_controller.py")
        levelup = load_nest_module("Joueur", "content/levelup_controller.py")
        shot = self.base / "shot.png"
        img.save(shot)
        with patch.object(backend._session, "post", return_value=response) as post:
            self.player._call_backend_json(backend, "sys", "txt", img)
            chargen.CharacterCreationController._call_backend(SimpleNamespace(backend=backend), "txt", img)
            levelup.LevelUpController._call_backend(SimpleNamespace(backend=backend), "txt", img)
            probe._call_backend(backend, "sys", "txt", img)
            backend.chat_json("sys", "txt", agent_name="Resolveur", image_path=shot)
            self.assertEqual(post.call_count, 5)
            for call, tokens in zip(post.call_args_list, [4096, 4096, 4096, 8192, 8192]):
                self.assertEqual(call.kwargs["timeout"], 1800)
                data = call.kwargs["json"]
                self.assertEqual((data["reasoning_effort"], data["max_tokens"]), ("max", tokens))
                url = data["messages"][-1]["content"][-1]["image_url"]["url"]
                self.assertTrue(url.startswith("data:image/png;base64,"))
                with Image.open(io.BytesIO(base64.b64decode(url.split(",")[1]))) as decoded:
                    self.assertEqual((decoded.format, decoded.size), ("PNG", (1024, 768)))
            backend.chat_json("sys", "txt", max_tokens=123, reasoning_effort="high")
            data = post.call_args.kwargs["json"]
            self.assertEqual((data["reasoning_effort"], data["max_tokens"]), ("high", 123))
        self.assertEqual(dialog._encode_image_b64(img)[0], "image/png")
        self.assertEqual(self.player._normalize_ref_coords_1024(512, 384, {"space": "image"}), (512, 384))

    def test_outcome_survives_relay_and_goes_to_player(self):
        self.backend.chat_json.side_effect = [
            {"subgoal": "Ouvrir le sas", "intent": "avancer", "expected_result": "moved",
             "actions": [PRESS, PRESS]}, DONE]
        self.assertEqual(self.turn().to_nest, "Joueur")
        self.assertEqual(self.pilot.execute.call_count, 2)
        self.state["x"] += 1
        self.turn(seq=2)
        prompt = self.backend.chat_json.call_args.kwargs["user_text"]
        self.assertIn("Ouvrir le sas", prompt)
        self.assertIn("moved [observed]", prompt)
        self.assertNotIn("Ouvrir le sas", Campaign("other", self.base).brief())

    def test_two_missed_effects_escalate_with_evidence(self):
        # Une reprise réellement confirmée entre les deux mesures permet de conclure.
        self.backend.chat_json.return_value = {"expected_result": "dialogue_opened", "actions": [INTERACT, STEP]}
        self.pilot.execute.side_effect = lambda name, args: {"ok": True, "world_ran": name == "step"}
        result = self.turn(3)
        self.assertEqual(result.to_nest, "Resolveur")
        self.assertIn("dialogue_opened [not_observed]", result.reason)
        self.assertEqual(self.pilot.execute.call_count, 4)

    def test_paused_batch_is_deferred_across_hops(self):
        self.state["tick"] = 100
        self.backend.chat_json.side_effect = [
            {"actions": [PRESS, INTERACT], "expected_result": "dialogue_opened"},
            {"actions": [STEP]}, DONE,
        ]
        self.pilot.execute.side_effect = lambda name, args: {"ok": True, "world_ran": name == "step"}
        self.turn()
        self.assertEqual([x.args[1]["key"] for x in self.pilot.execute.call_args_list], ["e", "r"])
        self.state["tick"] += 300
        self.turn(seq=2)
        self.assertIn("pending", self.backend.chat_json.call_args.kwargs["user_text"])
        self.assertEqual(Campaign("run", self.base).data["failures"], 0)
        self.state.update(tick=1200, dlg_active=True)
        self.turn(seq=3)
        mem = Campaign("run", self.base)
        self.assertEqual(len(mem.data["attempts"]), 1)
        self.assertEqual(mem.data["attempts"][0]["result"], "observed")
        self.assertNotIn("pending", mem.data)

    def test_no_false_escalation_when_tick_advances_in_pause(self):
        self.backend.chat_json.return_value = {"actions": [INTERACT], "expected_result": "dialogue_opened"}
        for seq in range(1, 4):
            self.state["tick"] = 200 * seq
            self.assertEqual(self.turn(seq=seq).to_nest, "Joueur")
        self.assertEqual(Campaign("run", self.base).data["failures"], 0)

    def test_world_time_is_independent_of_windows_tick(self):
        before = snapshot(dict(HUD, tick=100, unpaused_samples=10), "HUD_INGAME")
        paused = dict(before, tick=300)
        for key in ("dialogue_opened", "module_changed", "moved", "target_damaged"):
            self.assertEqual(verify(key, before, paused, False), "unknown")
            self.assertEqual(verify(key, before, dict(paused, unpaused_samples=11), False), "not_observed")
        self.assertEqual(verify("moved", before, dict(paused, x=13), False), "observed")
        self.assertEqual(verify("target_changed", before, dict(paused, target="41"), False), "observed")
        self.assertEqual(verify("combat_ended", dict(before, combat=True), dict(paused, combat=True), False), "unknown")

    def test_movement_before_interaction_does_not_count_as_unpause_after_it(self):
        self.state.update(tick=100, unpaused_samples=10)
        nav = {"action": "navigate", "args": {"target": "terminal"}}
        self.backend.chat_json.return_value = {"actions": [nav, PRESS, INTERACT],
                                               "expected_result": "dialogue_opened"}

        def execute(name, args):
            if name == "navigate":
                self.state.update(x=14, tick=500, unpaused_samples=12)
                return {"ok": True, "world_ran": True, "stop_reason": "ARRIVED",
                        "goal": {"kind": "placeable", "tag": "terminal"}}
            return {"ok": True}

        self.pilot.execute.side_effect = execute
        self.turn()
        self.assertEqual(self.pilot.execute.call_count, 3)
        mem = Campaign("run", self.base)
        self.assertEqual(mem.data["pending"]["x"], 10)
        result = mem.observe(dict(self.state, tick=700), "HUD_INGAME", "")
        self.assertEqual(result["result"], "pending")
        result = mem.observe(dict(self.state, tick=900, unpaused_samples=13), "HUD_INGAME", "")
        self.assertEqual(result["result"], "not_observed")

    def test_dialogue_interrupting_step_still_confirms_interaction(self):
        self.state["tick"] = 100
        self.backend.chat_json.return_value = {"actions": [INTERACT, STEP, PRESS],
                                               "expected_result": "dialogue_opened"}

        def execute(name, args):
            if name == "step":
                self.state.update(tick=500, dlg_active=True, hud_visible=False)
                raise RuntimeError("HUD_HIDDEN")
            return {"ok": True}

        self.pilot.execute.side_effect = execute
        self.turn()
        self.assertEqual(self.pilot.execute.call_count, 2)
        mem = Campaign("run", self.base)
        self.assertEqual(mem.observe(self.state, "DIALOGUE_OR_CUTSCENE", "")["result"], "observed")

    def test_batch_stops_on_failed_observation(self):
        self.backend.chat_json.return_value = {"actions": [PRESS, INTERACT], "expected_result": "dialogue_opened"}
        self.pilot.get_state = Mock(side_effect=[HUD, RuntimeError("capture indisponible")])
        self.turn()
        self.pilot.execute.assert_called_once_with("press", {"key": "e"})
        self.assertEqual(Campaign("run", self.base).data["attempts"][0]["result"], "interrupted")

    def test_batch_stops_on_forced_pause(self):
        self.backend.chat_json.return_value = {"actions": [PRESS, INTERACT], "expected_result": "dialogue_opened"}
        self.pilot.get_state = Mock(side_effect=[HUD, dict(HUD, pause_mask=6)])
        self.turn()
        self.pilot.execute.assert_called_once_with("press", {"key": "e"})
        self.assertNotIn("pending", Campaign("run", self.base).data)

    def test_partial_batch_does_not_create_failure(self):
        self.backend.chat_json.return_value = {"actions": [PRESS, INTERACT], "expected_result": "dialogue_opened"}
        self.pilot.execute.return_value = {"ok": False, "error": "refused"}
        self.turn()
        self.pilot.execute.assert_called_once()
        data = Campaign("run", self.base).data
        self.assertNotIn("pending", data)
        self.assertEqual(data["attempts"][0]["result"], "error")

    def test_batch_cancels_followup_if_screen_changed(self):
        self.backend.chat_json.return_value = {"actions": [INTERACT, STEP], "expected_result": "dialogue_opened"}
        self.pilot.get_state = Mock(side_effect=[HUD, dict(HUD, dlg_active=True)])
        self.turn()
        self.pilot.execute.assert_called_once_with("press", {"key": "r"})
        self.assertNotIn("pending", Campaign("run", self.base).data)

    def test_unknown_not_failure_and_no_false_target_credit(self):
        a = snapshot(dict(HUD, tick=23), "HUD_INGAME")
        for updates in (dict(tick=23), dict(fresh=False), dict(target_id="32"), dict(target_id=None)):
            b = snapshot(dict(HUD, target_hp=5, **updates), "HUD_INGAME")
            self.assertEqual(verify("target_damaged", a, b, False), "unknown")
        b = snapshot(dict(HUD, target_hp=5, tick=24), "HUD_INGAME")
        self.assertEqual(verify("target_damaged", a, b, False), "observed")

    def test_v3_target_switch_requires_evidence(self):
        src = dict(HUD, target_id=None, target_name="Droïde")
        a = snapshot(src, "HUD_INGAME")
        b = snapshot(dict(src, target_hp=5), "HUD_INGAME")
        self.assertEqual(verify("target_changed", a, b, False), "unknown")
        self.assertEqual(verify("target_damaged", a, b, False), "unknown")
        c = snapshot(dict(src, target_name="Terminal"), "HUD_INGAME")
        self.assertEqual(verify("target_changed", a, c, False), "observed")

    def test_solver_receives_attempts_through_handoff(self):
        # Une reprise réellement confirmée entre les deux mesures permet de conclure.
        self.backend.chat_json.return_value = {"expected_result": "dialogue_opened", "actions": [INTERACT, STEP]}
        self.pilot.execute.side_effect = lambda name, args: {"ok": True, "world_ran": name == "step"}
        report = self.turn(3)
        solver = load_nest_module("Resolveur", "content/solver_agent.py")
        self.backend.chat_json.return_value = {"decision": "resume_player", "directive": "Changer de cible"}
        solver.run_solver_turn(backend=self.backend, input_report=report, session_id=report.session_id,
                               next_seq=2, dry_run=True)
        text = self.backend.chat_json.call_args.kwargs["user_text"]
        self.assertIn("MÉMOIRE DE CAMPAGNE", text)
        self.assertGreaterEqual(text.count("dialogue_opened [not_observed]"), 2)

    def test_no_memory_written_for_stale_decision(self):
        self.backend.chat_json.return_value = {"intent": "Cibler la porte", "actions": [PRESS]}
        self.pilot.get_state = lambda: dict(self.state, target_id="999")
        self.turn()
        self.assertNotIn("intent", Campaign("run", self.base).data)
        self.pilot.execute.assert_not_called()

    def test_module_review_stays_in_player_and_costs_no_extra_call(self):
        memory = Campaign("run", self.base)
        memory.observe(HUD, "HUD_INGAME", "")
        self.state["module"] = "102PER"
        self.backend.chat_json.return_value = {"subgoal": "Examiner la zone", "actions": [PRESS]}
        self.assertEqual(self.turn(seq=2).to_nest, "Joueur")
        self.backend.chat_json.assert_called_once()
        self.assertIn("RÉÉVALUATION DU PLAN", self.backend.chat_json.call_args.kwargs["user_text"])
        self.assertNotIn("review", Campaign("run", self.base).data)

    def test_quest_changes_and_load_invalidation(self):
        mem = Campaign("run", self.base)
        quest = {"Tag": "quest1", "Name": "Enquête", "State": 1, "Text": "Lire le journal"}
        mem.quests([quest])
        self.assertNotIn("review", mem.data)
        mem.quests([dict(quest, State=2)])
        self.assertIn("Enquête (2)", mem.brief())
        self.assertIn("review", mem.data)
        mem.reset_after_load()
        self.assertNotIn("Enquête", mem.brief())
        mem.attempt("press", "quest_updated", HUD, "HUD_INGAME", "executed")
        self.assertEqual(mem.observe(HUD, "HUD_INGAME", "Journal mis à jour")["result"], "observed")

    def test_mistral_cannot_create_engine_facts(self):
        mem = Campaign("run", self.base)
        mem.plan({"facts": ["fake"], "intent": "x"*600, "hypothesis": ["bad"]})
        self.assertNotIn("fake", mem.brief())
        self.assertLess(len(mem.brief()), 200)
        for i in range(10):
            mem.attempt(f"press {i}", "", HUD, "HUD_INGAME", "executed")
            mem.observe(HUD, "HUD_INGAME", f"Feedback {i}")
        self.assertEqual(len(mem.data["attempts"]), 5)
        self.assertEqual(len(mem.data["facts"]), 6)

    def test_exploration_always_has_image(self):
        self.backend.chat_json.side_effect = [{"actions": [PRESS]}, DONE]
        self.turn(2)
        self.assertEqual([bool(x.kwargs["image_b64"]) for x in self.backend.chat_json.call_args_list], [True, True])

    def test_ocr_off_by_default(self):
        with patch.dict(os.environ, KOTOR2_OCR="0"), patch.object(perception.subprocess, "run") as run:
            del os.environ["KOTOR2_OCR"]
            self.assertEqual(perception.ocr_hint(image_at(0)), "")
            run.assert_not_called()

    @patch.dict(os.environ, KOTOR2_ALWAYS_VISION="0")
    def test_text_to_vision_never_executes_blind_click(self):
        self.state["combat"] = True
        self.pilot.observe = lambda: dict(game_state=self.state, ui_mode="HUD_INGAME",
                                          image=image_at(0), combat_log_diff="Dégâts reçus")
        self.backend.chat_json.side_effect = [{"actions": [PRESS]}, {"actions": [
            {"action": "click", "args": {"x": 4, "y": 2}}]}, DONE]
        self.turn(2)
        self.assertEqual([bool(x.kwargs["image_b64"]) for x in self.backend.chat_json.call_args_list],
                         [True, False, True])
        self.pilot.execute.assert_called_once_with("press", {"key": "e"})

    def test_manual_on_demand(self):
        self.backend.chat_json.side_effect = [{"need_manual": True}, DONE]
        self.turn()
        first, second = self.backend.chat_json.call_args_list
        self.assertNotIn("Manuel de référence", first.kwargs["system_prompt"])
        self.assertIn("Manuel de référence", second.kwargs["user_text"])
        self.pilot.execute.assert_not_called()

    def test_v4_signals_and_truncation(self):
        path = self.base / "state"
        raw = ("tick=1000\ntelemetry_version=4\ningame=1\nleader_valid=0\ntarget_valid=1\n"
               "target_id=2147491842\ntarget_name=Droïde\ntarget_x_mm=300\ntarget_y_mm=9\n"
               "target_hp=10\ntarget_hp_max=20\npaused=1\npause_mask=2\nsolo=0\nhud_visible=0\n"
               "gui_panels=4\nmodule=101PER\ncombat=0\nunpaused_samples=29\ndlg_active=1\n"
               "dlg_kind=2\ndlg_reply_count=0\ndlg_text=Bonjour\ndlg_speaker=\nsnapshot_tick=1000\n").encode("cp1252")
        path.write_bytes(raw)
        facade = SimpleNamespace(GAME_STATE_FILE=path, _tick_ms=lambda: 1200)
        with patch.object(telemetry, "_facade", return_value=facade):
            gs = telemetry.read_game_state()
        self.assertEqual(gs["target_id"], "2147491842")
        self.assertEqual(gs["unpaused_samples"], 29)
        self.assertEqual(gs["dlg_kind"], "terminal")
        ctrl = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
        self.assertTrue(ctrl.is_terminal_or_puzzle_state(gs))
        for bad in (raw[:-1], raw.split(b"snapshot_tick")[0], raw.replace(b"snapshot_tick=1000", b"snapshot_tick=800"),
                    raw.replace(b"telemetry_version=4\n", b"").split(b"snapshot_tick")[0],
                    raw.replace(b"2147491842", b"0"), raw.replace(b"samples=29", b"samples=-1"),
                    raw.replace(b"dlg_kind=2", b"dlg_kind=3"), raw.replace(b"reply_count=0", b"reply_count=2")):
            self.assertFalse(telemetry._snapshot_fields(bad))
        legacy = b"tick=1000\ningame=0\nleader_valid=0\ntarget_valid=0\n"
        self.assertTrue(telemetry._snapshot_fields(legacy))
        self.assertTrue(telemetry._snapshot_fields(legacy + b"telemetry_version=4\nsnapshot_tick=1000\n"))

    def test_changed_focus_discards_chargen_decision(self):
        cg = load_nest_module("Joueur", "content/chargen_controller.py")
        menu = dict(screen_id="skills", focus="security", controls=[{"id": "security"}, {"id": "repair"}])
        state = dict(ingame=False, fresh=True, menu=menu)
        self.pilot.observe = lambda: dict(game_state=state, ui_mode="CHARGEN", image=image_at(0))
        self.pilot.peek_state = lambda: dict(state, menu=dict(menu, focus="repair"))
        self.backend.chat_json.return_value = {"step": "skills", "actions": [PRESS]}
        cg.CharacterCreationController(self.backend, max_steps=1, driver_adapter=self.pilot,
                                       sessions_dir=self.base, dry_run=True).run()
        self.assertTrue(self.backend.chat_json.call_args.kwargs["image_b64"])
        self.pilot.execute.assert_not_called()

    def test_chargen_ignores_press_if_game_started_during_inference(self):
        cg = load_nest_module("Joueur", "content/chargen_controller.py")
        self.pilot.observe = lambda: dict(game_state={"ingame": False}, ui_mode="CHARGEN")
        self.pilot.peek_state = lambda: HUD
        self.backend.chat_json.return_value = {"step": "skills", "actions": [PRESS]}
        cg.CharacterCreationController(self.backend, max_steps=1, driver_adapter=self.pilot,
                                       sessions_dir=self.base, dry_run=True).run()
        self.pilot.execute.assert_not_called()

    @patch.dict(os.environ, KOTOR2_ALWAYS_VISION="0")
    def test_only_documented_combat_can_skip_image(self):
        for changed in ({}, {"target_valid": False}, {"paused": False}, {"fresh": False}, {"dlg_active": True}):
            state = dict(HUD, combat=True)
            state.update(changed)
            for mode in ("CHARGEN", "MODAL_GUI", "HUD_INGAME"):
                ok = perception.text_ready(state, mode, 2, combat_diff="hit", uncertain=False)
                self.assertEqual(ok, mode == "HUD_INGAME" and not changed)
        for combat, diff in ((False, "hit"), (True, "  ")):
            self.assertFalse(perception.text_ready(dict(HUD, combat=combat), "HUD_INGAME", 2,
                                                   combat_diff=diff, uncertain=False))

    def test_profile_requires_one_request(self):
        before = {"requests": 12, "prompt_ms": 125.0, "reused": 23}
        for delta in (0, 1, 2):
            after = dict(before, requests=12+delta, prompt_ms=250, reused=91)
            with patch.object(basalt_manager, "_counters", return_value=after):
                stats = basalt_manager._profile(before, {}, 0, False)
            self.assertEqual(stats.get("reused"), 68 if delta == 1 else None)


class TestProcedures(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.knowledge = UIKnowledge(Path(temp.name) / "ui.json")
        self.img = image_at(0)
        self.keys = []
        self.probe = SimpleNamespace(capture=lambda: self.img, mode=lambda img: "CHARGEN", probe=self.press)
        self.sid = self.knowledge.ensure_screen(self.img)[0]["id"]
        self.proposal = dict(keys=["down", "down"], effect="aller au troisième choix")

    def press(self, key):
        self.keys.append(key)
        self.img = image_at(len(self.keys))
        return {"ok": True, "change": {"changed_cells": 4}, "after_image": self.img}

    def teach(self):
        sondeur = load_nest_module("Sondeur", "content/probe_agent.py")
        backend = Mock()
        backend.chat_json.side_effect = [
            {"next_key": "down"}, {"next_key": "down"},
            {"done": True, "procedure": self.proposal, "learned": [{"key": "down", "effect": "ligne suivante"}]}]
        res = sondeur.explore_screen(backend, objective="Sélectionner un choix", probe_driver=self.probe,
                                      knowledge=self.knowledge, max_probes=3)
        self.assertEqual(res["status"], "RESOLVED")
        self.assertIn("procedure", res["knowledge_text"])
        self.keys.clear()
        self.img = image_at(0)
        return self.knowledge.get(self.sid)["procedures"][0]["id"]

    def test_remote_probe_reuses_after_frame(self):
        from driver import _vision_ui as ui
        from driver import kotor2_driver_server as server
        name = self.teach()
        self.probe.capture = Mock(return_value=image_at(0))

        def post(url, json, timeout):
            result = self.press(json["key"])
            result["comparison_image"] = image_at(3)
            server._encode_probe_images(result, include_after=json["include_after"])
            self.assertNotIn("after_image", result)
            return Mock(json=lambda: result)

        self.probe.probe = lambda key: ui.probe_key(key, remote_url="http://test.invalid")
        with patch.object(ui.requests, "post", side_effect=post) as http:
            self.assertTrue(procedures.replay(self.knowledge, name, "CHARGEN", self.probe)["ok"])
            self.assertEqual(http.call_count, 2)
        self.probe.capture.assert_called_once()
        legacy = dict(after_image=self.img, comparison_image=self.img)
        server._encode_probe_images(legacy, include_after=False)
        self.assertEqual(set(legacy), {"comparison_png_b64"})

    def test_measured_sequence_replayed(self):
        name = self.teach()
        self.assertTrue(procedures.replay(self.knowledge, name, "CHARGEN", self.probe)["ok"])
        self.assertEqual(self.keys, ["down", "down"])

    def test_context_and_intermediate_effect_guard(self):
        name = self.teach()
        self.assertFalse(procedures.replay(self.knowledge, name, "HUD_INGAME", self.probe)["ok"])
        self.img = image_at(1)
        self.assertFalse(procedures.replay(self.knowledge, name, "CHARGEN", self.probe)["ok"])
        self.assertEqual(self.keys, [])
        self.img = image_at(0)
        self.probe.probe = Mock(return_value=dict(ok=True, change=dict(changed_cells=6), after_image=image_at(3)))
        self.assertFalse(procedures.replay(self.knowledge, name, "CHARGEN", self.probe)["ok"])
        self.probe.probe.assert_called_once()

    def test_no_invented_or_sensitive_steps(self):
        trace = [dict(key="enter", screen=self.sid, before=screen_signature(image_at(0)),
                      after=screen_signature(image_at(1)))]
        for keys in (["enter"], ["down"], ["up"] * 4):
            self.assertFalse(procedures.learn(self.knowledge, self.sid, dict(self.proposal, keys=keys), trace))

    def test_stop_after_first_probe(self):
        name = self.teach()
        self.probe.probe = Mock(return_value={"status_code": 423})
        self.assertTrue(procedures.replay(self.knowledge, name, "CHARGEN", self.probe)["stopped"])
        self.probe.probe.assert_called_once()
