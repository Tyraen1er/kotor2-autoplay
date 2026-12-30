"""Le lanceur s'arrête aux frontières du pilote. Aucun accès au bureau ni à Steam."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from tests import isolated_runtime  # noqa: F401
import autoplay
from core import live_state
from driver import kotor2_driver as drv, _macros_nav as nav, startup


class TestStartup(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.logs = Path(folder.name)
        self.clock = 0.
        self.stopped = False
        self.mode = "mainmenu_p"
        self.clicks = []
        self.after = None
        self.tick = None

        def sleep(seconds):
            self.clock += seconds
            if self.after:
                self.after()
            return not self.stopped

        def click(x, y, **kwargs):
            self.clicks.append((x, y))
            if (x, y) == (620, 390):
                self.mode = "saveload_p"
            elif (x, y) == (340, 678):
                self.mode = "loadscreen_p"
                end = self.clock + 27
                self.after = lambda: setattr(self, "mode", "hud") if self.clock > end else None
            return {"ok": True}

        self.sleep = sleep
        self.capture = Mock()
        self.press = Mock(side_effect=AssertionError("Aucune frappe attendue"))
        self.heartbeat = Mock(side_effect=lambda **kw: {"game_state": self.gs()})
        for module, name, value in (
            (startup, "RUNTIME_DIR", self.logs),
            (startup, "time", Mock(monotonic=lambda: self.clock)),
            (drv, "read_game_state", self.gs), (drv, "do_press", self.press),
            (drv, "do_capture", self.capture), (drv, "do_click", click),
            (drv, "heartbeat", self.heartbeat), (drv, "interruptible_sleep", sleep),
            (drv, "is_stop_requested", lambda: self.stopped),
            (nav, "interruptible_sleep", sleep), (nav, "is_stop_requested", lambda: self.stopped),
            (nav, "_resolve_client_size", lambda *a, **kw: (1024, 768)),
        ):
            self.enterContext(patch.object(module, name, value))

    def gs(self, **kwargs):
        if not self.mode:
            return {"fresh": False}
        tick = self.tick if self.tick is not None else int(self.clock * 1000)
        gs = dict(tick=tick, telemetry_version="5", fresh=True, age_s=.1, ingame=False, leader_valid=False)
        if self.mode == "hud":
            gs.update(ingame=True, leader_valid=True, module="001ebo", hud_visible=True,
                      pause_mask=0, combat=False, paused=False)
        else:
            gs.update(menu={"screen_id": self.mode}, menu_tick=tick)
        return gs

    def start(self, already=True):
        url = "http://localhost:1"
        with (patch.object(drv, "resolve_remote_url", return_value=url),
              patch("requests.get") as status, patch("requests.post") as launch):
            win = {"pid": 42, "width": 1024, "height": 768}
            status.return_value.json.return_value = {"window": win if already else None}
            launch.return_value.status_code = 200
            launch.return_value.json.return_value = {"window": win, "already_running": False}
            result = autoplay._ensure_game_running_for_continue(False)
            if already:
                launch.assert_not_called()
            else:
                launch.assert_called_once()
            return result

    def test_from_open_menu_and_long_load(self):
        self.assertEqual(self.start(), (True, "loaded_first_save"))
        self.assertEqual(self.clicks, [(620, 390), (300, 195), (340, 678)])
        self.assertGreater(self.clock, 27.)
        self.heartbeat.assert_called_once()
        self.press.assert_not_called()
        self.capture.assert_not_called()
        events = [json.loads(row) for row in (self.logs / "startup.jsonl").read_text("utf-8").splitlines()]
        self.assertIn("loadscreen_p", [event.get("panel") for event in events])

    def test_cold_launch_intros_no_blind_enter(self):
        self.mode = None
        self.after = lambda: setattr(self, "mode", "mainmenu_p") if self.clock > 46 and self.mode is None else None
        self.capture.side_effect = RuntimeError("intro")
        self.assertEqual(self.start(False), (True, "loaded_first_save"))
        self.assertGreater(self.clock, 73.)
        self.press.assert_not_called()

    def test_existing_game_or_loading_no_reload(self):
        self.mode = "loadscreen_p"
        self.after = lambda: setattr(self, "mode", "hud")
        self.assertEqual(self.start(), (True, "already_in_game"))
        self.assertEqual(self.start(), (True, "already_in_game"))
        self.assertFalse(self.clicks)
        self.capture.assert_not_called()
        self.heartbeat.assert_not_called()

    def test_open_load_list_skips_main_button(self):
        self.mode = "saveload_p"
        self.assertEqual(self.start(), (True, "loaded_first_save"))
        self.assertEqual(self.clicks, [(300, 195), (340, 678)])

    def test_unrelated_panel_is_safe(self):
        self.mode = "message_box"
        self.assertIn("OTHER_MENU", self.start()[1])
        self.assertFalse(self.clicks)
        self.press.assert_not_called()

    def test_frozen_tick_does_not_confirm_menu(self):
        self.tick = 1000
        self.assertIn("TELEMETRY_STALLED", self.start()[1])
        self.assertFalse(self.clicks)

    def test_stalled_v5_cannot_trigger_legacy_clicks(self):
        stale = dict(self.gs(), fresh=False, menu=None)
        with patch.object(drv, "read_game_state", return_value=stale):
            self.assertIn("TELEMETRY_STALLED", self.start()[1])
        self.assertFalse(self.clicks)
        self.capture.assert_not_called()

    def test_click_failure_is_reported_without_more_clicks(self):
        with patch.object(drv, "do_click", return_value={"ok": False, "error": "OUT_OF_WINDOW_BOUNDS"}) as click:
            self.assertIn("OUT_OF_WINDOW_BOUNDS", self.start()[1])
        click.assert_called_once()
        self.heartbeat.assert_not_called()

    def test_changed_screen_cancels_load(self):
        self.after = lambda: setattr(self, "mode", "message_box") if self.clicks else None
        self.assertIn("LOAD_FAILED", self.start()[1])
        self.assertEqual(self.clicks, [(620, 390)])
        self.heartbeat.assert_not_called()

    def test_f12_during_load(self):
        self.after = lambda: setattr(self, "stopped", True) if self.clicks else None
        self.assertEqual(self.start(), (False, "STOPPED_BY_USER"))
        self.assertEqual(self.clicks, [(620, 390)])
        self.heartbeat.assert_not_called()

    def test_legacy_visual_confirmation_requires_second_image(self):
        self.mode = None
        with patch.object(drv, "is_main_menu_image", return_value=True):
            self.assertEqual(startup.wait_for_start(drv, None, cold=False), (True, "legacy_menu"))
        self.assertGreaterEqual(self.capture.call_count, 2)

    def test_capture_error_is_not_a_game_missing_error(self):
        self.mode = None
        self.capture.side_effect = RuntimeError("focus refusé")
        ok, reason = self.start()
        self.assertFalse(ok)
        self.assertIn("CAPTURE_FAILED", reason)
        self.assertIn("focus refusé", reason)
        self.assertFalse(self.clicks)

    def test_cause_survives_cli_and_monitor(self):
        outcome = {}
        with (patch.object(autoplay, "_rearm_live_session_under_lock", return_value=(True, "ok")),
              patch.object(autoplay, "_ensure_game_running_for_continue",
                           return_value=(False, "LOAD_FAILED · Jeu ouvert, liste non confirmée")),
              patch.object(autoplay, "SequentialRelayOrchestrator") as relay):
            code = autoplay.main(["run", "--continuous", "--auto-launch"], outcome=outcome)
        self.assertEqual(code, 4)
        self.assertEqual(outcome["status"], "LOAD_FAILED")
        self.assertEqual(live_state.ending("end", code, False, outcome), ("error", "Jeu ouvert, liste non confirmée"))
        relay.assert_not_called()

    def test_native_panel_precedes_vision(self):
        for self.mode, name in (("mainmenu_p", "MAIN_MENU"), ("saveload_p", "MODAL_GUI"),
                                ("loadscreen_p", "LOADING")):
            self.assertEqual(drv.detect_ui_mode(self.gs()), name)
