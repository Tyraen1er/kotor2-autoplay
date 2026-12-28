"""Suivi persistant des interactions PNJ par session et par instance (`poi_key`) pour Kotor2-autoplay.

Evite que le Joueur ne relance indefiniment une conversation avec un PNJ deja
aborde dans le meme module, tout en distinguant des PNJ homonymes places a des
coordonnees differentes lorsqu'une cle d'instance `poi_key` / `(x, y)` est fournie.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from exploration_tracker import _keys_match, _resolve_module_and_key  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from core.paths import SESSIONS_DIR as DEFAULT_SESSIONS_DIR  # noqa: E402


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _poi_npc_id(poi: dict[str, Any]) -> str:
    return str(poi.get("tag") or poi.get("resref") or poi.get("name") or "").strip()


class NpcInteractionTracker:
    """Persiste les PNJ deja abordes (dialogue effectivement ouvert) par module/instance."""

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
        tmp = self.path.with_name(f"{self.path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def has_spoken(
        self,
        module: str,
        npc_id: str | dict[str, Any] = "",
        *,
        poi_key: str | None = None,
        x: float | None = None,
        y: float | None = None,
        poi: dict[str, Any] | None = None,
    ) -> bool:
        mod_k, resolved_k = _resolve_module_and_key(
            module,
            npc_id,
            poi_key=poi_key,
            kind="npc" if (poi_key or poi is not None or isinstance(npc_id, dict) or (x is not None and y is not None)) else "",
            x=x,
            y=y,
            poi=poi,
            default_kind="npc",
        )
        if not mod_k or not resolved_k:
            return False
        bucket = self._spoken.get(mod_k, set())
        return any(_keys_match(stored, resolved_k) for stored in bucket)

    def mark_spoken(
        self,
        module: str,
        npc_id: str | dict[str, Any] = "",
        *,
        poi_key: str | None = None,
        x: float | None = None,
        y: float | None = None,
        poi: dict[str, Any] | None = None,
    ) -> None:
        mod_k, resolved_k = _resolve_module_and_key(
            module,
            npc_id,
            poi_key=poi_key,
            kind="npc" if (poi_key or poi is not None or isinstance(npc_id, dict) or (x is not None and y is not None)) else "",
            x=x,
            y=y,
            poi=poi,
            default_kind="npc",
        )
        if not mod_k or not resolved_k:
            return
        bucket = self._spoken.setdefault(mod_k, set())
        if resolved_k not in bucket:
            bucket.add(resolved_k)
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
            if not npc_id or self.has_spoken(module, npc_id, poi=poi):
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
