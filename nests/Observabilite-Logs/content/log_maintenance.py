"""Outil d'audit, de diagnostic et de rotation des logs/memoires KotOR 2 Autoplay."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.paths import SESSIONS_DIR, TACTICS_MEMORY_PATH, UI_KNOWLEDGE_PATH  # noqa: E402


def classify_session_dir(sdir: Path) -> dict[str, Any]:
    """Classe un dossier de logs/sessions/ en live_relay, live_chargen, live_sondeur ou test_artifact."""
    name = sdir.name
    mtime = sdir.stat().st_mtime
    if name.startswith("test_"):
        return {"name": name, "kind": "test_artifact", "live": False, "mtime": mtime}

    cg_jsonl = sdir / "chargen.jsonl"
    if cg_jsonl.is_file():
        try:
            first_lines = [
                json.loads(ln)
                for ln in cg_jsonl.read_text(encoding="utf-8", errors="ignore").splitlines()[:12]
                if ln.strip()
            ]
        except Exception:
            first_lines = []
        if not first_lines:
            return {"name": name, "kind": "test_artifact", "live": False, "mtime": mtime}
        start_ev = first_lines[0] if first_lines[0].get("event") == "start" else {}
        is_live = bool(start_ev.get("live")) and not bool(start_ev.get("dry_run"))
        decs = [r for r in first_lines if r.get("event") == "decision"]
        if not is_live or (decs and all(float(r.get("backend_s") or 0.0) < 0.05 for r in decs)):
            return {"name": name, "kind": "test_artifact", "live": False, "mtime": mtime}
        return {"name": name, "kind": "live_chargen", "live": True, "mtime": mtime}

    sondeur_jsonl = sdir / "sondeur.jsonl"
    if "_step" in name and sondeur_jsonl.is_file():
        return {"name": name, "kind": "live_sondeur", "live": True, "mtime": mtime}

    tl = sdir / "timeline.jsonl"
    if tl.is_file():
        try:
            first = json.loads(tl.read_text(encoding="utf-8", errors="ignore").splitlines()[0])
            dry = bool((first.get("detail") or {}).get("dry_run"))
            bmode = str((first.get("detail") or {}).get("backend_mode") or "")
        except Exception:
            dry, bmode = False, "http"
        if dry or bmode == "mock":
            return {"name": name, "kind": "test_artifact", "live": False, "mtime": mtime}
        return {"name": name, "kind": "live_relay", "live": True, "mtime": mtime}

    return {"name": name, "kind": "unknown", "live": False, "mtime": mtime}


def audit_memories() -> dict[str, Any]:
    """Verifie la sante de ui_knowledge.json et tactics_memory.json."""
    report: dict[str, Any] = {"ui_knowledge": {"exists": False}, "tactics_memory": {"exists": False}}

    if UI_KNOWLEDGE_PATH.is_file():
        try:
            raw = json.loads(UI_KNOWLEDGE_PATH.read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else []
            stale = [e.get("id") for e in entries if isinstance(e, dict) and e.get("stale")]
            dup_keys: list[str] = []
            for e in entries:
                if not isinstance(e, dict):
                    continue
                keys = [str(k.get("key") or "") for k in (e.get("keys") or []) if isinstance(k, dict)]
                if len(keys) != len(set(keys)):
                    dup_keys.append(str(e.get("id")))
            report["ui_knowledge"] = {
                "exists": True,
                "screens": len(entries),
                "stale_screens": stale,
                "duplicate_key_screens": dup_keys,
                "healthy": len(dup_keys) == 0,
            }
        except Exception as exc:
            report["ui_knowledge"] = {"exists": True, "healthy": False, "error": str(exc)}

    if TACTICS_MEMORY_PATH.is_file():
        try:
            raw = json.loads(TACTICS_MEMORY_PATH.read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else []
            lessons = raw.get("combat_lessons") if isinstance(raw, dict) else []
            by_status: dict[str, int] = {}
            for e in entries or []:
                if isinstance(e, dict):
                    st = str(e.get("status") or "verified")
                    by_status[st] = by_status.get(st, 0) + 1
            report["tactics_memory"] = {
                "exists": True,
                "tactics_count": len(entries or []),
                "by_status": by_status,
                "combat_lessons_count": len(lessons or []),
                "healthy": True,
            }
        except Exception as exc:
            report["tactics_memory"] = {"exists": True, "healthy": False, "error": str(exc)}

    return report


def get_status_summary() -> dict[str, Any]:
    dirs = [p for p in SESSIONS_DIR.iterdir() if p.is_dir()] if SESSIONS_DIR.is_dir() else []
    classified = sorted([classify_session_dir(d) for d in dirs], key=lambda x: x["mtime"], reverse=True)
    counts: dict[str, int] = {}
    for item in classified:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return {
        "ok": True,
        "total_session_dirs": len(classified),
        "counts_by_kind": counts,
        "latest_live": [c["name"] for c in classified if c["live"]][:10],
        "test_artifacts_count": counts.get("test_artifact", 0) + counts.get("unknown", 0),
        "memories": audit_memories(),
    }


def prune_sessions(keep_live: int = 12, dry_run: bool = False) -> dict[str, Any]:
    """Supprime tous les artefacts de tests unitaires et garde les `keep_live` sessions live les plus recentes."""
    keep_n = max(3, int(keep_live))
    dirs = [p for p in SESSIONS_DIR.iterdir() if p.is_dir()] if SESSIONS_DIR.is_dir() else []
    classified = sorted([classify_session_dir(d) for d in dirs], key=lambda x: x["mtime"], reverse=True)

    removed: list[str] = []
    kept_live: list[str] = []
    live_main_seen = 0

    for item in classified:
        sdir = SESSIONS_DIR / item["name"]
        if not item["live"]:
            removed.append(item["name"])
            if not dry_run:
                shutil.rmtree(sdir, ignore_errors=True)
            continue

        # Garder les `keep_n` sessions principales (relay + chargen) et leurs sous-sessions sondeur recentes
        if item["kind"] in ("live_relay", "live_chargen"):
            live_main_seen += 1
        if live_main_seen <= keep_n:
            kept_live.append(item["name"])
        else:
            removed.append(item["name"])
            if not dry_run:
                shutil.rmtree(sdir, ignore_errors=True)

    return {
        "ok": True,
        "dry_run": dry_run,
        "removed_count": len(removed),
        "removed": removed,
        "kept_live_count": len(kept_live),
        "kept_live": kept_live[:20],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Maintenance et audit des logs KotOR 2 Autoplay.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Affiche le bilan des sessions et la sante des memoires Mistral.")

    p_prune = sub.add_parser("prune", help="Supprime les sessions de test et garde les N derniers runs live.")
    p_prune.add_argument("--keep-live", type=int, default=12)
    p_prune.add_argument("--dry-run", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(get_status_summary(), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "prune":
        print(json.dumps(prune_sessions(keep_live=args.keep_live, dry_run=args.dry_run), indent=2, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
