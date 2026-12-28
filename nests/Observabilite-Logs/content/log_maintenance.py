"""Outil d'audit, de diagnostic et de rotation securisee des logs/memoires KotOR 2 Autoplay."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.paths import (  # noqa: E402
    RELAY_STATUS_PATH,
    SESSIONS_DIR,
    TACTICS_MEMORY_PATH,
    UI_KNOWLEDGE_PATH,
)

MIN_KEEP_LIVE = 10
ACTIVE_PROTECT_SECONDS = 120.0
EXPECTED_UI_SIG_LEN = 32 * 24  # 768 valeurs (grille grise 32x24)
KNOWN_TACTIC_OUTCOMES = frozenset({"pending", "verified", "failed"})

_PREFIX_TS_RE = re.compile(r"^(chargen|levelup)_(\d{8})_(\d{6})(?:_step(\d+))?$")


def _atomic_write_json(path: Path, payload: Any) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _dir_latest_mtime(sdir: Path) -> float:
    latest = sdir.stat().st_mtime
    try:
        for child in sdir.iterdir():
            try:
                cm = child.stat().st_mtime
                if cm > latest:
                    latest = cm
            except OSError:
                continue
    except OSError:
        pass
    return latest


def _inspect_jsonl(path: Path) -> tuple[list[dict[str, Any]], bool, bool]:
    """Lit un JSONL et renvoie (records_valides, derniere_ligne_tronquee, est_vide)."""
    try:
        raw_lines = [
            ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()
        ]
    except OSError:
        return [], True, False

    if not raw_lines:
        return [], False, True

    records: list[dict[str, Any]] = []
    truncated_tail = False
    for idx, ln in enumerate(raw_lines):
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                records.append(obj)
            elif idx == len(raw_lines) - 1:
                truncated_tail = True
        except json.JSONDecodeError:
            if idx == len(raw_lines) - 1:
                truncated_tail = True
    return records, truncated_tail, False


def _any_jsonl_truncated(sdir: Path) -> bool:
    try:
        for child in sdir.iterdir():
            if child.is_file() and child.suffix == ".jsonl":
                _, trunc, _ = _inspect_jsonl(child)
                if trunc:
                    return True
    except OSError:
        return True
    return False


def _is_test_relay_event(ev: dict[str, Any]) -> bool:
    if not isinstance(ev, dict):
        return False
    sid = str(ev.get("session_id") or "")
    inc = str(ev.get("incident_id") or "")
    rp = str(ev.get("report_path") or "").replace("\\", "/")
    if sid.startswith("test_") or inc.startswith("test_"):
        return True
    if "/sessions/test_" in rp:
        return True
    return False


def classify_session_dir(
    sdir: Path,
    *,
    now: float | None = None,
    protect_seconds: float = ACTIVE_PROTECT_SECONDS,
) -> dict[str, Any]:
    """Classe un dossier de logs/sessions/ en preservant par defaut tout dossier actif, vide, tronque ou inconnu."""
    name = sdir.name
    now_ts = time.time() if now is None else float(now)
    mtime = _dir_latest_mtime(sdir)
    is_recent = (now_ts - mtime) < float(protect_seconds)

    def _result(kind: str, live: bool, protected: bool = False, reason: str = "") -> dict[str, Any]:
        if is_recent:
            protected = True
            reason = reason or "recently_modified"
        return {
            "name": name,
            "kind": kind,
            "live": live,
            "protected": protected,
            "protect_reason": reason,
            "mtime": mtime,
        }

    # 1. Dossiers explicitement prefixes test_
    if name.startswith("test_"):
        if _any_jsonl_truncated(sdir):
            return _result("test_artifact", live=False, protected=True, reason="truncated_jsonl_tail")
        return _result("test_artifact", live=False, protected=False)

    # 2. Dossier vide / en cours d'initialisation
    try:
        children = list(sdir.iterdir())
    except OSError:
        return _result("unknown", live=False, protected=True, reason="unreadable_dir")
    if not children:
        return _result("initializing", live=False, protected=True, reason="empty_dir")

    # 3. Session creation de personnage (chargen.jsonl)
    cg_jsonl = sdir / "chargen.jsonl"
    if cg_jsonl.is_file():
        records, trunc, is_empty = _inspect_jsonl(cg_jsonl)
        if is_empty:
            return _result("initializing", live=False, protected=True, reason="empty_jsonl")
        if trunc:
            return _result("live_chargen", live=True, protected=True, reason="truncated_jsonl_tail")
        start_ev = records[0] if records and records[0].get("event") == "start" else {}
        if not start_ev:
            return _result("unknown", live=False, protected=True, reason="missing_start_event")
        dry = start_ev.get("dry_run") is True
        bmode = str(start_ev.get("backend_mode") or "")
        live_flag = start_ev.get("live")
        decs = [r for r in records if r.get("event") == "decision"]
        if dry or bmode == "mock":
            return _result("test_artifact", live=False, protected=False)
        if live_flag is False and (not decs or all(float(r.get("backend_s") or 0.0) < 0.05 for r in decs)):
            return _result("test_artifact", live=False, protected=False)
        if live_flag is True:
            return _result("live_chargen", live=True, protected=False)
        return _result("unknown", live=False, protected=True, reason="ambiguous_chargen")

    # 4. Session principale de campagne relais (timeline.jsonl)
    tl_jsonl = sdir / "timeline.jsonl"
    if tl_jsonl.is_file():
        records, trunc, is_empty = _inspect_jsonl(tl_jsonl)
        if is_empty:
            return _result("initializing", live=False, protected=True, reason="empty_jsonl")
        if trunc or _any_jsonl_truncated(sdir):
            return _result("live_relay", live=True, protected=True, reason="truncated_jsonl_tail")
        if not records:
            return _result("unknown", live=False, protected=True, reason="invalid_timeline")
        detail = records[0].get("detail") if isinstance(records[0].get("detail"), dict) else {}
        dry = detail.get("dry_run") is True
        bmode = str(detail.get("backend_mode") or "")
        if dry or bmode == "mock":
            return _result("test_artifact", live=False, protected=False)
        return _result("live_relay", live=True, protected=False)

    # 5. Sous-session Sondeur (_step* ou levelup_* avec sondeur.jsonl)
    sondeur_jsonl = sdir / "sondeur.jsonl"
    if sondeur_jsonl.is_file():
        records, trunc, is_empty = _inspect_jsonl(sondeur_jsonl)
        if is_empty:
            return _result("initializing", live=False, protected=True, reason="empty_jsonl")
        if trunc:
            return _result("live_sondeur", live=True, protected=True, reason="truncated_jsonl_tail")
        first = records[0] if records else {}
        if first.get("dry_run") is True or str(first.get("backend_mode") or "") == "mock":
            return _result("test_artifact", live=False, protected=False)
        return _result("live_sondeur", live=True, protected=False)

    # 6. Session levelup_* (hors sondeur.jsonl)
    if name.startswith("levelup_"):
        lvl_jsonl = sdir / "levelup.jsonl"
        if lvl_jsonl.is_file():
            records, trunc, is_empty = _inspect_jsonl(lvl_jsonl)
            if is_empty:
                return _result("initializing", live=False, protected=True, reason="empty_jsonl")
            if trunc:
                return _result("live_levelup", live=True, protected=True, reason="truncated_jsonl_tail")
            first = records[0] if records else {}
            if first.get("dry_run") is True or str(first.get("backend_mode") or "") == "mock":
                return _result("test_artifact", live=False, protected=False)
            return _result("live_levelup", live=True, protected=False)
        return _result("live_levelup", live=True, protected=True, reason="levelup_no_jsonl")

    # 7. Format inconnu : protege par defaut
    return _result("unknown", live=False, protected=True, reason="unknown_format")


def _parse_prefix_ts(name: str) -> tuple[str, str, float] | None:
    """Extrait (prefix, YYYYMMDD, epoch_local) d'un nom chargen_/levelup_."""
    m = _PREFIX_TS_RE.match(name)
    if not m:
        return None
    prefix, day, hms, _ = m.groups()
    try:
        dt = datetime.strptime(f"{day}_{hms}", "%Y%m%d_%H%M%S")
        return prefix, day, dt.timestamp()
    except ValueError:
        return None


