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

    def _load_entries(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        entries = raw.get("entries") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            return []
        return [e for e in entries if isinstance(e, dict)]

    def _save_entries(self, entries: list[dict[str, Any]]) -> None:
        ensure_runtime_dirs()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "kotor2-tactics-memory/v1",
            "updated_at": _utc_now_iso(),
            "entries": entries[-self.max_entries :],
        }
        tmp = self.path.with_name(f"{self.path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def record_resolution(
        self,
        *,
        module: str,
        reason: str,
        directive: str,
        specialists: list[str] | None = None,
        incident_id: str = "",
    ) -> dict[str, Any] | None:
        clean_dir = (directive or "").strip()
        clean_reason = (reason or "").strip()
        if not clean_dir or not clean_reason:
            return None
        mod_low = (module or "global").strip().lower() or "global"
        tokens = _extract_tokens(clean_reason)
        sig = f"{mod_low}::{'_'.join(sorted(tokens[:8]))}"

        entries = self._load_entries()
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
                existing["updated_at"] = _utc_now_iso()
                self._save_entries(entries)
                return existing

        record = {
            "module": mod_low,
            "signature": sig,
            "reason": clean_reason[:240],
            "tokens": tokens,
            "directive": clean_dir,
            "specialists": specs,
            "hits": 1,
            "incident_id": incident_id,
            "updated_at": _utc_now_iso(),
        }
        entries.append(record)
        self._save_entries(entries)
        return record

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
            score = (4.0 if same_mod else 0.5) + overlap * 2.0 + min(int(entry.get("hits", 1)) * 0.2, 1.0)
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
            dir_one_line = " / ".join(ln.strip() for ln in str(e.get("directive") or "").splitlines() if ln.strip())
            lines.append(
                f"{idx}. [module={e.get('module')} | via {specs}] Problème « {e.get('reason')} » -> Directive : {dir_one_line[:280]}"
            )
        return "\n".join(lines)
