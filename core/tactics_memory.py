"""Episodic memory of validated Resolveur tactics & puzzle codes (logs/runtime/tactics_memory.json)."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from core.paths import TACTICS_MEMORY_PATH, ensure_runtime_dirs

_STOPWORDS = {
    "les", "des", "une", "dans", "pour", "avec", "sur", "par", "est", "sont", "pas",
    "plus", "sans", "sous", "aux", "qui", "que", "quoi", "dont", "vers", "mais",
    "joueur", "resolveur", "escalade", "detecte", "detectee", "action", "mode",
}
_TOKEN_RE = re.compile(r"[a-z0-9_éèêàùûôîïç]{3,}", re.IGNORECASE)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _extract_tokens(text: str) -> list[str]:
    seen: list[str] = []
    for m in _TOKEN_RE.finditer((text or "").lower()):
        tok = m.group(0)
        if tok not in _STOPWORDS and tok not in seen:
            seen.append(tok)
    return seen[:24]


class TacticsMemory:
    """Compact persistent index of specialist-backed directives resolved by Resolveur."""

    def __init__(
        self,
        path: Path | str = TACTICS_MEMORY_PATH,
        max_entries: int = 200,
    ) -> None:
        self.path = Path(path)
        self.max_entries = max(10, int(max_entries))

    def _load_raw(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"entries": [], "combat_lessons": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"entries": [], "combat_lessons": {}}
        if isinstance(raw, list):
            return {"entries": [e for e in raw if isinstance(e, dict)], "combat_lessons": {}}
        if not isinstance(raw, dict):
            return {"entries": [], "combat_lessons": {}}
        entries = [e for e in (raw.get("entries") or []) if isinstance(e, dict)]
        lessons = raw.get("combat_lessons") if isinstance(raw.get("combat_lessons"), dict) else {}
        return {"entries": entries, "combat_lessons": lessons}

    def _load_entries(self) -> list[dict[str, Any]]:
        return self._load_raw()["entries"]

    def _save_raw(self, entries: list[dict[str, Any]], combat_lessons: dict[str, Any]) -> None:
        ensure_runtime_dirs()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "kotor2-tactics-memory/v2",
            "updated_at": _utc_now_iso(),
            "entries": entries[-self.max_entries :],
            "combat_lessons": combat_lessons,
        }
        tmp = self.path.with_name(f"{self.path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def _save_entries(self, entries: list[dict[str, Any]]) -> None:
        raw = self._load_raw()
        self._save_raw(entries, raw["combat_lessons"])

    def record_resolution(
        self,
        *,
        module: str,
        reason: str,
        directive: str,
        specialists: list[str] | None = None,
        incident_id: str = "",
        outcome: str = "pending",
    ) -> dict[str, Any] | None:
        clean_dir = (directive or "").strip()
        clean_reason = (reason or "").strip()
        if not clean_dir or not clean_reason:
            return None
        mod_low = (module or "global").strip().lower() or "global"
        # Ne jamais polluer la memoire tactique de production avec des sessions dry_run
        if mod_low == "dry_run" and self.path.resolve() == Path(TACTICS_MEMORY_PATH).resolve():
            return None
        tokens = _extract_tokens(clean_reason)
        sig = f"{mod_low}::{'_'.join(sorted(tokens[:8]))}"

        raw = self._load_raw()
        entries = raw["entries"]
        specs = sorted({str(s).strip() for s in (specialists or []) if str(s).strip()})

        for existing in entries:
            if existing.get("signature") == sig:
                existing["directive"] = clean_dir
                existing["reason"] = clean_reason[:240]
                existing["tokens"] = tokens
                if specs:
                    existing["specialists"] = specs
                existing["hits"] = int(existing.get("hits", 1)) + 1
                existing["incident_id"] = incident_id or existing.get("incident_id", "")
                if outcome in ("pending", "verified", "failed"):
                    existing["outcome"] = outcome
                existing["updated_at"] = _utc_now_iso()
                self._save_raw(entries, raw["combat_lessons"])
                return existing

        record = {
            "module": mod_low,
            "signature": sig,
            "reason": clean_reason[:240],
            "tokens": tokens,
            "directive": clean_dir,
            "specialists": specs,
            "hits": 1,
            "outcome": outcome if outcome in ("pending", "verified", "failed") else "pending",
            "success_count": 1 if outcome == "verified" else 0,
            "fail_count": 1 if outcome == "failed" else 0,
            "incident_id": incident_id,
            "updated_at": _utc_now_iso(),
        }
        entries.append(record)
        self._save_raw(entries, raw["combat_lessons"])
        return record

    def mark_outcome(
        self,
        incident_id: str,
        *,
        succeeded: bool,
        note: str = "",
    ) -> dict[str, Any] | None:
        """Confirme (verified) ou infirme (failed) une directive apres execution par Joueur."""
        inc = str(incident_id or "").strip()
        if not inc:
            return None
        raw = self._load_raw()
        entries = raw["entries"]
        for entry in reversed(entries):
            if entry.get("incident_id") != inc:
                continue
            if succeeded:
                entry["success_count"] = int(entry.get("success_count", 0)) + 1
                entry["outcome"] = "verified"
            else:
                entry["fail_count"] = int(entry.get("fail_count", 0)) + 1
                if int(entry["fail_count"]) > int(entry.get("success_count", 0)):
                    entry["outcome"] = "failed"
            if note:
                entry["last_outcome_note"] = str(note)[:180]
            entry["updated_at"] = _utc_now_iso()
            self._save_raw(entries, raw["combat_lessons"])
            return entry
        return None

    def record_combat_lesson(
        self,
        target_name: str,
        *,
        counter_dr: bool = False,
        effective_key: str = "",
        notes: str = "",
    ) -> dict[str, Any] | None:
        """Memorise une adaptation tactique observee face a un type d'ennemi (ex. RD/RES -> pouvoir/arme)."""
        clean_name = str(target_name or "").strip()
        key = clean_name.lower()
        if not key:
            return None
        raw = self._load_raw()
        lessons = raw["combat_lessons"]
        cur = lessons.get(key) if isinstance(lessons.get(key), dict) else {}
        entry = {
            "target_name": clean_name,
            "dr_observed": bool(cur.get("dr_observed") or counter_dr),
            "effective_key": str(effective_key or cur.get("effective_key") or ""),
            "encounters": int(cur.get("encounters", 0)) + 1,
            "notes": str(notes or cur.get("notes") or "")[:200],
            "updated_at": _utc_now_iso(),
        }
        lessons[key] = entry
        # Borner a 100 types d'ennemis les plus recents
        if len(lessons) > 100:
            oldest = sorted(lessons.items(), key=lambda kv: str((kv[1] or {}).get("updated_at") or ""))
            for old_k, _ in oldest[: len(lessons) - 100]:
                lessons.pop(old_k, None)
        self._save_raw(raw["entries"], lessons)
        return entry

    def get_combat_lesson(self, target_name: str) -> dict[str, Any] | None:
        key = str(target_name or "").strip().lower()
        if not key:
            return None
        lessons = self._load_raw()["combat_lessons"]
        val = lessons.get(key)
        return dict(val) if isinstance(val, dict) else None

    def query_similar(
        self,
        module: str,
        reason: str,
        summary_md: str = "",
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        entries = self._load_entries()
        if not entries:
            return []
        mod_low = (module or "").strip().lower()
        q_tokens = set(_extract_tokens(f"{reason} {summary_md}"))
        scored: list[tuple[float, dict[str, Any]]] = []

        for entry in entries:
            e_mod = str(entry.get("module") or "").lower()
            e_tokens = set(entry.get("tokens") or _extract_tokens(str(entry.get("reason") or "")))
            overlap = len(q_tokens & e_tokens)
            same_mod = bool(mod_low and e_mod == mod_low)
            if not same_mod and overlap < 2:
                continue
            if same_mod and overlap == 0 and q_tokens and e_tokens:
                continue
            outcome_bonus = 1.5 if entry.get("outcome") == "verified" else (0.2 if entry.get("outcome") == "failed" else 0.0)
            score = (4.0 if same_mod else 0.5) + overlap * 2.0 + outcome_bonus + min(int(entry.get("hits", 1)) * 0.2, 1.0)
            scored.append((score, entry))

        scored.sort(key=lambda item: (-item[0], str(item[1].get("updated_at") or "")))
        return [item[1] for item in scored[: max(1, int(limit))]]

    @staticmethod
    def format_for_prompt(entries: list[dict[str, Any]]) -> str:
        if not entries:
            return "(aucune tactique mémorisée pour cette situation)"
        lines: list[str] = []
        for idx, e in enumerate(entries, start=1):
            specs = ", ".join(e.get("specialists") or []) or "Resolveur"
            outcome = str(e.get("outcome") or "pending").lower()
            tag = "VALIDÉE" if outcome == "verified" else ("À ÉVITER — A ÉCHOUÉ" if outcome == "failed" else "EN TEST")
            dir_one_line = " / ".join(ln.strip() for ln in str(e.get("directive") or "").splitlines() if ln.strip())
            lines.append(
                f"{idx}. [{tag} | module={e.get('module')} | via {specs}] Problème « {e.get('reason')} » -> Directive : {dir_one_line[:260]}"
            )
        return "\n".join(lines)