def _attach_sondeur_parent(item: dict[str, Any], main_sessions: list[dict[str, Any]]) -> str | None:
    """Rattache une sous-session sondeur (_step*) a sa session parente par prefixe/date."""
    name = item["name"]
    if "_step" in name:
        base_prefix = name.split("_step", 1)[0]
        for m in main_sessions:
            if m["name"] == base_prefix:
                return m["name"]

    parsed = _parse_prefix_ts(name)
    if not parsed:
        return None
    prefix, day, child_ts = parsed

    candidates: list[tuple[float, str]] = []
    for m in main_sessions:
        mp = _parse_prefix_ts(m["name"])
        if not mp:
            continue
        m_prefix, m_day, m_ts = mp
        if m_prefix == prefix and m_day == day and m_ts <= child_ts:
            candidates.append((child_ts - m_ts, m["name"]))
    if candidates:
        candidates.sort(key=lambda x: x[0])
        return candidates[0][1]
    return None


def audit_memories(
    *,
    ui_knowledge_path: Path = UI_KNOWLEDGE_PATH,
    tactics_memory_path: Path = TACTICS_MEMORY_PATH,
    relay_status_path: Path = RELAY_STATUS_PATH,
) -> dict[str, Any]:
    """Verifie la sante de ui_knowledge.json, tactics_memory.json et relay_status.json."""
    report: dict[str, Any] = {
        "ui_knowledge": {"exists": False},
        "tactics_memory": {"exists": False},
        "relay_status": {"exists": False},
    }

    if ui_knowledge_path.is_file():
        try:
            raw = json.loads(ui_knowledge_path.read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else []
            stale = [str(e.get("id")) for e in entries if isinstance(e, dict) and e.get("stale")]
            dup_keys: list[str] = []
            bad_sigs: list[str] = []
            zero_probes: list[str] = []
            for e in entries:
                if not isinstance(e, dict):
                    continue
                eid = str(e.get("id") or "?")
                sig = e.get("sig")
                if not isinstance(sig, list) or len(sig) != EXPECTED_UI_SIG_LEN:
                    bad_sigs.append(eid)
                if int(e.get("probes") or 0) == 0:
                    zero_probes.append(eid)
                keys = [str(k.get("key") or "") for k in (e.get("keys") or []) if isinstance(k, dict)]
                if len(keys) != len(set(keys)):
                    dup_keys.append(eid)
            report["ui_knowledge"] = {
                "exists": True,
                "screens": len(entries),
                "expected_sig_len": EXPECTED_UI_SIG_LEN,
                "bad_sig_screens": bad_sigs,
                "zero_probe_screens": zero_probes,
                "stale_screens": stale,
                "duplicate_key_screens": dup_keys,
                "healthy": len(dup_keys) == 0 and len(bad_sigs) == 0,
            }
        except Exception as exc:
            report["ui_knowledge"] = {"exists": True, "healthy": False, "error": str(exc)}

    if tactics_memory_path.is_file():
        try:
            raw = json.loads(tactics_memory_path.read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else []
            lessons = raw.get("combat_lessons") if isinstance(raw, dict) else {}
            by_outcome: dict[str, int] = {}
            for e in entries or []:
                if isinstance(e, dict):
                    raw_val = str(e.get("outcome") or e.get("status") or "").strip().lower()
                    cat = raw_val if raw_val in KNOWN_TACTIC_OUTCOMES else "unknown"
                    by_outcome[cat] = by_outcome.get(cat, 0) + 1
            lessons_count = len(lessons) if isinstance(lessons, (dict, list)) else 0
            report["tactics_memory"] = {
                "exists": True,
                "tactics_count": len(entries or []),
                "by_outcome": by_outcome,
                "combat_lessons_count": lessons_count,
                "healthy": by_outcome.get("unknown", 0) == 0,
            }
        except Exception as exc:
            report["tactics_memory"] = {"exists": True, "healthy": False, "error": str(exc)}

    if relay_status_path.is_file():
        try:
            raw = json.loads(relay_status_path.read_text(encoding="utf-8"))
            events = raw.get("events") if isinstance(raw, dict) and isinstance(raw.get("events"), list) else []
            test_cnt = sum(1 for ev in events if _is_test_relay_event(ev))
            report["relay_status"] = {
                "exists": True,
                "total_events": len(events),
                "live_events": len(events) - test_cnt,
                "test_events": test_cnt,
                "healthy": test_cnt == 0,
            }
        except Exception as exc:
            report["relay_status"] = {"exists": True, "healthy": False, "error": str(exc)}

    return report


def get_status_summary(
    *,
    sessions_dir: Path = SESSIONS_DIR,
    ui_knowledge_path: Path = UI_KNOWLEDGE_PATH,
    tactics_memory_path: Path = TACTICS_MEMORY_PATH,
    relay_status_path: Path = RELAY_STATUS_PATH,
    now: float | None = None,
    protect_seconds: float = ACTIVE_PROTECT_SECONDS,
) -> dict[str, Any]:
    dirs = [p for p in sessions_dir.iterdir() if p.is_dir()] if sessions_dir.is_dir() else []
    classified = sorted(
        [classify_session_dir(d, now=now, protect_seconds=protect_seconds) for d in dirs],
        key=lambda x: x["mtime"],
        reverse=True,
    )
    counts: dict[str, int] = {}
    for item in classified:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    protected = [c["name"] for c in classified if c["protected"]]
    removable_tests = [c["name"] for c in classified if c["kind"] == "test_artifact" and not c["protected"]]
    return {
        "ok": True,
        "total_session_dirs": len(classified),
        "counts_by_kind": counts,
        "latest_live": [c["name"] for c in classified if c["live"]][:10],
        "protected_count": len(protected),
        "protected_sample": protected[:10],
        "test_artifacts_count": counts.get("test_artifact", 0),
        "removable_test_artifacts_count": len(removable_tests),
        "memories": audit_memories(
            ui_knowledge_path=ui_knowledge_path,
            tactics_memory_path=tactics_memory_path,
            relay_status_path=relay_status_path,
        ),
    }


def clean_tests(
    *,
    sessions_dir: Path = SESSIONS_DIR,
    dry_run: bool = False,
    now: float | None = None,
    protect_seconds: float = ACTIVE_PROTECT_SECONDS,
) -> dict[str, Any]:
    """Ne supprime QUE les artefacts de tests identifies avec certitude et non proteges."""
    dirs = [p for p in sessions_dir.iterdir() if p.is_dir()] if sessions_dir.is_dir() else []
    classified = sorted(
        [classify_session_dir(d, now=now, protect_seconds=protect_seconds) for d in dirs],
        key=lambda x: x["mtime"],
        reverse=True,
    )

    removed: list[str] = []
    skipped_protected: list[dict[str, str]] = []

    for item in classified:
        if item["kind"] != "test_artifact":
            continue
        if item["protected"]:
            skipped_protected.append({"name": item["name"], "reason": item["protect_reason"]})
            continue
        removed.append(item["name"])
        if not dry_run:
            shutil.rmtree(sessions_dir / item["name"], ignore_errors=True)

    return {
        "ok": True,
        "mode": "clean-tests",
        "dry_run": dry_run,
        "removed_count": len(removed),
        "removed": removed,
        "skipped_protected_count": len(skipped_protected),
        "skipped_protected": skipped_protected,
    }


def prune_sessions(
    keep_live: int = 12,
    dry_run: bool = False,
    *,
    sessions_dir: Path = SESSIONS_DIR,
    now: float | None = None,
    protect_seconds: float = ACTIVE_PROTECT_SECONDS,
) -> dict[str, Any]:
    """Rotation des sessions live (plancher >= 10), rattachement des sondes au parent et preservation des dossiers proteges."""
    keep_n = max(MIN_KEEP_LIVE, int(keep_live))
    dirs = [p for p in sessions_dir.iterdir() if p.is_dir()] if sessions_dir.is_dir() else []
    classified = sorted(
        [classify_session_dir(d, now=now, protect_seconds=protect_seconds) for d in dirs],
        key=lambda x: x["mtime"],
        reverse=True,
    )

    main_kinds = ("live_relay", "live_chargen", "live_levelup")
    main_sessions = [c for c in classified if c["kind"] in main_kinds]
    kept_main_names: set[str] = set()
    kept_main_count = 0
    oldest_kept_mtime: float | None = None

    for m in main_sessions:
        if m["protected"] or kept_main_count < keep_n:
            kept_main_names.add(m["name"])
            kept_main_count += 1
            oldest_kept_mtime = m["mtime"] if oldest_kept_mtime is None else min(oldest_kept_mtime, m["mtime"])

    removed: list[str] = []
    kept_live: list[str] = []
    protected_kept: list[dict[str, str]] = []

    for item in classified:
        name = item["name"]
        kind = item["kind"]

        # Toujours preserver les dossiers proteges / actifs / inconnus / en cours d'initialisation
        if item["protected"] or kind in ("unknown", "initializing"):
            protected_kept.append({"name": name, "reason": item["protect_reason"] or kind})
            if item["live"]:
                kept_live.append(name)
            continue

        # prune ne touche pas aux artefacts de test (utiliser clean-tests pour cela)
        if kind == "test_artifact":
            continue

        if kind in main_kinds:
            if name in kept_main_names:
                kept_live.append(name)
            else:
                removed.append(name)
                if not dry_run:
                    shutil.rmtree(sessions_dir / name, ignore_errors=True)
            continue

        if kind == "live_sondeur":
            parent = _attach_sondeur_parent(item, main_sessions)
            if parent is not None:
                keep_child = parent in kept_main_names
            else:
                # Orphelin : conserver si plus recent que la plus vieille session principale gardee ou quota non atteint
                keep_child = (kept_main_count < keep_n) or (
                    oldest_kept_mtime is not None and item["mtime"] >= oldest_kept_mtime
                )
            if keep_child:
                kept_live.append(name)
            else:
                removed.append(name)
                if not dry_run:
                    shutil.rmtree(sessions_dir / name, ignore_errors=True)

    return {
        "ok": True,
        "mode": "prune",
        "keep_live_effective": keep_n,
        "dry_run": dry_run,
        "removed_count": len(removed),
        "removed": removed,
        "kept_live_count": len(kept_live),
        "kept_live": kept_live[:20],
        "protected_count": len(protected_kept),
        "protected": protected_kept[:20],
    }


def clean_runtime(
    *,
    relay_status_path: Path = RELAY_STATUS_PATH,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Retire uniquement les evenements test_* de logs/runtime/relay_status.json."""
    if not relay_status_path.is_file():
        return {
            "ok": True,
            "mode": "clean-runtime",
            "dry_run": dry_run,
            "relay_status": {"exists": False, "removed_test_events": 0, "remaining_events": 0},
        }

    raw = json.loads(relay_status_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {"ok": False, "mode": "clean-runtime", "error": "relay_status.json invalide (non-dict)"}

    events = raw.get("events") if isinstance(raw.get("events"), list) else []
    kept = [ev for ev in events if not _is_test_relay_event(ev)]
    removed_count = len(events) - len(kept)

    if not dry_run and removed_count > 0:
        raw["events"] = kept
        _atomic_write_json(relay_status_path, raw)

    return {
        "ok": True,
        "mode": "clean-runtime",
        "dry_run": dry_run,
        "relay_status": {
            "exists": True,
            "removed_test_events": removed_count,
            "remaining_events": len(kept),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Maintenance et audit des logs KotOR 2 Autoplay.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Affiche le bilan des sessions et la sante des memoires Mistral.")

    p_tests = sub.add_parser("clean-tests", help="Supprime uniquement les artefacts de tests unitaires identifies.")
    p_tests.add_argument("--dry-run", action="store_true")

    p_rt = sub.add_parser("clean-runtime", help="Purge les evenements test_* de logs/runtime/relay_status.json.")
    p_rt.add_argument("--dry-run", action="store_true")

    p_prune = sub.add_parser("prune", help="Rotation des sessions live (plancher >= 10) avec preservation des dossiers actifs/inconnus.")
    p_prune.add_argument("--keep-live", type=int, default=12)
    p_prune.add_argument("--dry-run", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(get_status_summary(), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "clean-tests":
        print(json.dumps(clean_tests(dry_run=args.dry_run), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "clean-runtime":
        print(json.dumps(clean_runtime(dry_run=args.dry_run), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "prune":
        print(json.dumps(prune_sessions(keep_live=args.keep_live, dry_run=args.dry_run), indent=2, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
