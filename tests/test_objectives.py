"""Campagne isolée, sans client de jeu, sans serveur ni inférence réelle."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

for p in (Path(__file__).parent, Path(__file__).resolve().parents[1] / "driver"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import isolated_runtime  # noqa: F401
from PIL import Image

from core import expertise, objectives
from core.campaign import Campaign
from core.handoff import HandoffReport
from core.paths import SPECIALIST_NESTS
from core.run_nest_agent import execute_nest_turn
from core.specialist_runner import load_nest_module, run_specialist_turn


HUD = dict(module="001ebo", fresh=True, leader_valid=True, ingame=True, paused=True, pause_mask=2,
           x=1., y=2., combat=False, hud_visible=True, tick=300, dlg_active=False, hp=40, max_hp=40)
POI = dict(kind="terminal", tag="console", x=8., y=2., poi_key="001ebo:terminal:console@8.0,2.0")
WALK = dict(kind="ATTEINDRE", target="terminal:console", success="à moins de 2,2 m")
OPEN = dict(kind="OUVRIR", target="terminal:console", success="console affichée")
USE = dict(kind="UTILISER_TERMINAL", target="terminal:console", success="accès rétabli")
LOOT = dict(kind="FOUILLER", target="container:cylindre", success="programme récupéré")


def batch(*items, operation="replace"):
    return {"decision": "plan", "operation": operation, "objectives": list(items)}


def consult(name):
    return {"decision": "consult_nest", "nest": name, "question": "Quel est le coût du terminal ?"}


def decline(name):
    return {"status": "OUT_OF_SCOPE", "reason": "Je vérifie uniquement mon domaine.",
            "suggested_nest": name, "question": "Quel est le coût du terminal ?"}


class TestObjectives(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.sid = self.root.name
        self.plan = objectives.ObjectiveStack(self.sid, "Mission confidentielle", self.root)
        self.solver = load_nest_module("Resolveur", "content/solver_agent.py")
        self.player = load_nest_module("Joueur", "content/player_agent.py")
        self.backend = Mock(last_profile={})
        self.state = HUD.copy()
        self.mode = "HUD_INGAME"
        self.area = SimpleNamespace(module="001ebo", pois=[POI])
        self.origin = HandoffReport(session_id=self.sid, seq=1, from_nest="Joueur", to_nest="Resolveur",
                                    incident_id="i", status="PLAN_REQUIRED", game_state=HUD.copy(),
                                    data={"ui_mode": "HUD_INGAME"})
        self.pilot = SimpleNamespace(
            area=self.area, sessions_dir=self.root, execute=Mock(return_value={"ok": True}),
            observe=lambda: dict(game_state=self.state.copy(), ui_mode=self.mode,
                                 image=Image.new("RGB", (320, 240))),
            get_state=lambda: dict(game_state=self.state.copy(), ui_mode=self.mode))

    def play(self, steps=2, seq=3):
        result = self.player.run_player_turn(
            self.backend, session_id=self.sid, next_seq=seq, dry_run=True, continuous=True,
            max_steps=steps, driver_adapter=self.pilot, objective=self.plan.top,
            input_report=self.plan.assign(self.sid, seq - 1, self.origin),
            baseline=self.plan.state["baseline"], tactics_memory=Mock())
        self.plan.player_result(result)
        return result

    def solve(self, report, seq=4):
        return self.solver.run_solver_turn(self.backend, report, session_id=self.sid,
                                           next_seq=seq, dry_run=True, plan=self.plan)

    def test_no_phantom_companion_when_stuck_in_solo_prologue(self):
        tools = load_nest_module("Navigation", "content/tools.py")
        for party in (None, [], [{"name": "Atton", "x": 40., "y": 53.}]):
            result = tools.diagnose_movement_block([[1., 2.], [1., 2.]], solo_mode=False, party_members=party)
            self.assertEqual(result["diagnosis"], "SPATIAL_STAGNATION")
            self.assertNotIn("toggle_solo", result["recommendations"])

    def test_mechanical_block_routes_to_navigation_once(self):
        from unittest.mock import patch
        self.plan.apply(batch(WALK, OPEN), self.origin)
        samples = [dict(x=i/10., y=2., key="w", yaw_deg=12) for i in range(60)]
        self.pilot.execute.return_value = dict(ok=False, stop_reason="TIMEOUT", planner="wok",
                                              trace=samples, game_state=HUD, poi_key=POI["poi_key"])
        failure = self.play()
        self.assertEqual(failure.status, "OBJECTIVE_BLOCKED")
        self.assertEqual(self.pilot.execute.call_count, 1)
        request = self.solve(failure)
        self.backend.chat_json.assert_not_called()
        self.assertEqual(request.to_nest, "Navigation")
        self.assertEqual(request.data["navigation"]["positions_xy"][-1], [5.9, 2.])
        self.assertLessEqual(len(request.data["navigation"]["positions_xy"]), 13)
        log = (self.root/self.sid/"player_actions.jsonl").read_text(encoding="utf-8")
        trace = next(json.loads(l) for l in log.splitlines() if json.loads(l)["type"]=="navigation_trace")
        self.assertEqual(len(trace["samples"]), 60)
        reply = HandoffReport(session_id=self.sid, seq=5, from_nest="Navigation", to_nest="Resolveur",
                              incident_id=failure.incident_id,status="RESPONSE",directive="Contourner la cloison.")
        self.backend.chat_json.side_effect = [consult("Enigmes"),batch(operation="resume")]
        with patch.object(self.solver, "list_incident_reports", return_value=[failure]):
            self.assertEqual(self.solve(reply,6).to_nest, "Joueur")
        self.assertEqual(self.backend.chat_json.call_count, 2)

    def test_detour_resume_persistence_and_stale_report(self):
        self.plan.apply(batch(USE, LOOT), self.origin)
        suspended = self.plan.top.copy()
        self.plan.apply(batch(WALK, operation="insert"), self.origin)
        self.plan = objectives.ObjectiveStack(self.sid, sessions_dir=self.root)
        self.state.update(x=7.)
        result = self.play()
        self.assertEqual((result.status, result.to_nest), ("OBJECTIVE_REACHED", "Resolveur"))
        self.assertTrue(result.data["verified"])
        handoff = self.solve(result)
        self.backend.chat_json.assert_not_called()
        self.assertTrue(handoff.data["automatic"])
        self.assertEqual(handoff.data["objective"], suspended)
        self.assertNotIn("cylindre", json.dumps(handoff.to_dict()))
        self.assertFalse(self.plan.accept(result))
        self.assertEqual(self.plan.top, suspended)
        self.assertEqual(len(self.plan.state["stack"]), 2)

    def test_navigate_and_interact_without_inference(self):
        self.plan.apply(batch(WALK, OPEN), self.origin)

        def execute(action, args):
            if action == "navigate":
                self.assertEqual(args["target"], POI["poi_key"])
                self.state.update(x=7., tick=400, target_valid=True, target_x=8., target_y=2., target_id="31")
            elif action == "press":
                self.assertEqual(args["key"], "r")
                self.mode = "TERMINAL"
                self.state.update(fresh=False)
            return {"ok": True}

        self.pilot.execute.side_effect = execute
        self.solve(self.play())
        self.assertEqual(self.plan.top["kind"], "OUVRIR")
        result = self.play(seq=5)
        self.assertEqual(result.status, "OBJECTIVE_REACHED")
        self.assertEqual(self.pilot.execute.call_count, 2)
        self.backend.chat_json.assert_not_called()

    def test_ambiguous_stale_or_different_target(self):
        self.plan.apply(batch(OPEN), self.origin)
        obj = self.plan.top
        self.area.pois.append(dict(POI, x=10., poi_key="different"))
        self.assertIsNone(objectives.exact_poi(obj, HUD, self.area))
        for change in (dict(fresh=False), dict(pause_mask=6), dict(combat=True), dict(_popup_ok=True)):
            self.assertIsNone(objectives.pilot_action(obj, dict(HUD, **change), "HUD_INGAME", POI, []))
        gs = dict(HUD, x=7., target_valid=True, target_id="31", target_x=20., target_y=4.)
        action = objectives.pilot_action(obj, gs, "HUD_INGAME", POI, [])
        self.assertEqual(action["gesture"], "e")
        self.assertIsNone(objectives.pilot_action(obj, gs, "HUD_INGAME", POI, ["e"]))

    def test_player_cannot_see_campaign_or_validate_loot(self):
        self.plan.apply(batch(LOOT, USE), self.origin)
        mem = Campaign(self.sid, self.root)
        mem.data["facts"] = ["historique secret"]
        mem.save()
        self.backend.chat_json.return_value = {"actions": [{"action": "done", "args": {"summary": "trouvé"}}]}
        result = self.play(1)
        self.assertEqual(result.status, "OBJECTIVE_REACHED")
        self.assertFalse(result.data["verified"])
        text = self.backend.chat_json.call_args.kwargs["user_text"]
        self.assertIn("programme récupéré", text)
        for hidden in ("historique secret", "accès rétabli", "Mission confidentielle"):
            self.assertNotIn(hidden, text)
        self.assertFalse(self.plan.accept(result))
        self.assertEqual(self.plan.top["kind"], "FOUILLER")
        with self.assertRaises(ValueError):
            self.plan.apply(batch(operation="confirm"), result)
        self.plan.apply(dict(batch(operation="confirm"), evidence="butin visible dans l'inventaire"), result)
        self.assertEqual(self.plan.top["kind"], "UTILISER_TERMINAL")

    def test_interruptions_and_reload(self):
        self.plan.apply(batch(USE), self.origin)
        self.state.update(combat=True)
        event = self.play(1)
        self.assertEqual(event.status, "INTERRUPTION")
        self.assertFalse(self.plan.accept(event))
        self.assertTrue(self.plan.top)
        self.backend.chat_json.assert_not_called()
        self.pilot.execute.assert_not_called()
        event.data["reset_plan"] = True
        self.plan.accept(event)
        self.assertFalse(self.plan.top)

    def test_no_incorrect_advancement_when_new_information_arrives(self):
        self.plan.apply(batch(WALK, OPEN), self.origin)
        self.state["x"] = 7.
        reached = self.play(1)
        reached.data["review"] = "journal actualisé"
        self.assertFalse(self.plan.accept(reached))
        self.assertEqual(self.plan.top["kind"], "OUVRIR")
        self.assertIsNone(objectives.assess(USE | {"module": "001ebo"}, {}, HUD, "TERMINAL", None, "", ["r"]))

    def test_invalid_plan_does_not_destroy_stock(self):
        self.plan.apply(batch(OPEN), self.origin)
        saved = self.plan.path.read_bytes()
        for bad in (batch({}), batch(LOOT, {}), batch(*([WALK] * 5)), batch(operation="insert")):
            with self.assertRaises(ValueError):
                self.plan.apply(bad, self.origin)
            self.assertEqual(self.plan.path.read_bytes(), saved)
        self.backend.chat_json.side_effect = [batch({}), batch(operation="resume")]
        result = self.solve(self.origin)
        self.assertEqual(result.data["objective"]["kind"], "OUVRIR")
        self.assertEqual(self.backend.chat_json.call_count, 2)

    def test_context_is_bounded_and_scoped_for_all_specialists(self):
        self.origin.data.update(stack=["PRIVE"], campaign_brief="PRIVE")
        self.origin.game_state.update(raw="PRIVE", last_actions="PRIVE", menu={"title": "PRIVE"})
        self.origin.reason = self.origin.summary_md = "PRIVE"
        self.origin.question = "Question indépendante"
        self.backend.chat_json.return_value = decline("Navigation")
        for name in SPECIALIST_NESTS:
            out = run_specialist_turn(name, self.backend, self.origin, self.sid, 2, dry_run=True)
            self.assertEqual(out.status, "OUT_OF_SCOPE")
            self.assertFalse(out.directive)
            kw = self.backend.chat_json.call_args.kwargs
            self.assertNotIn("PRIVE", str(kw))
            self.assertIn(expertise.guide(name), kw["system_prompt"])
            self.assertIn("Question indépendante", kw["user_text"])
            self.assertEqual(out.data["suggested_nest"], "" if name == "Navigation" else "Navigation")
        self.assertLess(len(expertise.compact({"huge": "k"*100000})), 5100)

    def test_sondeur_declines_without_press(self):
        probe = load_nest_module("Sondeur", "content/probe_agent.py")
        self.backend.chat_json.return_value = decline("Enigmes")
        pilot = Mock(allow_headless=True)
        pilot.capture.return_value = None
        self.origin.question = "Comment résoudre le code ?"
        self.origin.data["ui_mode"] = "MODAL_GUI"
        result = probe.run_sondeur_turn(self.backend, self.origin, self.sid, 2, dry_run=True, driver_adapter=pilot)
        self.assertEqual((result.status, result.to_nest), ("OUT_OF_SCOPE", "Resolveur"))
        self.assertEqual(result.data["suggested_nest"], "Enigmes")
        pilot.probe.assert_not_called()

    def test_real_relay_routes_once_then_refuses_a_cycle(self):
        self.backend.chat_json.side_effect = [
            consult("Navigation"), decline("Enigmes"), decline("Navigation"),
            consult("Navigation"), batch(LOOT, USE),
            {"actions": [{"action": "blocked", "args": {"reason": "cylindre fermé"}}]},
            batch(WALK, operation="insert"),
        ]
        rows = []
        for i in range(1, 9):
            report, _ = execute_nest_turn(
                nest=rows[-1].to_nest if rows else "Joueur", session_id=self.sid, seq=i,
                input_report=rows[-1] if rows else None, backend=self.backend, continuous=True,
                dry_run=True, goal="Mission confidentielle" if i == 1 else "", max_consultations=2)
            rows.append(report)
        self.assertEqual([r.status for r in rows], [
            "PLAN_REQUIRED", "CONSULT", "OUT_OF_SCOPE", "CONSULT", "OUT_OF_SCOPE", "RESUME",
            "OBJECTIVE_BLOCKED", "RESUME"])
        self.assertEqual(rows[-1].data["objective"]["kind"], "ATTEINDRE")
        self.assertEqual(rows[3].data["redirected_by"], "Navigation")
        self.assertEqual(rows[3].incident_id, rows[1].incident_id)
        self.assertNotEqual(rows[6].incident_id, rows[1].incident_id)
        self.assertNotIn("Mission confidentielle", str(self.backend.chat_json.call_args_list[1]))
        self.assertNotIn("accès rétabli", str(self.backend.chat_json.call_args_list[5].kwargs["user_text"]))

    def test_hud_never_probed_even_if_explicitly_requested(self):
        probe = load_nest_module("Sondeur", "content/probe_agent.py")
        pilot = Mock()
        result = probe.run_sondeur_turn(self.backend, self.origin, self.sid, 2, dry_run=True, driver_adapter=pilot)
        self.assertEqual(result.status, "OUT_OF_SCOPE")
        pilot.capture.assert_not_called()
        pilot.probe.assert_not_called()
        self.backend.chat_json.assert_not_called()

    def test_directed_interaction_is_not_repeated_while_paused(self):
        self.plan.apply(batch(USE), self.origin)
        self.state.update(x=7., target_valid=True, target_x=8., target_y=2., target_id="31")
        self.backend.chat_json.return_value = {"actions": [{"action": "blocked", "args": {"reason": "fermé"}}]}
        result = self.play(3)
        self.assertEqual(result.status, "OBJECTIVE_BLOCKED")
        self.assertEqual([x.args[0] for x in self.pilot.execute.call_args_list], ["press", "step"])
        self.assertEqual(self.backend.chat_json.call_count, 1)
        system = self.backend.chat_json.call_args.kwargs["system_prompt"]
        self.assertIn("une seule action", system)
        self.assertNotIn("subgoal", system)

    def test_reload_in_player_invalidates_objectives(self):
        self.plan.apply(batch(LOOT, OPEN), self.origin)
        self.backend.chat_json.return_value = {"actions": [{"action": "macro", "args": {"name": "load_first_save"}}]}
        event = self.play()
        self.assertTrue(event.data["reset_plan"])
        self.assertEqual(self.solve(event).status, "OBSERVE")
        self.assertEqual(self.backend.chat_json.call_count, 1)
        self.assertFalse(self.plan.top)

    def test_closed_screen_does_not_trigger_a_second_interaction(self):
        for baseline, gestures in (({"terminal": True}, []), ({"dialogue": True}, []), ({}, ["terminal"])):
            result = objectives.assess(dict(USE, module="001ebo"), baseline, HUD, "HUD_INGAME", POI, "", gestures)
            self.assertEqual(result[0], "INTERRUPTION")

    def test_change_of_area_and_combat_require_real_evidence(self):
        combat = dict(kind="COMBATTRE", module="001ebo", target="zone", success="combat terminé")
        transition = dict(kind="FRANCHIR", module="001ebo", target="101per", success="arrivée")
        assess = objectives.assess
        self.assertIsNone(assess(combat, {}, HUD, "HUD_INGAME", None, "", []))
        self.assertIsNone(assess(combat, {"combat": True}, dict(HUD, hp=0), "HUD_INGAME", None, "", []))
        result = assess(combat, {"combat": True}, HUD, "HUD_INGAME", None, "", [])
        self.assertEqual(result[0], "OBJECTIVE_REACHED")
        for module, expected in (("101PER", "OBJECTIVE_REACHED"), ("102PER", "INTERRUPTION")):
            result = assess(transition, {"module": "001ebo"}, dict(HUD, module=module), "HUD_INGAME", None, "", [])
            self.assertEqual(result[0], expected)

    def test_no_automatic_redirect_to_hud_or_visited_nest(self):
        for name in ("Sondeur", "Navigation", "Organisateur"):
            refusal = expertise.refusal("Enigmes", decline(name), self.origin, self.sid, 2)
            self.assertIsNone(expertise.redirect(refusal, self.origin, {"Enigmes", "Navigation"}, 1, self.sid, 3))
        refusal = expertise.refusal("Enigmes", decline("Equipement"), self.origin, self.sid, 2)
        self.assertIsNone(expertise.redirect(refusal, self.origin, set(), 0, self.sid, 3))
