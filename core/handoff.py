"""Markdown + JSON handoff reports, relay status tracking, and session timelines."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from core.basalt_manager import get_memory_telemetry
from core.paths import (
    LATEST_REPORT_PATH,
    RELAY_STATUS_PATH,
    SESSIONS_DIR,
    ensure_runtime_dirs,
)

_JSON_BLOCK_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.IGNORECASE | re.DOTALL)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class HandoffReport:
    schema: str = "kotor2-relay/v1"
    session_id: str = ""
    seq: int = 0
    from_nest: str = ""
    to_nest: str = ""
    incident_id: str = ""
    status: str = "OK"
    reason: str = ""
    question: str = ""
    directive: str = ""
    directive_ttl_steps: int = 4
    summary_md: str = ""
    screenshot_path: str = ""
    game_state: dict[str, Any] = field(default_factory=dict)
    data: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "HandoffReport":
        known_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in payload.items() if k in known_fields}
        return cls(**filtered)


def _atomic_write_text(path: Path, content: str, retries: int = 5) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
    tmp_path.write_text(content, encoding="utf-8")
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(0.05 * (attempt + 1))
    try:
        tmp_path.unlink(missing_ok=True)
    except OSError:
        pass
    if last_exc:
        raise last_exc


def update_relay_status(**kwargs: Any) -> dict[str, Any]:
    """Atomically merge fields into logs/runtime/relay_status.json."""
    ensure_runtime_dirs()
    current: dict[str, Any] = {
        "active_agent": None,
        "lock_held": False,
        "session_id": None,
        "updated_at": _utc_now_iso(),
        "memory": None,
        "latest_report_path": None,
        "events": [],
    }
    if RELAY_STATUS_PATH.is_file():
        for _ in range(3):
            try:
                loaded = json.loads(RELAY_STATUS_PATH.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    current.update(loaded)
                break
            except Exception:
                time.sleep(0.02)

    event_to_append = kwargs.pop("append_event", None)
    for key, value in kwargs.items():
        current[key] = value

    events = current.get("events")
    if not isinstance(events, list):
        events = []
    if event_to_append is not None:
        events.append(event_to_append)
    current["events"] = events[-50:]
    current["updated_at"] = _utc_now_iso()

    _atomic_write_text(
        RELAY_STATUS_PATH,
        json.dumps(current, indent=2, ensure_ascii=False),
    )
    return current


def _render_report_markdown(report: HandoffReport) -> str:
    payload_json = json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
    lines = [
        f"# Relay Report #{report.seq:04d} — {report.from_nest} -> {report.to_nest}",
        "",
        f"- **Schema**: `{report.schema}`",
        f"- **Session**: `{report.session_id}`",
        f"- **Incident**: `{report.incident_id or '-'}`",
        f"- **Status**: `{report.status}`",
        f"- **Created At**: `{report.created_at}`",
    ]
    if report.reason:
        lines.append(f"- **Reason**: {report.reason}")
    if report.question:
        lines.append(f"- **Question**: {report.question}")
    if report.directive:
        lines.append(
            f"- **Directive** (TTL {report.directive_ttl_steps} steps): {report.directive}"
        )
    if report.screenshot_path:
        lines.append(f"- **Screenshot**: `{report.screenshot_path}`")

    lines.extend(
        [
            "",
            "## Summary",
            "",
            report.summary_md.strip() if report.summary_md else "_No summary provided._",
            "",
            "## Structured Payload",
            "",
            "```json",
            payload_json,
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def write_report(report: HandoffReport) -> Path:
    """Write a HandoffReport to the session reports folder, latest_report.md, and relay_status.json."""
    ensure_runtime_dirs()
    if not report.created_at:
        report.created_at = _utc_now_iso()
    if not report.session_id:
        report.session_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    reports_dir = SESSIONS_DIR / report.session_id / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    safe_from = re.sub(r"[^A-Za-z0-9_-]+", "_", report.from_nest or "Unknown")
    safe_to = re.sub(r"[^A-Za-z0-9_-]+", "_", report.to_nest or "Unknown")
    report_path = reports_dir / f"{report.seq:04d}_{safe_from}_to_{safe_to}.md"

    markdown = _render_report_markdown(report)
    _atomic_write_text(report_path, markdown)
    _atomic_write_text(LATEST_REPORT_PATH, markdown)

    update_relay_status(
        session_id=report.session_id,
        latest_report_path=str(report_path),
        memory=get_memory_telemetry(),
        append_event={
            "seq": report.seq,
            "from_nest": report.from_nest,
            "to_nest": report.to_nest,
            "status": report.status,
            "incident_id": report.incident_id,
            "reason": report.reason,
            "report_path": str(report_path),
            "created_at": report.created_at,
        },
    )
    return report_path


def read_report(path: str | Path) -> HandoffReport:
    """Read a Markdown HandoffReport file and parse its trailing JSON block."""
    content = Path(path).read_text(encoding="utf-8")
    matches = list(_JSON_BLOCK_RE.finditer(content))
    if not matches:
        raise ValueError(f"No ```json ... ``` block found in report: {path}")
    raw_json = matches[-1].group(1)
    payload = json.loads(raw_json)
    if not isinstance(payload, dict):
        raise ValueError(f"Report JSON payload is not an object: {path}")
    return HandoffReport.from_dict(payload)


def append_timeline_event(session_id: str, event: dict[str, Any]) -> Path:
    """Append a structured JSONL event to logs/sessions/<session_id>/timeline.jsonl."""
    ensure_runtime_dirs()
    session_dir = SESSIONS_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    timeline_path = session_dir / "timeline.jsonl"

    record = {
        "ts": event.get("ts") or _utc_now_iso(),
        "pid": event.get("pid", os.getpid()),
        "monotonic_s": event.get("monotonic_s", round(time.monotonic(), 6)),
        "nest": event.get("nest", ""),
        "event": event.get("event", ""),
        "seq": event.get("seq", 0),
        "incident_id": event.get("incident_id", ""),
        "detail": event.get("detail", {}),
    }
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with timeline_path.open("a", encoding="utf-8") as handle:
        handle.write(line)
    return timeline_path


def list_incident_reports(
    session_id: str,
    incident_id: str,
    from_nests: set[str] | None = None,
) -> list[HandoffReport]:
    """Return all HandoffReports for a session matching incident_id (and optional from_nests)."""
    reports_dir = SESSIONS_DIR / session_id / "reports"
    if not reports_dir.is_dir():
        return []

    results: list[HandoffReport] = []
    for md_file in sorted(reports_dir.glob("*.md")):
        try:
            rep = read_report(md_file)
        except Exception:
            continue
        if incident_id and rep.incident_id != incident_id:
            continue
        if from_nests is not None and rep.from_nest not in from_nests:
            continue
        results.append(rep)
    return results
