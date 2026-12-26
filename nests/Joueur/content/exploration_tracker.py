"""Suivi persistant d'exploration par module et session (secteurs visites, contenants fouilles, verrous connus)."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SESSIONS_DIR = PROJECT_ROOT / "logs" / "sessions"


def _norm(val: Any) -> str:
    return str(val or "").strip().lower()


def _norm_sector(val: Any) -> str:
    return str(val or "").strip().upper()


class ExplorationTracker:
    """Persiste les secteurs visites, POI fouilles et portes/coffres verrouilles par module."""

    def __init__(
        self,
        session_id: str,
        sessions_dir: Path | str | None = None,
    ) -> None:
        self.session_id = str(session_id).strip() or "default"
        base_dir = Path(sessions_dir) if sessions_dir is not None else DEFAULT_SESSIONS_DIR
        self.path = base_dir / self.session_id / "exploration_tracker.json"
        self._visited_sectors: dict[str, list[str]] = {}
        self._looted_pois: dict[str, set[str]] = {}
        self._locked_pois: dict[str, set[str]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        for mod, secs in (raw.get("visited_sectors") or {}).items():
            mk = _norm(mod)
            if mk and isinstance(secs, list):
                self._visited_sectors[mk] = [s for s in (_norm_sector(x) for x in secs) if s]
        for mod, tags in (raw.get("looted_pois") or {}).items():
            mk = _norm(mod)
            if mk and isinstance(tags, list):
                self._looted_pois[mk] = {t for t in (_norm(x) for x in tags) if t}
        for mod, tags in (raw.get("locked_pois") or {}).items():
            mk = _norm(mod)
            if mk and isinstance(tags, list):
                self._locked_pois[mk] = {t for t in (_norm(x) for x in tags) if t}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "session_id": self.session_id,
            "visited_sectors": self._visited_sectors,
            "looted_pois": {m: sorted(v) for m, v in sorted(self._looted_pois.items()) if v},
            "locked_pois": {m: sorted(v) for m, v in sorted(self._locked_pois.items()) if v},
        }
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def record_sector(self, module: str, sector: str) -> None:
        mk = _norm(module)
        sk = _norm_sector(sector)
        if not mk or not sk or mk == "dry_run":
            return
        lst = self._visited_sectors.setdefault(mk, [])
        if sk not in lst:
            lst.append(sk)
            self._save()

    def mark_looted(self, module: str, poi_tag: str) -> None:
        mk = _norm(module)
        tk = _norm(poi_tag)
        if not mk or not tk:
            return
        bucket = self._looted_pois.setdefault(mk, set())
        if tk not in bucket:
            bucket.add(tk)
            self._save()

    def mark_locked(self, module: str, poi_tag: str) -> None:
        mk = _norm(module)
        tk = _norm(poi_tag)
        if not mk or not tk:
            return
        bucket = self._locked_pois.setdefault(mk, set())
        if tk not in bucket:
            bucket.add(tk)
            self._save()

    def is_looted(self, module: str, poi_tag: str) -> bool:
        return _norm(poi_tag) in self._looted_pois.get(_norm(module), set())

    def is_known_locked(self, module: str, poi_tag: str) -> bool:
        return _norm(poi_tag) in self._locked_pois.get(_norm(module), set())

    def visited_sectors(self, module: str) -> list[str]:
        return list(self._visited_sectors.get(_norm(module), []))

    def find_nearest_unexplored_poi(
        self,
        pois: list[dict[str, Any]],
        module: str,
        px: float,
        py: float,
        kinds: tuple[str, ...] = ("transition", "door", "terminal", "workbench", "container"),
    ) -> dict[str, Any] | None:
        mk = _norm(module)
        looted = self._looted_pois.get(mk, set())
        locked = self._locked_pois.get(mk, set())
        best: dict[str, Any] | None = None
        best_dist = float("inf")
        for p in pois:
            if not isinstance(p, dict):
                continue
            kind = _norm(p.get("kind"))
            if kind not in kinds:
                continue
            tag = _norm(p.get("tag") or p.get("name"))
            if not tag or tag in looted or tag in locked:
                continue
            if kind == "door" and p.get("locked"):
                continue
            try:
                dist = math.hypot(float(p["x"]) - float(px), float(p["y"]) - float(py))
            except (KeyError, TypeError, ValueError):
                continue
            if dist < best_dist:
                best_dist = dist
                best = {**p, "distance": round(dist, 2)}
        return best

    def format_prompt_brief(
        self,
        module: str,
        pois: list[dict[str, Any]] | None = None,
        px: float | None = None,
        py: float | None = None,
    ) -> str:
        mk = _norm(module)
        if not mk or mk == "dry_run":
            return ""
        secs = self._visited_sectors.get(mk, [])
        looted = sorted(self._looted_pois.get(mk, set()))
        locked = sorted(self._locked_pois.get(mk, set()))
        if not secs and not looted and not locked:
            return ""
        parts = [f"secteurs visités ({len(secs)}): {', '.join(secs[-10:]) or '-'}"]
        if looted:
            parts.append(f"déjà fouillés/utilisés: {', '.join(looted[-6:])}")
        if locked:
            parts.append(f"verrouillés connus: {', '.join(locked[-6:])}")
        if pois and px is not None and py is not None:
            nxt = self.find_nearest_unexplored_poi(pois, mk, px, py)
            if nxt:
                parts.append(
                    f"suggéré non exploré: {nxt.get('kind')}:{nxt.get('tag')} [{nxt.get('sector')}] ({nxt['distance']:.1f}m)"
                )
        return "MÉMOIRE EXPLORATION : " + " | ".join(parts)
