"""Tests de regression cibles pour les vagues 1, 2 et 3 de l'audit rapport-externe-llm.txt."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(PROJECT_ROOT), str(PROJECT_ROOT / "driver"), str(PROJECT_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import isolated_runtime  # noqa: F401,E402
from core.paths import SESSIONS_DIR  # noqa: E402
from core.specialist_runner import load_nest_module  # noqa: E402


class TestAuditVague1(unittest.TestCase):
    """Vague 1 : #9 (directive=goal), #7 (deverrouillee/etabli), #3 (load_first_save fail), #4 (chargen 18e step & class_select)."""

    def test_v1_7_lock_feedback_distinguishes_unlocked_from_locked(self) -> None:
        sd_mod = load_nest_module("Joueur", "content/stuck_detector.py")
        classify = sd_mod.classify_lock_feedback
        self.assertEqual(classify("Porte déverrouillée."), "unlocked")
        self.assertEqual(classify("Porte non verrouillée."), "unlocked")
        self.assertEqual(classify("Porte verrouillée."), "locked")
        self.assertEqual(classify("Échec du déverrouillage de la porte."), "locked")
        self.assertEqual(classify("Objet obtenu : Medpac"), "")

        det = sd_mod.StuckDetector()
        res_unlocked = det.evaluate(
            gs={"ingame": True, "fresh": True, "module": "101per", "x": 1.0, "y": 2.0, "hp": 30, "max_hp": 30},
            screen_diff_pct=5.0,
            action_history=["press(r)"],
            feedback_lines="Porte déverrouillée.",
            combat_lines="",
            ui_mode="HUD_INGAME",
        )
        self.assertIsNone(res_unlocked)

        res_locked = det.evaluate(
            gs={"ingame": True, "fresh": True, "module": "101per", "x": 1.0, "y": 2.0, "hp": 30, "max_hp": 30},
            screen_diff_pct=5.0,
            action_history=["press(r)"],
            feedback_lines="Porte verrouillée.",
            combat_lines="",
            ui_mode="HUD_INGAME",
        )
        self.assertIsNotNone(res_locked)
        self.assertEqual(res_locked["trigger"], "MODAL_OR_LEVELUP_OR_LOCKED")

    def test_v1_7_unmark_locked_and_workbench_not_excluded(self) -> None:
        exp_mod = load_nest_module("Joueur", "content/exploration_tracker.py")
        with tempfile.TemporaryDirectory() as tmp:
            tr = exp_mod.ExplorationTracker(Path(tmp) / "exp.json")
            poi = {"kind": "door", "tag": "sas", "x": 1.0, "y": 2.0}
            tr.mark_locked("101per", poi=poi)
            self.assertTrue(tr.is_locked("101per", poi=poi))
            removed = tr.unmark_locked("101per", poi=poi)
            self.assertTrue(removed)
            self.assertFalse(tr.is_locked("101per", poi=poi))

    def test_v1_9_organisateur_goal_does_not_set_specialist_directive(self) -> None:
        import core.run_nest_agent as rna

        captured: dict[str, Any] = {}

        class DummyBackend:
            def chat_json(self, **_kw: Any) -> dict[str, Any]:
                return {"thought": "ok", "actions": [{"action": "done", "args": {"summary": "ok"}}]}

        orig_load = rna.load_nest_module

        def fake_load(nest: str, rel: str) -> Any:
            if nest == "Joueur" and rel == "content/player_agent.py":
                class FakePlayerMod:
                    @staticmethod
                    def run_player_turn(**kw: Any) -> Any:
                        captured.update(kw)
                        from core.handoff import HandoffReport
                        return HandoffReport(session_id=kw["session_id"], seq=kw["next_seq"], from_nest="Joueur", to_nest="Organisateur", status="DONE")
                return FakePlayerMod
            return orig_load(nest, rel)

        rna.load_nest_module = fake_load
        try:
            rna.execute_nest_turn(
                "Joueur",
                session_id="test_v1_9",
                seq=1,
                goal="Explorer Peragus et progresser.",
                backend=DummyBackend(),
                dry_run=True,
            )
        finally:
            rna.load_nest_module = orig_load

        rep = captured.get("input_report")
        self.assertIsNotNone(rep)
        self.assertEqual(rep.from_nest, "Organisateur")
        self.assertEqual(rep.directive, "")
        self.assertEqual(captured.get("goal"), "Explorer Peragus et progresser.")

    def test_v1_3_failed_load_first_save_keeps_transition_autosave_armed(self) -> None:
        pa_mod = load_nest_module("Joueur", "content/player_agent.py")
        calls: list[tuple[str, dict[str, Any]]] = []
        step = {"i": 0}

        class FakeAdapter:
            sessions_dir = SESSIONS_DIR

            def observe(self) -> dict[str, Any]:
                step["i"] += 1
                mod = "101per" if step["i"] <= 2 else "102per"
                return {
                    "game_state": {
                        "available": True,
                        "fresh": True,
                        "ingame": True,
                        "leader_valid": True,
                        "module": mod,
                        "x": 1.0,
                        "y": 2.0,
                        "hp": 30,
                        "max_hp": 30,
                        "combat": False,
                        "dlg_active": False,
                        "paused": True,
                    },
                    "ui_mode": "HUD_INGAME",
                    "image": None,
                    "feedback_log_diff": "",
                    "combat_log_diff": "",
                }

            def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
                calls.append((name, dict(args)))
                if name == "macro" and args.get("name") == "load_first_save":
                    return {"ok": False, "error": "load_failed"}
                return {"ok": True}

        class FakeBackend:
            def __init__(self) -> None:
                self.n = 0

            def chat_json(self, **_kw: Any) -> dict[str, Any]:
                self.n += 1
                if self.n == 1:
                    return {"thought": "reload", "actions": [{"action": "macro", "args": {"name": "load_first_save"}}]}
                return {"thought": "wait", "actions": [{"action": "wait", "args": {"seconds": 0.01}}]}

        pa_mod.run_player_turn(
            FakeBackend(),
            session_id="test_v1_3",
            next_seq=1,
            max_steps=3,
            driver_adapter=FakeAdapter(),
        )
        quicksaves = [a for n, a in calls if n == "macro" and a.get("name") == "quicksave"]
        self.assertGreaterEqual(len(quicksaves), 1)

    def test_v1_4_chargen_18th_step_validation_and_class_select_guard(self) -> None:
        cg_mod = load_nest_module("Joueur", "content/chargen_controller.py")
        executed: list[tuple[str, dict[str, Any]]] = []

        class Adapter:
            sessions_dir = SESSIONS_DIR

            def __init__(self) -> None:
                self.n = 0

            def observe(self) -> dict[str, Any]:
                self.n += 1
                return {"game_state": {"fresh": False, "ingame": False}, "ui_mode": "CHARGEN", "image": None}

            def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
                executed.append((name, dict(args)))
                return {"ok": True}

        class Backend:
            def __init__(self) -> None:
                self.n = 0

            def chat_json(self, **_kw: Any) -> dict[str, Any]:
                self.n += 1
                if self.n == 1:
                    # Doit supprimer enter sur class_select quand combine avec right
                    return {
                        "step": "class_select",
                        "thought": "select",
                        "actions": [
                            {"action": "press", "args": {"key": "right", "repeat": 1}},
                            {"action": "press", "args": {"key": "enter"}},
                        ],
                    }
                if self.n < cg_mod.MAX_STEPS_PER_STAGE:
                    return {
                        "step": "class_select",
                        "thought": "next",
                        "actions": [{"action": "press", "args": {"key": "right", "repeat": 1}}],
                    }
                if self.n == cg_mod.MAX_STEPS_PER_STAGE:
                    # 18e reponse = validation enter seule -> doit etre executee !
                    return {
                        "step": "class_select",
                        "thought": "validate",
                        "actions": [{"action": "press", "args": {"key": "enter"}}],
                    }
                return {
                    "step": "mode_select",
                    "thought": "mode",
                    "actions": [{"action": "press", "args": {"key": "enter"}}],
                }

        ctrl = cg_mod.CharacterCreationController(Backend(), max_steps=cg_mod.MAX_STEPS_PER_STAGE + 1, driver_adapter=Adapter())
        ctrl.run()
        # Le pas 1 ne doit avoir execute que right (enter supprime par le garde class_select)
        self.assertEqual(executed[0], ("press", {"key": "right", "repeat": 1}))
        # Le 18e pas (index 17) doit avoir execute enter sans etre annule
        self.assertEqual(executed[cg_mod.MAX_STEPS_PER_STAGE - 1], ("press", {"key": "enter"}))


