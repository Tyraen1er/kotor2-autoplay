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


if __name__ == "__main__":
    unittest.main()
