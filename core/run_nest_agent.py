"""Subprocess entrypoint that runs a single KotOR 2 nest agent turn under SingleAgentLock."""

from __future__ import annotations

import argparse
import inspect
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

from core.basalt_manager import SingleAgentLock, build_backend
from core.campaign import Campaign
from core.objectives import ObjectiveStack, describe
from core.handoff import (
    HandoffReport,
    append_timeline_event,
    list_incident_reports,
    read_report,
    update_relay_status,
    write_report,
)
from core.paths import ALL_NESTS, SPECIALIST_NESTS, ensure_runtime_dirs
from core.specialist_runner import load_nest_module, run_specialist_turn


def _invoke_with_matching_kwargs(fn: Callable[..., Any], candidate_kwargs: dict[str, Any]) -> Any:
    """Call fn passing only the keyword arguments it accepts (unless it accepts **kwargs)."""
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var_kw:
        return fn(**candidate_kwargs)
    filtered = {k: v for k, v in candidate_kwargs.items() if k in params}
    return fn(**filtered)


def execute_nest_turn(
    nest: str,
    session_id: str,
    seq: int = 1,
    input_report: HandoffReport | None = None,
    input_report_path: str | Path | None = None,
    backend: Any = None,
    backend_mode: str = "http",
    mock_script_path: str | Path | None = None,
    mock_state_path: str | Path | None = None,
    dry_run: bool = False,
    max_steps: int = 8,
    question: str = "",
    goal: str = "",
    max_consultations: int = 3,
    max_tool_turns: int = 4,
    continuous: bool = False,
) -> tuple[HandoffReport, Path]:
    """Execute one nest turn under SingleAgentLock, write its HandoffReport, and log timeline events."""
    ensure_runtime_dirs()

    if input_report is None and input_report_path:
        input_report = read_report(input_report_path)

    if input_report is None and (question or goal):
        input_report = HandoffReport(
            session_id=session_id,
            seq=max(0, seq - 1),
            from_nest="Organisateur",
            to_nest=nest,
            incident_id=f"inc_{seq:04d}" if question else "",
            status="REQUEST",
            reason=goal or question,
            question=question,
            directive="",
            summary_md=question or goal,
        )

    if backend is None:
        backend = build_backend(
            backend_mode=backend_mode,
            mock_script_path=mock_script_path,
            mock_state_path=mock_state_path,
            default_nest=nest,
        )

    incident_id = input_report.incident_id if input_report else ""

    with SingleAgentLock(agent_name=nest):
        update_relay_status(
            active_agent=nest,
            lock_held=True,
            session_id=session_id,
        )
        append_timeline_event(
            session_id,
            {
                "nest": nest,
                "event": "agent_start",
                "seq": seq,
                "incident_id": incident_id,
                "detail": {
                    "backend_mode": backend_mode,
                    "dry_run": dry_run,
                    "input_from": input_report.from_nest if input_report else None,
                    "wall_time": time.time(),
                },
            },
        )

        # Le relais transmet seulement le sommet au Joueur. Les consultations
        # hors campagne gardent leur fonctionnement initial.
        plan = None
        if continuous and nest in ("Joueur", "Resolveur"):
            plan = ObjectiveStack(session_id, goal)
            if not plan.path.exists():
                plan.save()

        if nest == "Joueur":
            player_mod = load_nest_module("Joueur", "content/player_agent.py")
            run_player_turn = getattr(player_mod, "run_player_turn")
            report = _invoke_with_matching_kwargs(
                run_player_turn,
                {
                    "backend": backend,
                    "input_report": input_report,
                    "session_id": session_id,
                    "next_seq": seq,
                    "seq": seq,
                    "dry_run": dry_run,
                    "max_steps": max_steps,
                    "goal": describe(plan.top) if plan and plan.top else goal or (input_report.directive if input_report else ""),
                    "objective": plan.top if plan else None,
                    "baseline": plan.state.get("baseline", {}) if plan else None,
                    "continuous": continuous,
                },
            )
        elif nest == "Resolveur":
            solver_mod = load_nest_module("Resolveur", "content/solver_agent.py")
            run_solver_turn = getattr(solver_mod, "run_solver_turn")
            inc_reports = (
                list_incident_reports(
                    session_id,
                    incident_id,
                    from_nests=set(SPECIALIST_NESTS) | {"Sondeur"},
                )
                if incident_id
                else []
            )
            report = _invoke_with_matching_kwargs(
                run_solver_turn,
                {
                    "backend": backend,
                    "input_report": input_report,
                    "plan": plan,
                    "consulted_reports": inc_reports,
                    "incident_reports": inc_reports,
                    "session_id": session_id,
                    "next_seq": seq,
                    "seq": seq,
                    "max_consultations": max_consultations,
                    "dry_run": dry_run,
                },
            )
        elif nest == "Sondeur":
            sondeur_mod = load_nest_module("Sondeur", "content/probe_agent.py")
            run_sondeur_turn = getattr(sondeur_mod, "run_sondeur_turn")
            report = _invoke_with_matching_kwargs(
                run_sondeur_turn,
                {
                    "backend": backend,
                    "input_report": input_report,
                    "session_id": session_id,
                    "next_seq": seq,
                    "dry_run": dry_run,
                    "max_probes": max_tool_turns * 2,
                    "goal": goal or (input_report.directive if input_report else ""),
                },
            )
        else:
            effective_input = input_report or HandoffReport(
                session_id=session_id,
                seq=max(0, seq - 1),
                from_nest="Resolveur",
                to_nest=nest,
                question=question,
                summary_md=question,
            )
            report = run_specialist_turn(
                nest_name=nest,
                backend=backend,
                input_report=effective_input,
                session_id=session_id,
                next_seq=seq,
                max_tool_turns=max_tool_turns,
                dry_run=dry_run,
            )

        if not isinstance(report, HandoffReport):
            raise TypeError(f"Nest '{nest}' did not return a HandoffReport (got {type(report).__name__}).")

        if not report.session_id:
            report.session_id = session_id
        if report.seq <= 0:
            report.seq = seq
        if not report.from_nest:
            report.from_nest = nest

        if nest == "Joueur" and plan:
            plan.player_result(report)
            if report.to_nest == "Resolveur":
                report.data["campaign_brief"] = Campaign(session_id).brief()
        if nest == "Joueur" and report.status == "ESCALATE":
            report.data.setdefault("campaign_brief", Campaign(session_id).brief())
        report_path = write_report(report)

        append_timeline_event(
            session_id,
            {
                "nest": nest,
                "event": "agent_end",
                "seq": seq,
                "incident_id": report.incident_id or incident_id,
                "detail": {
                    "to_nest": report.to_nest,
                    "status": report.status,
                    "report_path": str(report_path),
                    "wall_time": time.time(),
                },
            },
        )

    return report, report_path


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a single KotOR 2 nest agent turn.")
    parser.add_argument("--nest", required=True, choices=list(ALL_NESTS))
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--seq", type=int, default=1)
    parser.add_argument("--input-report", default=None)
    parser.add_argument("--output-path-file", default=None)
    parser.add_argument("--backend", choices=["http", "mock", "opencode"], default="http")
    parser.add_argument("--mock-script", default=None)
    parser.add_argument("--mock-state", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--question", default="")
    parser.add_argument("--goal", default="")
    parser.add_argument("--max-consultations", type=int, default=3)
    parser.add_argument("--max-tool-turns", type=int, default=4)
    parser.add_argument("--continuous", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    _report, report_path = execute_nest_turn(
        nest=args.nest,
        session_id=args.session_id,
        seq=args.seq,
        input_report_path=args.input_report,
        backend_mode=args.backend,
        mock_script_path=args.mock_script,
        mock_state_path=args.mock_state,
        dry_run=args.dry_run,
        max_steps=args.max_steps,
        question=args.question,
        goal=args.goal,
        max_consultations=args.max_consultations,
        max_tool_turns=args.max_tool_turns,
        continuous=args.continuous,
    )

    if args.output_path_file:
        out_file = Path(args.output_path_file)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(str(report_path), encoding="utf-8")

    print(f"[RELAY_REPORT] {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