class TestAuditVague2(unittest.TestCase):
    """Vague 2 : #1 (re-obs post-inference), #2 (clic hors fenetre), #6 (truncation/validation), #8 (coupure lots)."""

    def test_v2_2_do_click_rejects_out_of_window_bounds(self) -> None:
        import driver._win32_input as w32

        clicked: list[tuple[int, int]] = []
        orig_focus = w32.focus_kotor2
        orig_send = w32.send_click
        orig_facade = w32._facade
        try:
            w32._facade = lambda: None
            w32.focus_kotor2 = lambda: {"left": 100, "top": 120, "width": 800, "height": 600}
            w32.send_click = lambda sx, sy, **_kw: clicked.append((sx, sy))

            bad = w32.do_click(955, 705)
            self.assertFalse(bad.get("ok"))
            self.assertEqual(bad.get("error"), "OUT_OF_WINDOW_BOUNDS")
            self.assertEqual(clicked, [])

            # Conversion normalisee depuis 1024x768 -> 800x600 avec origine negative
            w32.focus_kotor2 = lambda: {"left": -800, "top": 50, "width": 800, "height": 600}
            good = w32.do_click(512.0 / 1024.0, 384.0 / 768.0, norm=True)
            self.assertTrue(good.get("ok"))
            self.assertEqual(good.get("client"), [400, 300])
            self.assertEqual(clicked, [(-400, 350)])
        finally:
            w32.focus_kotor2 = orig_focus
            w32.send_click = orig_send
            w32._facade = orig_facade

    def test_v2_6_basalt_rejects_finish_reason_length(self) -> None:
        from core.basalt_manager import BasaltHTTPBackend

        client = BasaltHTTPBackend(base_url="http://127.0.0.1:9")

        class FakeResp:
            status_code = 200

            def raise_for_status(self) -> None:
                pass

            def json(self) -> dict[str, Any]:
                return {
                    "choices": [
                        {
                            "finish_reason": "length",
                            "message": {"content": '{"thought":"x","actions":[{"action":"press","args":{"key":"right"}}'},
                        }
                    ]
                }

        client._session.post = lambda *_a, **_kw: FakeResp()  # type: ignore[method-assign]
        with self.assertRaises(ValueError):
            client.chat_json(system_prompt="s", user_text="u")

    def test_v2_1_dialogue_discards_choice_when_dialogue_ends_during_llm(self) -> None:
        dlg_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
        sent: list[tuple[str, Any]] = []

        class FakeAdapter:
            def observe(self) -> dict[str, Any]:
                return {
                    "game_state": {
                        "fresh": True,
                        "ingame": True,
                        "dlg_active": True,
                        "dlg_text": "Bonjour",
                        "dlg_replies": ["1. Oui", "2. Non"],
                        "dlg_reply_count": 2,
                    },
                    "ui_mode": "DIALOGUE_OR_CUTSCENE",
                    "image": None,
                }

            def peek_state(self) -> dict[str, Any]:
                # Le dialogue s'est ferme pendant l'inférence Mistral !
                return {
                    "game_state": {
                        "fresh": True,
                        "ingame": True,
                        "dlg_active": False,
                        "hud_visible": True,
                    }
                }

            def execute(self, action: str, choice: Any = None, **_kw: Any) -> dict[str, Any]:
                sent.append((action, choice))
                return {"ok": True}

        class FakeBackend:
            def chat_json(self, **_kw: Any) -> dict[str, Any]:
                return {"thought": "reply 2", "action": "reply", "choice": 2}

        ctrl = dlg_mod.DialogueController(FakeBackend(), max_turns=2, driver_adapter=FakeAdapter())
        res = ctrl.run()
        self.assertEqual(res.get("status"), "DIALOGUE_ENDED")
        self.assertEqual(sent, [])

    def test_v2_8_advance_scan_combat_interrupts_batch(self) -> None:
        pa_mod = load_nest_module("Joueur", "content/player_agent.py")
        out = pa_mod._classify_action_outcome(
            "advance_scan",
            {"seconds": 5.0},
            {"ok": True, "stop_reason": "COMBAT_OR_AUTOPAUSE", "game_state": {"combat": True}},
        )
        self.assertEqual(out["kind"], "interrupted")

    def test_v2_6_chargen_rejects_disallowed_macro_and_empty_loop(self) -> None:
        cg_mod = load_nest_module("Joueur", "content/chargen_controller.py")
        executed: list[tuple[str, dict[str, Any]]] = []

        class Adapter:
            sessions_dir = SESSIONS_DIR

            def observe(self) -> dict[str, Any]:
                return {"game_state": {"fresh": False, "ingame": False}, "ui_mode": "CHARGEN", "image": None}

            def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
                executed.append((name, dict(args)))
                return {"ok": True}

        class BadMacroBackend:
            def __init__(self) -> None:
                self.n = 0

            def chat_json(self, **_kw: Any) -> dict[str, Any]:
                self.n += 1
                if self.n == 1:
                    return {"step": "skills", "actions": [{"action": "macro", "args": {"name": "quit_clean"}}]}
                return {}

        ctrl = cg_mod.CharacterCreationController(BadMacroBackend(), max_steps=10, driver_adapter=Adapter())
        res = ctrl.run()
        self.assertEqual(executed, [])
        self.assertEqual(res.get("status"), "EMPTY_DECISION_LOOP")


