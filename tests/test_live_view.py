"""Offline checks for the passive Windows monitor. Never start the driver or game."""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from tests import isolated_runtime  # noqa: F401
import launcher
from core import live_state as state, window_layout as layout
from core.basalt_manager import BasaltHTTPBackend


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads(layout.CONFIG.read_text(encoding="utf-8"))
        self.screens = [(0, 0, 3840, 2088), (3840, 0, 3840, 2088)]
        self.windows = [(layout.TERMINALS[0], title, (0, 0, 1, 1), i)
                        for i, title in enumerate(self.cfg["terminals"], 1)]
        self.windows.extend([("Render Window", layout.GAME, (0, 0, 1046, 824), 4),
                             ("Chrome_WidgetWin_1", layout.TITLE, (0, 0, 1, 1), 5),
                             ("Chrome_WidgetWin_1", "Trieste", (3840, 0, 3840, 2088), 6)])

    def plan(self):
        return {handle: rect for _, handle, rect in
                layout.targets(self.cfg, self.screens, self.windows, viewer=True)}

    def test_exact_rects_and_no_game_or_trieste(self):
        self.assertEqual(self.plan(), {1: (143, 1086, 1752, 936), 2: (1971, 1060, 1752, 936),
                                      3: (1986, 70, 1752, 936), 5: self.screens[1]})

    def test_one_display_and_duplicate_titles(self):
        self.screens.pop()
        self.windows.append((*self.windows[0][:3], 8))
        self.assertEqual(set(self.plan()), {2, 3})

    def test_game_on_left_of_primary(self):
        self.screens[1] = (-1920, 0, 1920, 1044)
        self.windows[3] = ("Render Window", layout.GAME, (-1920, 0, 1046, 824), 4)
        self.assertEqual(self.plan()[5], self.screens[0])
        self.assertEqual(self.plan()[3], (-927, 35, 876, 468))


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.logs = Path(tmp.name)
        self.runtime = self.logs / "runtime"
        self.runtime.mkdir()
        self.launch = dict(phase="run", pid=os.getpid(), run="unit", started=time.time()-8000,
                           at=time.time())
        self.now = datetime.now(timezone.utc)
        self.sid = self.now.strftime("%Y%m%d_%H%M%S_%f")

    def snapshot(self, **args):
        return state.snapshot(dict(self.launch, **args), self.logs)

    def test_thinking_long_request_and_relay_gap(self):
        self.assertEqual(self.snapshot()["state"], "active")
        state.publish(self.runtime/"active_mistral_agent.lock",
                      dict(pid=os.getpid(), agent="Joueur:chargen", acquired_at=self.now.isoformat()))
        request = dict(pid=os.getpid(), run="unit", active=True, at=time.time())
        state.publish(self.runtime/"monitor_request.json", request)
        d = self.snapshot(phase="new-game")
        self.assertEqual((d["state"], d["agent"], d["thinking"]), ("active", "Joueur", True))
        state.publish(self.runtime/"monitor_request.json", dict(request, run="old"))
        self.assertFalse(self.snapshot()["thinking"])
        (self.runtime/"active_mistral_agent.lock").unlink()
        self.assertEqual(self.snapshot()["state"], "active")

    def test_lock_cannot_mask_dead_process(self):
        state.publish(self.runtime/"active_campaign.lock", self.launch)
        self.assertEqual(self.snapshot(pid=0)["state"], "error")
        self.assertEqual(self.snapshot(at=1)["phase"], "lost")

    def test_ending_and_startup(self):
        for phase in ["driver_fail", "basalt_fail"]:
            self.assertEqual(self.snapshot(phase=phase)["state"], "error")
        self.assertEqual(self.snapshot(phase="handover")["state"], "starting")
        self.assertEqual(self.snapshot(phase="handover", at=time.time()-31)["state"], "error")
        for code in (1, 2, 3, 4):
            self.assertEqual(self.snapshot(phase="end", code=code)["state"], "error")
        for status, expected in (("MAX_HOPS_REACHED", "error"), ("DONE", "done"),
                                 ("STOPPED_BY_USER", "stopped"), ("STUCK_FINAL", "error")):
            d = self.snapshot(phase="end", code=0, outcome=dict(status=status))
            self.assertEqual(d["state"], expected)

    def test_stop_and_previous_session(self):
        stop = self.runtime / "stop.request"
        stop.touch()
        self.assertEqual(self.snapshot()["state"], "stopping")
        self.assertEqual(self.snapshot(phase="end", code=1)["state"], "stopped")
        os.utime(stop, (1, 1))
        state.publish(self.runtime/"relay_status.json", dict(session_id="20230415_150000_000000",
                      updated_at=self.now.isoformat(), events=[]))
        d = self.snapshot()
        self.assertEqual((d["state"], d["session"]), ("active", ""))

    def test_only_current_relay_and_goals(self):
        events = [dict(report_path=str(Path(sid)/"reports/a.md"), status="OUT_OF_SCOPE")
                  for sid in ("old", self.sid)]
        state.publish(self.runtime/"relay_status.json",
                      dict(session_id=self.sid, updated_at=self.now.isoformat(), events=events))
        state.publish(self.logs/"sessions"/self.sid/"objectives.json", dict(stack=[dict(target="x")]))
        d = self.snapshot()
        self.assertEqual((len(d["events"]), d["goals"][0]["target"], d["state"]), (1, "x", "active"))

    def test_request_end_even_on_exception_and_off_by_default(self):
        backend = BasaltHTTPBackend()
        with patch.object(backend._session, "post", side_effect=RuntimeError), \
             patch.object(state, "mark_request") as write, patch.dict(os.environ):
            os.environ.pop("KOTOR2_MONITOR", None)
            with self.assertRaises(RuntimeError):
                backend.chat_json("a", "b", agent_name="Joueur")
            write.assert_not_called()
            os.environ["KOTOR2_MONITOR"] = "unit"
            with self.assertRaises(RuntimeError):
                backend.chat_json("a", "b", agent_name="Joueur")
            self.assertEqual([x.args for x in write.call_args_list], [("Joueur", True), ("Joueur", False)])

    def test_launcher_preserves_exit_code_and_handover(self):
        path = self.runtime/"monitor_launch.json"
        state.publish(path, dict(self.launch, phase="begin", pid=os.getppid()))
        with patch.object(launcher, "LAUNCH", path), patch.dict(os.environ), \
             patch("autoplay.main", side_effect=[0, 4]):
            self.assertEqual(launcher.main(["new-game"]), 0)
            self.assertEqual(state.read(path)["phase"], "handover")
            self.assertEqual(launcher.main(["run", "--continuous"]), 4)
            self.assertEqual(state.read(path)["code"], 4)
            self.assertEqual(state.read(path)["phase"], "end")


if __name__ == "__main__":
    unittest.main()
