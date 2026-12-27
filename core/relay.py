"""Sequential relay orchestrator coordinating KotOR 2 nest agents one turn at a time."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from core.basalt_manager import build_backend
from core.handoff import HandoffReport, read_report
from core.paths import ALL_NESTS, PROJECT_ROOT, SESSIONS_DIR, STOP_REQUEST_PATH, ensure_runtime_dirs
from core.run_nest_agent import execute_nest_turn

_TERMINAL_TARGETS = {"", "END", "STOP", "DONE", "USER", "NONE", "Organisateur"}
_TERMINAL_STATUSES = {
    "DONE",
    "COMPLETED",
    "FINISHED",
    "ABORT",
    "ABORTED",
    "ERROR",
    "FAILED",
    "ESCALATE_USER",
    "STUCK_FINAL",
    "STOPPED",
    "STOPPED_BY_USER",
    "BLOCKED",
    "BACKEND_ERROR",
    "ACTION_ERROR",
}


class SequentialRelayOrchestrator:
    """Runs nest agents strictly one at a time, optionally isolating each turn in its own process."""

    def __init__(
        self,
        backend_mode: str = "http",
        isolate_processes: bool = True,
        max_relay_hops: int = 20,
        max_consultations_per_incident: int = 3,
        max_player_steps: int = 8,
        dry_run: bool = False,
        continuous: bool = False,
        mock_script_path: str | Path | None = None,
        mock_backend: Any = None,
        mock_state_path: str | Path | None = None,
    ) -> None:
        self.backend_mode = backend_mode
        self.isolate_processes = bool(isolate_processes)
        self.max_relay_hops = int(max_relay_hops)
        self.max_consultations_per_incident = int(max_consultations_per_incident)
        self.max_player_steps = int(max_player_steps)
        self.dry_run = bool(dry_run)
        self.continuous = bool(continuous)
        self.mock_script_path = Path(mock_script_path) if mock_script_path else None
        self.mock_backend = mock_backend
        self.mock_state_path = Path(mock_state_path) if mock_state_path else None

    def _run_subprocess_turn(
        self,
        nest: str,
        session_id: str,
        seq: int,
        input_report_path: Path | None,
        mock_state_path: Path | None,
        question: str,
        goal: str,
    ) -> tuple[HandoffReport, Path]:
        session_dir = SESSIONS_DIR / session_id
        session_dir.mkdir(parents=True, exist_ok=True)
        output_path_file = session_dir / f"hop_{seq:04d}_report_path.txt"

        cmd = [
            sys.executable,
            "-B",
            "-m",
            "core.run_nest_agent",
            "--nest",
            nest,
            "--session-id",
            session_id,
            "--seq",
            str(seq),
            "--backend",
            self.backend_mode,
            "--output-path-file",
            str(output_path_file),
            "--max-steps",
            str(self.max_player_steps),
            "--max-consultations",
            str(self.max_consultations_per_incident),
        ]
        if input_report_path is not None:
            cmd.extend(["--input-report", str(input_report_path)])
        if self.dry_run:
            cmd.append("--dry-run")
        if self.continuous:
            cmd.append("--continuous")
        if self.mock_script_path is not None:
            cmd.extend(["--mock-script", str(self.mock_script_path)])
        if mock_state_path is not None:
            cmd.extend(["--mock-state", str(mock_state_path)])
        if question:
            cmd.extend(["--question", question])
        if goal:
            cmd.extend(["--goal", goal])

        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Subprocess for nest '{nest}' (hop {seq}) failed with exit code {proc.returncode}.\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )

        report_path_str = ""
        if output_path_file.is_file():
            report_path_str = output_path_file.read_text(encoding="utf-8").strip()
        if not report_path_str:
            for line in reversed(proc.stdout.splitlines()):
                if line.startswith("[RELAY_REPORT] "):
                    report_path_str = line[len("[RELAY_REPORT] ") :].strip()
                    break
        if not report_path_str:
            raise RuntimeError(
                f"Subprocess for nest '{nest}' exited 0 but did not report output path.\nSTDOUT:\n{proc.stdout}"
            )

        report_path = Path(report_path_str)
        report = read_report(report_path)
        return report, report_path

    def run(
        self,
        start_nest: str = "Joueur",
        question: str = "",
        goal: str = "",
        session_id: str | None = None,
        single_turn: bool = False,
    ) -> dict[str, Any]:
        """Run the sequential relay loop starting at start_nest."""
        ensure_runtime_dirs()
        if start_nest not in ALL_NESTS:
            raise ValueError(f"Unknown start_nest '{start_nest}'. Expected one of {ALL_NESTS}.")

        sid = session_id or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        session_dir = SESSIONS_DIR / sid
        session_dir.mkdir(parents=True, exist_ok=True)

        effective_mock_state = self.mock_state_path
        if self.mock_script_path is not None and effective_mock_state is None:
            effective_mock_state = session_dir / "mock_state.json"

        shared_backend = None
        if not self.isolate_processes:
            shared_backend = self.mock_backend or build_backend(
                backend_mode=self.backend_mode,
                mock_script_path=self.mock_script_path,
                mock_state_path=effective_mock_state,
                default_nest=start_nest,
            )

        current_nest = start_nest
        current_input_report: HandoffReport | None = None
        current_input_path: Path | None = None
        reports: list[HandoffReport] = []
        report_paths: list[Path] = []
        final_status = "MAX_HOPS_REACHED"

        max_hops = 1 if single_turn else (max(self.max_relay_hops, 10000) if self.continuous else self.max_relay_hops)

        for hop in range(1, max_hops + 1):
            if STOP_REQUEST_PATH.is_file():
                try:
                    STOP_REQUEST_PATH.unlink(missing_ok=True)
                except OSError:
                    pass
                final_status = "STOPPED_BY_USER"
                break

            hop_question = question if hop == 1 else ""
            hop_goal = goal if (hop == 1 or (self.continuous and current_nest == "Joueur")) else ""

            if self.isolate_processes:
                report, report_path = self._run_subprocess_turn(
                    nest=current_nest,
                    session_id=sid,
                    seq=hop,
                    input_report_path=current_input_path,
                    mock_state_path=effective_mock_state,
                    question=hop_question,
                    goal=hop_goal,
                )
            else:
                report, report_path = execute_nest_turn(
                    nest=current_nest,
                    session_id=sid,
                    seq=hop,
                    input_report=current_input_report,
                    input_report_path=current_input_path,
                    backend=shared_backend,
                    backend_mode=self.backend_mode,
                    mock_script_path=self.mock_script_path,
                    mock_state_path=effective_mock_state,
                    dry_run=self.dry_run,
                    max_steps=self.max_player_steps,
                    question=hop_question,
                    goal=hop_goal,
                    max_consultations=self.max_consultations_per_incident,
                    continuous=self.continuous,
                )

            reports.append(report)
            report_paths.append(report_path)

            if single_turn:
                final_status = report.status or "OK"
                break

            next_nest = (report.to_nest or "").strip()
            status_upper = (report.status or "").strip().upper()
            if (
                next_nest in _TERMINAL_TARGETS
                or status_upper in _TERMINAL_STATUSES
                or next_nest not in ALL_NESTS
            ):
                if STOP_REQUEST_PATH.is_file():
                    try:
                        STOP_REQUEST_PATH.unlink(missing_ok=True)
                    except OSError:
                        pass
                    final_status = "STOPPED_BY_USER"
                else:
                    final_status = report.status or "DONE"
                break

            current_nest = next_nest
            current_input_report = report
            current_input_path = report_path

        final_report = reports[-1] if reports else None
        return {
            "session_id": sid,
            "status": final_status,
            "hops": len(reports),
            "reports": [r.to_dict() for r in reports],
            "report_paths": [str(p) for p in report_paths],
            "timeline_path": str(session_dir / "timeline.jsonl"),
            "final_report": final_report.to_dict() if final_report else None,
        }