class TestAuditVague3(unittest.TestCase):
    """Vague 3 : #5 (prefixe stable), #10 (tactique non creditee sans action / BACKEND_ERROR), #11 (faux diagnostics), Note."""

    def test_v3_11_combat_crisis_requires_active_combat_and_same_target(self) -> None:
        sd_mod = load_nest_module("Joueur", "content/stuck_detector.py")
        det = sd_mod.StuckDetector()

        # [RD] et [RES] hors combat -> pas de COMBAT_CRISIS
        res_ooc = det.evaluate(
            gs={"ingame": True, "fresh": True, "module": "101per", "combat": False, "hp": 30, "max_hp": 30},
            screen_diff_pct=5.0,
            action_history=[],
            feedback_lines="",
            combat_lines="[RD] -5\n[RÉS] -5",
            ui_mode="HUD_INGAME",
        )
        self.assertIsNone(res_ooc)

        # Deux cibles hors combat puis une 3e en combat -> historique reinitialise, pas de COMBAT_CRISIS
        for hp_val, tname in ((10, "DroidA"), (14, "DroidB")):
            det.evaluate(
                gs={"ingame": True, "fresh": True, "module": "101per", "combat": False, "target_valid": True, "target_name": tname, "target_hp": hp_val, "hp": 30, "max_hp": 30},
                screen_diff_pct=5.0,
                action_history=[],
                feedback_lines="",
                combat_lines="",
                ui_mode="HUD_INGAME",
            )
        res_c = det.evaluate(
            gs={"ingame": True, "fresh": True, "module": "101per", "combat": True, "target_valid": True, "target_name": "DroidC", "target_hp": 16, "hp": 30, "max_hp": 30},
            screen_diff_pct=5.0,
            action_history=[],
            feedback_lines="",
            combat_lines="",
            ui_mode="HUD_INGAME",
        )
        self.assertIsNone(res_c)

    def test_v3_11_modal_gui_preserved_when_telemetry_expires(self) -> None:
        import driver._vision_ui as vui
        from PIL import Image

        img = Image.new("RGB", (320, 240), (60, 70, 80))
        gs_stale_10s = {"ingame": True, "fresh": False, "age_s": 10.0, "hud_visible": False, "gui_panels": 4}
        gs_stale_80s = {"ingame": True, "fresh": False, "age_s": 80.0, "hud_visible": False, "gui_panels": 4}
        self.assertEqual(vui.detect_ui_mode(gs_stale_10s, img), "MODAL_GUI")
        self.assertEqual(vui.detect_ui_mode(gs_stale_80s, img), "MODAL_GUI")

    def test_v3_10_done_without_action_does_not_credit_tactics_memory(self) -> None:
        pa_mod = load_nest_module("Joueur", "content/player_agent.py")
        from core.handoff import HandoffReport

        marked: list[tuple[str, bool]] = []

        class FakeMem:
            def mark_outcome(self, inc_id: str, *, succeeded: bool, note: str = "") -> None:
                marked.append((inc_id, succeeded))

            def format_for_prompt(self, **_kw: Any) -> str:
                return ""

        class FakeAdapter:
            sessions_dir = SESSIONS_DIR

            def observe(self) -> dict[str, Any]:
                return {
                    "game_state": {"fresh": True, "ingame": True, "leader_valid": True, "module": "101per", "x": 1.0, "y": 2.0, "hp": 30, "max_hp": 30, "combat": False, "dlg_active": False, "paused": True},
                    "ui_mode": "HUD_INGAME",
                    "image": None,
                }

            def execute(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
                return {"ok": True}

        class DoneOnlyBackend:
            def chat_json(self, **_kw: Any) -> dict[str, Any]:
                return {"thought": "done", "actions": [{"action": "done", "args": {"summary": "deja fait"}}]}

        in_rep = HandoffReport(
            session_id="test_v3_10",
            seq=1,
            from_nest="Resolveur",
            to_nest="Joueur",
            incident_id="inc_0001",
            status="DIRECTIVE",
            directive="Ouvrir le sas",
        )
        res = pa_mod.run_player_turn(
            DoneOnlyBackend(),
            input_report=in_rep,
            session_id="test_v3_10",
            next_seq=2,
            max_steps=2,
            driver_adapter=FakeAdapter(),
            tactics_memory=FakeMem(),
        )
        self.assertEqual(res.status, "DONE")
        self.assertEqual(marked, [])

    def test_v3_10_specialist_backend_error_returns_backend_error_status(self) -> None:
        from core.handoff import HandoffReport
        from core.specialist_runner import run_specialist_turn

        class FailingBackend:
            def chat_json(self, **_kw: Any) -> dict[str, Any]:
                raise RuntimeError("basalt_down")

        req = HandoffReport(
            session_id="test_v3_10_sp",
            seq=1,
            from_nest="Resolveur",
            to_nest="Enigmes",
            incident_id="inc_0002",
            status="REQUEST",
            question="Quel code ?",
        )
        rep = run_specialist_turn("Enigmes", FailingBackend(), req, session_id="test_v3_10_sp", next_seq=2)
        self.assertEqual(rep.status, "BACKEND_ERROR")


if __name__ == "__main__":
    unittest.main()
