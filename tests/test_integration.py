"""Régressions entre le lanceur, le pilote et les nids, sans partie réelle."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import isolated_runtime  # noqa: F401

import autoplay
from core import basalt_manager
from core.kotor_io import resolve_kotor_save_dir
from core.paths import STOP_REQUEST_PATH, ensure_pykotor_path
from core.specialist_runner import load_nest_module as load
from driver import _win32_input as keys
from driver import kotor2_driver_server as server

HUD = dict(fresh=True, module="101per", ingame=True, leader_valid=True, hud_visible=True,
           paused=True, pause_mask=2, tick=1, combat=False)
HEALTH = dict(service="kotor2-driver", desktop_ok=True, hotkey_watcher_active=True)


class Integration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.assertTrue(STOP_REQUEST_PATH.is_relative_to(isolated_runtime._base))
        self.addCleanup(STOP_REQUEST_PATH.unlink, missing_ok=True)

    def test_stop_releases_held_key(self):
        def stop_after_down(sc, extended, key_up):
            if not key_up:
                STOP_REQUEST_PATH.touch()

        with patch.object(keys, "_send_scan_key", side_effect=stop_after_down) as send:
            with self.assertRaises(keys.StoppedByUser):
                keys.send_key("w", duration=3)
            self.assertEqual([x.kwargs["key_up"] for x in send.call_args_list], [False, True])

    def test_finalizer_pauses_once_and_refuses_early_resume(self):
        drv = server.drv
        running = dict(HUD, paused=False, pause_mask=0)
        self.addCleanup(server.clear_emergency_stop)
        with (patch.object(server.threading, "Thread") as thread,
              patch.object(drv, "release_all_inputs", return_value=0),
              patch.object(drv, "focus_kotor2"),
              patch.object(drv, "read_game_state", side_effect=[running, running, dict(HUD, tick=2), HUD]),
              patch.object(drv, "_send_scan_key") as send):
            server.trigger_emergency_stop("hotkey:F12")
            server.trigger_emergency_stop("hotkey:F12")
            thread.assert_called_once()
            self.assertFalse(server.clear_emergency_stop()["ok"])
            self.assertTrue(STOP_REQUEST_PATH.exists())
            with self.assertRaises(drv.StoppedByUser):
                drv.do_press("r")
            server._finalize_stop("hotkey:F12")
            self.assertEqual(server._get_stop_snapshot()["finalize"]["repause"], "paused")
            server._finalize_stop("hotkey:F12")
            self.assertEqual(send.call_args_list, [
                call(*drv.SCANCODES["space"], key_up=False), call(*drv.SCANCODES["space"], key_up=True)
            ])
            self.assertTrue(server.clear_emergency_stop()["ok"])
            self.assertFalse(STOP_REQUEST_PATH.exists())

    def test_driver_and_resume_require_confirmation(self):
        STOP_REQUEST_PATH.touch()
        with patch("requests.get") as get, patch("requests.post") as post:
            get.return_value.status_code = 200
            for body in ({}, dict(HEALTH, hotkey_watcher_active=False), dict(HEALTH, desktop_ok=False)):
                get.return_value.json.return_value = body
                self.assertFalse(autoplay._rearm_live_session_under_lock(False)[0])
            post.assert_not_called()
            get.return_value.json.return_value = HEALTH
            post.return_value.status_code = 200
            for reply in ({"ok": False}, {"ok": True, "stopped": True}, {}, {"ok": True, "stopped": False}):
                post.return_value.json.return_value = reply
                self.assertFalse(autoplay._rearm_live_session_under_lock(False)[0])
                self.assertTrue(STOP_REQUEST_PATH.exists())

    def test_cli_enforces_driver_in_relays_and_restores_environment(self):
        previous = os.environ.get("KOTOR2_REQUIRE_DRIVER")

        def check_policy(args):
            self.assertEqual(os.environ.get("KOTOR2_REQUIRE_DRIVER"), "1")
            with patch("requests.get", side_effect=OSError("offline")), self.assertRaises(RuntimeError):
                keys.resolve_remote_url("auto")
            return 0

        for action, handler in (("run", "cmd_run"), ("new-game", "cmd_new_game")):
            with patch.object(autoplay, handler, side_effect=check_policy):
                self.assertEqual(autoplay.main([action]), 0)
            self.assertEqual(os.environ.get("KOTOR2_REQUIRE_DRIVER"), previous)

    def test_basalt_loading_never_starts_another_process(self):
        with patch("requests.Session.get") as get, patch("subprocess.Popen") as launch:
            get.return_value.status_code = 200
            for value in (False, None, "false", True):
                get.return_value.json.return_value = {} if value is None else {"loaded": value}
                result = basalt_manager.start_basalt_server(wait_ready_s=0)
                self.assertEqual(result["ready"], value is True)
            launch.assert_not_called()

    def test_quicksave_must_change_match_and_publish_before_counting(self):
        ensure_pykotor_path()
        from pykotor.resource.formats.gff import GFF, write_gff

        saves = load("Joueur", "content/auto_save.py")
        cloud = self.base / "saves"
        qs = cloud / "000000 - QUICKSAVE"
        qs.mkdir(parents=True)
        manager = saves.AutoSaveManager(
            "test", sessions_dir=self.base, cloudsaves_dir=cloud, min_cooldown_s=0,
            retry_cooldown_s=1, confirm_timeout_s=0.1, stability_poll_s=0.01,
        )
        stamp = 1700000000

        def write(module="101PER", folder=qs):
            nonlocal stamp
            stamp += 1
            gff = GFF()
            gff.root.set_string("LASTMODULE", module)
            write_gff(gff, folder / "savenfo.res")
            sav = folder / "SAVEGAME.sav"
            sav.write_bytes(b"fixture")
            os.utime(sav, (stamp, stamp))
            return {"ok": True, "mtime_updated": True}

        def attempt(callback, t):
            return manager.observe_and_maybe_save(HUD, "HUD_INGAME", save_callback=callback, now_s=t)

        write()
        manager.observe_and_maybe_save(dict(HUD, module="001ebo"), "HUD_INGAME", now_s=100)
        with patch.object(manager, "_prune_excess_periodic_saves") as prune:
            for t, callback in enumerate((
                lambda: {"ok": True, "mtime_updated": True},
                lambda: dict(write(), ok=False),
                lambda: write("005ebo"),
                lambda: dict(write(), mtime_updated=False),
            ), 110):
                failed = attempt(callback, t)
                self.assertFalse(failed["ok"], failed)
                self.assertTrue(manager.state["pending_reason"])
                self.assertEqual(manager.state["save_count"], 0)
            with patch.object(saves, "_patch_named_savenfo", return_value=False):
                self.assertFalse(attempt(write, 120)["ok"])
            self.assertFalse(list(cloud.glob("0001*")))
            self.assertEqual(manager.state["save_count"], 0)
            prune.assert_not_called()
        success = attempt(write, 130)
        self.assertTrue(success["ok"], success)
        self.assertEqual(success["slot"], 100)
        self.assertEqual(manager.state["save_count"], 1)
        self.assertFalse(manager.state["pending_reason"])

        # Le module réel de neuf dossiers plus récents contredit leur nom.
        for n in range(9):
            old = cloud / f"AUTO_{n}_101per"
            old.mkdir()
            write("005EBO", old)
        write("005EBO")
        self.assertEqual(resolve_kotor_save_dir(cloudsaves_dir=cloud, module_hint="101per"),
                         Path(success["save_dir"]))
        self.assertIsNone(resolve_kotor_save_dir(cloudsaves_dir=cloud, module_hint="103per"))

    def test_locked_homonym_excluded_from_player_navigation(self):
        player = load("Joueur", "content/player_agent.py")
        tracker = player.ExplorationTracker("doors", sessions_dir=self.base)
        tracker.mark_locked("101per", "Hatch", kind="door", x=0.5, y=0)
        drv = server.drv
        area = drv.sector_map.AreaSectorMap({
            "module": "101per",
            "pois": [dict(kind="door", tag="Hatch", x=x, y=0., sector="B2") for x in (0.5, 1.2)],
        })
        path = self.base / "area.json"
        path.touch()
        with (patch.object(drv.sector_map, "get_default_map_json", return_value=path),
              patch.object(drv.sector_map.AreaSectorMap, "load", return_value=area),
              patch.object(area, "plan_path", return_value=[]),
              patch.object(area, "world_to_sector", return_value="B2"),
              patch.object(drv, "mark_all_logs"),
              patch.object(drv, "diff_all_logs", return_value=dict(combat_log="", feedback_log="")),
              patch.object(drv, "read_game_state", return_value=dict(HUD, x=0., y=0.)),
              patch.object(drv, "find_kotor2_window", return_value=None),
              patch.object(drv, "do_press") as press, patch.object(drv, "do_click")):
            result = player._execute_live_action(drv, "navigate", {"target": "door:Hatch"}, None,
                                                exclude_keys=tracker.get_excluded_poi_keys("101per"))
            self.assertEqual(result["goal"]["x"], 1.2)
            self.assertEqual(result["stop_reason"], "ARRIVED")
            press.assert_not_called()

    def player_fixture(self):
        adapter = SimpleNamespace(
            sessions_dir=self.base, observe=lambda: dict(game_state=HUD, ui_mode="HUD_INGAME"),
            get_state=lambda: HUD, execute=Mock(return_value=dict(ok=False, stop_reason="TIMEOUT")),
        )
        backend = Mock()
        backend.chat_json.return_value = {"actions": [
            {"action": "navigate", "args": {"target": "door:Hatch"}},
            {"action": "press", "args": {"key": "r"}},
        ]}
        return adapter, backend

    def test_navigation_failures_cancel_batch_and_accumulate(self):
        player = load("Joueur", "content/player_agent.py")
        adapter, backend = self.player_fixture()
        with patch.object(player, "log_player_event") as journal:
            result = player.run_player_turn(backend, max_steps=3, dry_run=True, driver_adapter=adapter)
        events = [entry.args[1] for entry in journal.call_args_list]
        self.assertEqual([x.args[0] for x in adapter.execute.call_args_list], ["navigate", "navigate"])
        self.assertEqual(sum(e["type"] == "action_error" for e in events), 2)
        self.assertEqual(events[-1]["trigger"], "CONSECUTIVE_ERRORS")
        self.assertEqual(result.data["action_error_count"], 2)

    def test_changed_target_invalidates_decision(self):
        player = load("Joueur", "content/player_agent.py")
        adapter, backend = self.player_fixture()
        adapter.get_state = lambda: dict(HUD, target_valid=True, target_name="Droid", target_id=8)
        with patch.object(player, "log_player_event") as journal:
            player.run_player_turn(backend, max_steps=1, dry_run=True, driver_adapter=adapter)
        backend.chat_json.assert_called_once()
        adapter.execute.assert_not_called()
        self.assertIn("stale_decision_discarded", [x.args[1]["type"] for x in journal.call_args_list])

    def test_new_game_does_not_touch_active_game(self):
        chargen = load("Joueur", "content/chargen_controller.py")
        adapter, backend = self.player_fixture()
        result = chargen.CharacterCreationController(
            backend, driver_adapter=adapter, sessions_dir=self.base, max_steps=1
        ).run()
        self.assertEqual(result["status"], "ALREADY_IN_GAME")
        backend.chat_json.assert_not_called()
        adapter.execute.assert_not_called()

    def test_dialogue_rejects_out_of_range_choice_and_stop_during_inference(self):
        dialogues = load("Dialogues-Quetes", "content/dialogue_controller.py")
        adapter, backend = self.player_fixture()
        gs = dict(HUD, dlg_active=True, dlg_replies=["Oui", "Non"], dlg_reply_count=2)
        adapter.observe = lambda: dict(game_state=gs, ui_mode="DIALOGUE_OR_CUTSCENE")

        def run():
            return dialogues.DialogueController(
                backend, driver_adapter=adapter, max_turns=1, log_path=self.base / "dlg.jsonl"
            ).run()

        for choice in (9, 0, 1.8, True):
            backend.chat_json.return_value = {"action": "reply", "choice": choice}
            self.assertEqual(run()["choices_made"][0]["error"], "choice_out_of_bounds")

        def stop(*args, **kwargs):
            STOP_REQUEST_PATH.touch()
            return {"action": "reply", "choice": 1}

        backend.chat_json.side_effect = stop
        self.assertEqual(run()["status"], "STOPPED_BY_USER")
        adapter.execute.assert_not_called()

    def test_sondeur_blocks_missing_capture_refused_input_and_delayed_stop(self):
        from PIL import Image

        probe = load("Sondeur", "content/probe_agent.py")
        knowledge = probe.UIKnowledge(self.base / "knowledge.json")
        adapter, backend = Mock(), Mock()
        adapter.allow_headless = False
        adapter.capture.return_value = None

        def run():
            return probe.explore_screen(backend, objective="menu", probe_driver=adapter,
                                        knowledge=knowledge, max_probes=1)

        self.assertEqual(run()["status"], "NO_SCREEN")
        adapter.probe.assert_not_called()
        adapter.capture.return_value = Image.new("RGB", (128, 128))
        adapter.probe.return_value = {"ok": False, "status_code": 423}
        backend.chat_json.return_value = {"next_key": "down"}
        refused = run()
        self.assertEqual(refused["status"], "STOPPED")
        self.assertEqual(refused["probes"], 0)

        def stop(*args, **kwargs):
            STOP_REQUEST_PATH.touch()
            return {"next_key": "enter"}

        backend.chat_json.side_effect = stop
        self.assertEqual(run()["status"], "STOPPED")
        adapter.probe.assert_called_once_with("down")

    def test_second_launch_cannot_rearm_during_campaign(self):
        lock = STOP_REQUEST_PATH.with_name("active_campaign.lock")
        STOP_REQUEST_PATH.write_text("hotkey:F12", encoding="utf-8")
        with (basalt_manager.SingleAgentLock(lock_path=lock),
              patch.object(autoplay, "_rearm_live_session_under_lock") as resume):
            for command in ("run", "new-game"):
                self.assertEqual(autoplay.main([command]), 2)
            resume.assert_not_called()
        self.assertEqual(STOP_REQUEST_PATH.read_text(encoding="utf-8"), "hotkey:F12")

    def test_dry_run_does_not_clear_stop_and_reports_backend_failure(self):
        STOP_REQUEST_PATH.write_text("hotkey:F12", encoding="utf-8")
        with (patch.object(autoplay, "_notify_driver_stop_state") as notify,
              patch.object(autoplay, "SequentialRelayOrchestrator") as relay):
            relay.return_value.run.return_value = {"status": "BACKEND_ERROR"}
            self.assertEqual(autoplay.main(["run", "--dry-run", "--backend", "mock"]), 1)
            notify.assert_not_called()
        self.assertEqual(STOP_REQUEST_PATH.read_text(encoding="utf-8"), "hotkey:F12")

    def test_dialogue_opened_during_player_decision_cancels_the_batch(self):
        player = load("Joueur", "content/player_agent.py")
        adapter, backend = self.player_fixture()
        adapter.get_state = lambda: dict(HUD, dlg_active=True)
        player.run_player_turn(backend, max_steps=1, dry_run=True, driver_adapter=adapter)
        backend.chat_json.assert_called_once()
        adapter.execute.assert_not_called()

    def test_half_written_slot_does_not_replace_last_save(self):
        from core import paths

        valid = self.base / "000101 - AUTO_101per"
        valid.mkdir()
        (valid / "SAVEGAME.sav").write_bytes(b"fixture")
        (self.base / ".autosave_staging").mkdir()
        with patch.object(paths, "CLOUDSAVES_DIR", self.base):
            self.assertEqual(paths.resolve_save_dir("latest"), valid)

    def test_driver_returns_423_if_stop_arrives_during_an_input_request(self):
        import io
        import json

        handler = Mock(path="/step", command="POST", wfile=io.BytesIO())
        STOP_REQUEST_PATH.touch()
        server._json_response(handler, 200, {"ok": True})
        handler.send_response.assert_called_once_with(423)
        self.assertTrue(json.loads(handler.wfile.getvalue())["stopped"])

    def test_sondeur_blocks_enter_on_sensitive_screen_even_for_first_key(self):
        from PIL import Image

        probe = load("Sondeur", "content/probe_agent.py")
        image = Image.new("RGB", (128, 128))
        knowledge = probe.UIKnowledge(self.base / "knowledge.json")
        entry, _ = knowledge.ensure_screen(image, "Sauvegardes")
        backend = Mock()
        backend.chat_json.return_value = {"next_key": "enter"}
        adapter = probe.DryProbeDriver(image)
        probe.explore_screen(backend, objective="menu", probe_driver=adapter, knowledge=knowledge,
                             first_key="enter", max_probes=1)
        self.assertFalse(adapter.probed)
        self.assertFalse(knowledge.is_trusted(knowledge.get(entry["id"])))

    def test_modal_gui_stale_fresh_does_not_discard_valid_decision(self):
        player = load("Joueur", "content/player_agent.py")
        modal_before = dict(HUD, hud_visible=False, gui_panels=4, fresh=True)
        modal_after = dict(modal_before, fresh=False)
        adapter = SimpleNamespace(
            sessions_dir=self.base,
            observe=lambda: dict(game_state=modal_before, ui_mode="MODAL_GUI"),
            get_state=lambda: dict(game_state=modal_after, ui_mode="MODAL_GUI"),
            execute=Mock(return_value={"ok": True}),
        )
        backend = Mock()
        backend.chat_json.return_value = {"actions": [{"action": "press", "args": {"key": "enter"}}]}
        with patch.object(player, "log_player_event") as journal:
            player.run_player_turn(
                backend,
                input_report={"from_nest": "Resolveur", "directive": "Valider le menu.", "directive_ttl_steps": 2},
                max_steps=1,
                dry_run=True,
                driver_adapter=adapter,
            )
        adapter.execute.assert_called_once_with("press", {"key": "enter"})
        self.assertNotIn("stale_decision_discarded", [x.args[1]["type"] for x in journal.call_args_list])

    def test_pre_llm_pause_failure_reobserves_instead_of_fatal_action_error(self):
        player = load("Joueur", "content/player_agent.py")
        unpaused = dict(HUD, paused=False, pause_mask=0)
        dlg_opened = dict(HUD, paused=True, pause_mask=2, dlg_active=True, hud_visible=False)
        fake_drv = SimpleNamespace(
            resolve_remote_url=Mock(return_value="http://127.0.0.1:8081"),
            mark_all_logs=Mock(),
            read_game_state=Mock(side_effect=[unpaused, dlg_opened, dlg_opened]),
            diff_all_logs=Mock(return_value={"combat_log": "", "feedback_log": ""}),
            do_capture=Mock(return_value=None),
            detect_ui_mode=Mock(side_effect=["HUD_INGAME", "DIALOGUE_OR_CUTSCENE", "DIALOGUE_OR_CUTSCENE"]),
            _set_pause=Mock(side_effect=RuntimeError("Pause non confirmée")),
        )
        backend = Mock()
        with (patch.dict(sys.modules, {"kotor2_driver": fake_drv}),
              patch.object(player, "log_player_event")):
            rep = player.run_player_turn(backend, max_steps=1, dry_run=False)
        self.assertNotEqual(rep.status, "ACTION_ERROR")
        backend.chat_json.assert_not_called()

    def test_game_not_running_blocks_run_and_player_and_chargen_defaults_full(self):
        # 1. Creation de personnage complete (Personnalise) par defaut
        rules = load("Regles-Jeu", "content/tools.py")
        plan = rules.plan_character_creation_build()
        self.assertEqual(plan["creation_mode"], "Personnalise")
        self.assertFalse(plan["skip_prologue"])

        # 2. autoplay.py run refuse de demarrer (code 4) si :8081/status renvoie window=None
        with (patch.object(autoplay, "_rearm_live_session_under_lock", return_value=(True, "ok")),
              patch("requests.get") as get,
              patch.object(autoplay, "SequentialRelayOrchestrator") as relay):
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"window": None}
            self.assertEqual(autoplay.main(["run", "--continuous"]), 4)
            relay.assert_not_called()

        # 2b. Avec --auto-launch (choix [2] de launch_all.bat), lance KotOR 2 + charge la 1re save puis demarre le relais
        with (patch.object(autoplay, "_rearm_live_session_under_lock", return_value=(True, "ok")),
              patch.object(autoplay, "_ensure_game_running_for_continue", return_value=(True, "loaded_first_save")) as ensure_game,
              patch.object(autoplay, "SequentialRelayOrchestrator") as relay):
            relay.return_value.run.return_value = {"status": "DONE"}
            self.assertEqual(autoplay.main(["run", "--continuous", "--auto-launch"]), 0)
            ensure_game.assert_called_once_with(False)
            relay.return_value.run.assert_called_once()

        # 3. player_agent.run_player_turn coupe en GAME_NOT_RUNNING (0 appel Mistral) sur 404 capture repete
        player = load("Joueur", "content/player_agent.py")
        fake_drv = SimpleNamespace(
            resolve_remote_url=Mock(return_value="http://127.0.0.1:8081"),
            mark_all_logs=Mock(),
            read_game_state=Mock(return_value={"available": True, "fresh": False, "raw": {}}),
            diff_all_logs=Mock(return_value={"combat_log": "", "feedback_log": ""}),
            do_capture=Mock(side_effect=RuntimeError("404 Client Error: Not Found for url: http://127.0.0.1:8081/capture")),
            interruptible_sleep=Mock(return_value=True),
        )
        backend = Mock()
        with (patch.dict(sys.modules, {"kotor2_driver": fake_drv}),
              patch.object(player, "log_player_event")):
            rep = player.run_player_turn(backend, max_steps=4, dry_run=False, continuous=True)
        self.assertEqual(rep.status, "GAME_NOT_RUNNING")
        self.assertEqual(rep.to_nest, "Organisateur")
        backend.chat_json.assert_not_called()

    def test_chargen_attributes_no_false_stagnation_and_enter_loop_guard(self):
        """Changement local de chiffres sur attributes ne declenche pas Sondeur, et enter_loop_guard coupe la boucle enter+fleches."""
        import shutil
        from PIL import Image, ImageDraw

        chargen = load("Joueur", "content/chargen_controller.py")
        tmp = Path(tempfile.mkdtemp(prefix="k2_cg_attr_"))
        try:
            # 4 captures simulant 4 ajustements de chiffres sur attributes (petits rectangles blancs ~0.2% de l'ecran)
            frames = []
            for idx in range(5):
                im = Image.new("RGB", (1024, 768), (12, 24, 20))
                draw = ImageDraw.Draw(im)
                draw.rectangle([(340, 180 + idx * 55), (420, 215 + idx * 55)], fill=(200, 245, 220))
                draw.rectangle([(760, 140), (840, 175)], fill=(200 - idx * 35, 240, 210))
                frames.append(im)

            sondeur_calls = []
            prompts_seen = []

            class AttrBackend:
                def __init__(self) -> None:
                    self.n = 0

                def chat_json(self, **kwargs):
                    if kwargs.get("agent_name") == "Sondeur":
                        sondeur_calls.append(True)
                        return {"done": True, "learned": []}
                    prompts_seen.append(str(kwargs.get("user_text") or ""))
                    self.n += 1
                    if self.n == 1:
                        return {"step": "attributes", "thought": "fermer popup", "actions": [{"action": "press", "args": {"key": "enter"}}]}
                    if self.n == 2:
                        return {
                            "step": "attributes",
                            "thought": "fermer infobulle puis +5",
                            "actions": [
                                {"action": "press", "args": {"key": "enter"}},
                                {"action": "press", "args": {"key": "right", "repeat": 5}},
                            ],
                        }
                    return {"step": "attributes", "thought": "ajuster", "actions": [{"action": "press", "args": {"key": "down", "repeat": 1}}]}

            class AttrAdapter:
                def __init__(self) -> None:
                    self.idx = 0
                    self.executed = []
                    self.sessions_dir = tmp

                def observe(self):
                    im = frames[min(self.idx, len(frames) - 1)]
                    self.idx += 1
                    return {"game_state": {"fresh": False, "ingame": False, "leader_valid": False}, "ui_mode": "CHARGEN", "image": im}

                def execute(self, action, args):
                    self.executed.append((action, dict(args)))
                    return {"ok": True}

            ad = AttrAdapter()
            chargen.CharacterCreationController(backend=AttrBackend(), max_steps=4, driver_adapter=ad).run()
            self.assertEqual(sondeur_calls, [], "Un changement local de chiffres ne doit pas declencher Sondeur")
            # Pas 1 : enter seul ; Pas 2 : le enter redondant devant right(5) doit etre supprime par enter_loop_guard
            self.assertEqual(ad.executed[0], ("press", {"key": "enter"}))
            self.assertEqual(ad.executed[1], ("press", {"key": "right", "repeat": 5}))
            self.assertTrue(any("ALERTE CONTROLEUR" in p for p in prompts_seen[2:]))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_hud_popup_click_space_ui_changed_and_no_sondeur_loop(self):
        """Verifie la conversion space=768x576, verify(ui_changed) sur popup HUD, et le refus de Sondeur en HUD_INGAME."""
        import shutil
        from types import SimpleNamespace
        from core.campaign import snapshot, verify
        from core.handoff import HandoffReport

        player = load("Joueur", "content/player_agent.py")
        solver = load("Resolveur", "content/solver_agent.py")

        # 1. Conversion explicite d'un clic lu sur l'apercu 768x576 -> normalisation 1024x768
        sent_clicks = []
        fake_drv = SimpleNamespace(
            do_click=lambda x, y, **kw: sent_clicks.append((round(x, 4), round(y, 4), kw.get("norm"))) or {"ok": True}
        )
        res_click = player._execute_live_action(
            fake_drv,
            "click",
            {"x": 384, "y": 300, "space": "768x576"},
            remote_url="http://127.0.0.1:8081",
        )
        self.assertTrue(res_click["ok"])
        self.assertEqual(sent_clicks, [(round(512.0 / 1024.0, 4), round(400.0 / 768.0, 4), True)])

        # 2. verify("ui_changed") detecte la fermeture ou la persistance d'une popup HUD sans changement de ui_mode
        base_gs = {"fresh": True, "module": "001ebo", "tick": 100, "paused": True, "unpaused_samples": 10}
        s_open = snapshot({**base_gs, "_popup_ok": True}, "HUD_INGAME")
        s_still = snapshot({**base_gs, "tick": 120, "_popup_ok": True}, "HUD_INGAME")
        s_closed = snapshot({**base_gs, "tick": 130, "_popup_ok": False}, "HUD_INGAME")
        self.assertEqual(verify("ui_changed", s_open, s_still, False), "not_observed")
        self.assertEqual(verify("ui_changed", s_open, s_closed, False), "observed")

        # 3. En HUD_INGAME, une escalade volontaire du Joueur avec suggested_nest=Sondeur part vers Resolveur (jamais Sondeur)
        tmp_dir = Path(tempfile.mkdtemp(prefix="k2_hud_nosondeur_"))
        try:
            adapter = SimpleNamespace(
                sessions_dir=tmp_dir,
                observe=lambda: {
                    "game_state": {"fresh": True, "ingame": True, "leader_valid": True, "hud_visible": True, "module": "001ebo", "paused": True, "pause_mask": 2},
                    "ui_mode": "HUD_INGAME",
                    "image": None,
                },
                get_state=lambda: {"fresh": True, "ingame": True, "leader_valid": True, "hud_visible": True, "module": "001ebo", "paused": True, "pause_mask": 2},
                execute=lambda *_a, **_kw: {"ok": True},
            )
            esc_backend = SimpleNamespace(
                last_profile={},
                chat_json=lambda **_kw: {
                    "thought": "popup journal visible",
                    "actions": [{"action": "escalate", "args": {"reason": "Notification journal", "suggested_nest": "Sondeur"}}],
                },
            )
            rep = player.run_player_turn(esc_backend, session_id="s_hud", next_seq=1, max_steps=1, driver_adapter=adapter, dry_run=True)
            self.assertEqual(rep.to_nest, "Resolveur")

            # 4. Resolveur refuse consult_nest(Sondeur) en HUD_INGAME et prescrit dismiss_popup (sans Echap)
            sol_backend = SimpleNamespace(
                chat_json=lambda **_kw: {"thought": "sondons", "decision": "consult_nest", "nest": "Sondeur", "question": "fermer popup"}
            )
            sol_rep = solver.run_solver_turn(sol_backend, rep, session_id="s_hud", next_seq=2, dry_run=True)
            self.assertEqual(sol_rep.status, "RESUME")
            self.assertEqual(sol_rep.to_nest, "Joueur")
            self.assertIn("dismiss_popup", sol_rep.directive)

            # 5. Resolveur refuse aussi une 2e consultation de Sondeur sur le meme incident modal
            modal_esc = HandoffReport(
                session_id="s_hud",
                seq=3,
                from_nest="Joueur",
                to_nest="Resolveur",
                incident_id="s_hud-inc-0003",
                status="ESCALATE",
                reason="Menu modal inconnu",
                game_state={"module": "001ebo"},
                data={"ui_mode": "MODAL_GUI", "screen_known": False},
            )
            already = [
                HandoffReport(
                    session_id="s_hud",
                    seq=4,
                    from_nest="Sondeur",
                    to_nest="Resolveur",
                    incident_id="s_hud-inc-0003",
                    status="RESUME",
                    directive="touche enter -> valide",
                    summary_md="enter valide",
                )
            ]
            sol_rep2 = solver.run_solver_turn(
                sol_backend,
                modal_esc,
                session_id="s_hud",
                next_seq=5,
                consulted_reports=already,
                dry_run=True,
            )
            self.assertEqual(sol_rep2.status, "RESUME")
            self.assertEqual(sol_rep2.to_nest, "Joueur")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)




