"""Suivi persistant des interactions PNJ par session pour Kotor2-autoplay.

Evite que le Joueur ne relance indefiniment une conversation avec un PNJ deja
aborde dans le meme module. Stockage JSON dans
`logs/sessions/<session_id>/npc_tracker.json`.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SESSIONS_DIR = PROJECT_ROOT / "logs" / "sessions"


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _poi_npc_id(poi: dict[str, Any]) -> str:
    return str(poi.get("tag") or poi.get("resref") or poi.get("name") or "").strip()


class NpcInteractionTracker:
    """Persiste les PNJ deja abordes par module pour une session donnee."""

    def __init__(
        self,
        session_id: str,
        sessions_dir: Path | str | None = None,
    ) -> None:
        self.session_id = str(session_id).strip() or "default"
        base_dir = Path(sessions_dir) if sessions_dir is not None else DEFAULT_SESSIONS_DIR
        self.path = base_dir / self.session_id / "npc_tracker.json"
        self._spoken: dict[str, set[str]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            self._spoken = {}
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._spoken = {}
            return
        spoken_map = raw.get("spoken") if isinstance(raw, dict) else None
        if not isinstance(spoken_map, dict):
            self._spoken = {}
            return
        self._spoken = {
            _norm(mod): {_norm(npc_id) for npc_id in ids if _norm(npc_id)}
            for mod, ids in spoken_map.items()
            if isinstance(ids, list) and _norm(mod)
        }

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "session_id": self.session_id,
            "spoken": {
                mod: sorted(ids)
                for mod, ids in sorted(self._spoken.items())
                if ids
            },
        }
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def has_spoken(self, module: str, npc_id: str) -> bool:
        mod_k = _norm(module)
        npc_k = _norm(npc_id)
        if not mod_k or not npc_k:
            return False
        return npc_k in self._spoken.get(mod_k, set())

    def mark_spoken(self, module: str, npc_id: str) -> None:
        mod_k = _norm(module)
        npc_k = _norm(npc_id)
        if not mod_k or not npc_k:
            return
        bucket = self._spoken.setdefault(mod_k, set())
        if npc_k not in bucket:
            bucket.add(npc_k)
            self._save()

    def find_nearby_unspoken_npc(
        self,
        pois: list[dict[str, Any]],
        module: str,
        leader_x: float,
        leader_y: float,
        max_dist: float = 8.0,
        *,
        party_names: set[str] | None = None,
        require_conversation: bool = False,
    ) -> dict[str, Any] | None:
        lx = float(leader_x)
        ly = float(leader_y)
        limit = float(max_dist)
        party_low = {_norm(n) for n in (party_names or set()) if _norm(n)}

        best: dict[str, Any] | None = None
        best_dist = limit + 1.0

        for poi in pois:
            if not isinstance(poi, dict):
                continue
            if _norm(poi.get("kind")) != "npc":
                continue
            if require_conversation and not str(poi.get("conversation") or "").strip():
                continue
            npc_id = _poi_npc_id(poi)
            if not npc_id or self.has_spoken(module, npc_id):
                continue
            if party_low and (
                _norm(poi.get("name")) in party_low
                or _norm(poi.get("tag")) in party_low
                or _norm(npc_id) in party_low
            ):
                continue
            try:
                px = float(poi["x"])
                py = float(poi["y"])
            except (KeyError, TypeError, ValueError):
                continue
            dist = math.hypot(px - lx, py - ly)
            if dist <= limit and dist < best_dist:
                best_dist = dist
                best = {**poi, "distance": round(dist, 3)}

        return best
