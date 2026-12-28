"""Suivi persistant d'exploration par instance (`poi_key`), module et session pour nests/Joueur.

Distingue les objets homonymes (ex. les 9 portes `peragusdoor1` ou 6 cylindres `millowplstccylin`
de `101per`) via leur cle d'instance stable :
  `f"{module.lower()}:{kind.lower()}:{tag.lower()}@{round(float(x), 2):.2f},{round(float(y), 2):.2f}"`
(ou le champ `poi_key` deja present sur le POI / retour `navigate_to`, avec repli sur
`module:kind:tag` uniquement lorsqu'aucune coordonnee n'est connue).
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

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from core.paths import SESSIONS_DIR as DEFAULT_SESSIONS_DIR  # noqa: E402
COORD_MATCH_EPSILON_M = 0.15


def _norm(val: Any) -> str:
    return str(val or "").strip().lower()


def _norm_sector(val: Any) -> str:
    return str(val or "").strip().upper()


def make_poi_key(
    module: str,
    kind: str = "poi",
    tag: str = "",
    x: float | None = None,
    y: float | None = None,
    *,
    instance_id: str | int | None = None,
) -> str:
    """Construit une cle d'instance stable `module:kind:tag@x,y` (2 decimales) ou `module:kind:tag`."""
    mod = _norm(module) or "area"
    k = _norm(kind) or "poi"
    t = _norm(tag) or "unnamed"
    if instance_id is not None and str(instance_id).strip():
        return f"{mod}:{k}:{t}#{str(instance_id).strip().lower()}"
    if x is not None and y is not None:
        return f"{mod}:{k}:{t}@{round(float(x), 2):.2f},{round(float(y), 2):.2f}"
    return f"{mod}:{k}:{t}"


def _parse_poi_key(raw_key: str) -> dict[str, Any]:
    """Decompose une cle `mod:kind:tag@x,y` (ou un ancien tag nu) pour comparaison tolerante (.1f vs .2f)."""
    s = _norm(raw_key)
    coords: tuple[float, float] | None = None
    inst: str | None = None
    base = s
    if "@" in s:
        base, coord_part = s.rsplit("@", 1)
        if "," in coord_part:
            cx_s, cy_s = coord_part.split(",", 1)
            try:
                coords = (float(cx_s), float(cy_s))
            except ValueError:
                coords = None
    elif "#" in s:
        base, inst = s.rsplit("#", 1)

    parts = base.split(":")
    if len(parts) >= 3:
        mod, kind, tag = parts[0], parts[1], ":".join(parts[2:])
    elif len(parts) == 2:
        mod, kind, tag = "", parts[0], parts[1]
    else:
        mod, kind, tag = "", "", base
    return {
        "raw": s,
        "module": mod,
        "kind": kind,
        "tag": tag,
        "coords": coords,
        "instance_id": inst,
    }


def _keys_match(stored_key: str, query_key: str) -> bool:
    """Compare une cle stockee et une cle requetee sans confondre deux homonymes a des coordonnees differentes."""
    if not stored_key or not query_key:
        return False
    if _norm(stored_key) == _norm(query_key):
        return True

    ps = _parse_poi_key(stored_key)
    pq = _parse_poi_key(query_key)

    if ps["module"] and pq["module"] and ps["module"] != pq["module"]:
        return False
    if ps["tag"] != pq["tag"]:
        return False
    if ps["kind"] and pq["kind"] and ps["kind"] not in ("poi", "*") and pq["kind"] not in ("poi", "*"):
        if ps["kind"] != pq["kind"]:
            return False

    if ps["instance_id"] is not None or pq["instance_id"] is not None:
        return ps["instance_id"] == pq["instance_id"] and ps["instance_id"] is not None

    # Si l'entree stockee porte des coordonnees d'instance, elle ne matche JAMAIS un tag nu ni une autre position !
    if ps["coords"] is not None:
        if pq["coords"] is None:
            return False
        return math.hypot(ps["coords"][0] - pq["coords"][0], ps["coords"][1] - pq["coords"][1]) <= COORD_MATCH_EPSILON_M

    # Retrocompatibilite : une ancienne entree sans coordonnees matche par tag (dans le meme module)
    return True


def _resolve_module_and_key(
    module: str,
    poi_or_tag: str | dict[str, Any] | None = None,
    *,
    poi_key: str | None = None,
    kind: str = "",
    x: float | None = None,
    y: float | None = None,
    poi: dict[str, Any] | None = None,
    default_kind: str = "poi",
) -> tuple[str, str]:
    """Normalise (module, resolved_key) depuis tous les styles d'appels possibles."""
    poi_dict: dict[str, Any] | None = None
    tag_str = ""
    if isinstance(poi_or_tag, dict):
        poi_dict = poi_or_tag
    elif poi_or_tag is not None:
        tag_str = str(poi_or_tag).strip()
    if isinstance(poi, dict):
        poi_dict = poi

    mod = _norm(module)
    # Autoriser aussi un appel a 1 seul argument contenant deja une poi_key complete "101per:door:tag@x,y"
    if ":" in mod and not tag_str and not poi_key and poi_dict is None:
        parsed_m = _parse_poi_key(mod)
        if parsed_m["module"] and parsed_m["tag"]:
            return parsed_m["module"], _norm(module)

    explicit_key = _norm(poi_key or (poi_dict.get("poi_key") if poi_dict else ""))
    if explicit_key:
        parsed_e = _parse_poi_key(explicit_key)
        eff_mod = mod or parsed_e["module"]
        if parsed_e["module"]:
            return eff_mod, explicit_key
        if eff_mod:
            return eff_mod, f"{eff_mod}:{explicit_key}"
        return eff_mod, explicit_key

    # Si tag_str est deja une poi_key ("101per:door:peragusdoor1@-5.00,10.00" ou "door:peragusdoor1@-5.00,10.00")
    if tag_str and (":" in tag_str or "@" in tag_str):
        parsed_t = _parse_poi_key(tag_str)
        eff_mod = mod or parsed_t["module"]
        if parsed_t["module"]:
            return eff_mod, _norm(tag_str)
        eff_kind = _norm(kind) or parsed_t["kind"] or default_kind
        if parsed_t["coords"] is not None and eff_mod:
            return eff_mod, make_poi_key(
                eff_mod,
                eff_kind,
                parsed_t["tag"],
                parsed_t["coords"][0],
                parsed_t["coords"][1],
            )
        if eff_mod and parsed_t["tag"]:
            return eff_mod, f"{eff_mod}:{eff_kind}:{parsed_t['tag']}"

    if poi_dict is not None:
        p_tag = _norm(tag_str or poi_dict.get("tag") or poi_dict.get("resref") or poi_dict.get("name"))
        p_kind = _norm(kind or poi_dict.get("kind")) or default_kind
        px = x if x is not None else poi_dict.get("x")
        py = y if y is not None else poi_dict.get("y")
        inst_id = poi_dict.get("instance_id")
        if not p_tag:
            return mod, ""
        if px is not None and py is not None:
            try:
                return mod, make_poi_key(mod, p_kind, p_tag, float(px), float(py), instance_id=inst_id)
            except (TypeError, ValueError):
                pass
        return mod, make_poi_key(mod, p_kind, p_tag, instance_id=inst_id)

    clean_tag = _norm(tag_str)
    if not clean_tag:
        return mod, ""
    if x is not None and y is not None:
        return mod, make_poi_key(mod, _norm(kind) or default_kind, clean_tag, float(x), float(y))
    if kind:
        return mod, make_poi_key(mod, _norm(kind), clean_tag)
    # Appel historique `(module, tag)` sans coordonnees ni kind : conserver tel quel pour retrocompatibilite
    return mod, clean_tag


class ExplorationTracker:
    """Persiste les secteurs visites, contenants fouilles, verrous connus et PNJ abordes par instance (`poi_key`)."""

    def __init__(
        self,
        session_id: str,
        sessions_dir: Path | str | None = None,
    ) -> None:
        self.session_id = str(session_id).strip() or "default"
        base_dir = Path(sessions_dir) if sessions_dir is not None else DEFAULT_SESSIONS_DIR
        self.session_dir = base_dir / self.session_id
        self.path = self.session_dir / "exploration_tracker.json"
        self._legacy_path = self.session_dir / "exploration_state.json"
        self._visited_sectors: dict[str, list[str]] = {}
        self._looted_pois: dict[str, set[str]] = {}
        self._locked_pois: dict[str, set[str]] = {}
        self._spoken_pois: dict[str, set[str]] = {}
        self._load()

    def _load(self) -> None:
        load_path = self.path if self.path.is_file() else (self._legacy_path if self._legacy_path.is_file() else None)
        if load_path is None:
            return
        try:
            raw = json.loads(load_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        for mod, secs in (raw.get("visited_sectors") or {}).items():
            mk = _norm(mod)
            if mk and isinstance(secs, list):
                self._visited_sectors[mk] = [s for s in (_norm_sector(x) for x in secs) if s]

        looted_raw = raw.get("looted_pois") if "looted_pois" in raw else raw.get("looted")
        for mod, keys in (looted_raw or {}).items():
            mk = _norm(mod)
            if mk and isinstance(keys, (list, set)):
                self._looted_pois[mk] = {t for t in (_norm(x) for x in keys) if t}

        locked_raw = raw.get("locked_pois") if "locked_pois" in raw else raw.get("locked")
        for mod, keys in (locked_raw or {}).items():
            mk = _norm(mod)
            if mk and isinstance(keys, (list, set)):
                self._locked_pois[mk] = {t for t in (_norm(x) for x in keys) if t}

        spoken_raw = (
            raw.get("spoken_pois")
            if "spoken_pois" in raw
            else (raw.get("spoken_npcs") if "spoken_npcs" in raw else raw.get("spoken"))
        )
        for mod, keys in (spoken_raw or {}).items():
            mk = _norm(mod)
            if mk and isinstance(keys, (list, set)):
                self._spoken_pois[mk] = {t for t in (_norm(x) for x in keys) if t}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "session_id": self.session_id,
            "visited_sectors": self._visited_sectors,
            "looted_pois": {m: sorted(v) for m, v in sorted(self._looted_pois.items()) if v},
            "locked_pois": {m: sorted(v) for m, v in sorted(self._locked_pois.items()) if v},
            "spoken_pois": {m: sorted(v) for m, v in sorted(self._spoken_pois.items()) if v},
        }
        tmp = self.path.with_name(f"{self.path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def record_sector(self, module: str, sector: str) -> None:
        mk = _norm(module)
        sk = _norm_sector(sector)
        if not mk or not sk or mk == "dry_run":
            return
        lst = self._visited_sectors.setdefault(mk, [])
        if sk not in lst:
            lst.append(sk)
            self._save()

    @staticmethod
    def _add_key_to_bucket(bucket: set[str], new_key: str) -> bool:
        for existing in bucket:
            if _keys_match(existing, new_key) and ("@" in existing or "@" not in new_key):
                return False
        # Si on remplace un doublon identique a precision differente, ajouter la nouvelle cle
        if new_key not in bucket:
            bucket.add(new_key)
            return True
        return False

    @staticmethod
    def _bucket_matches(bucket: set[str], query_key: str) -> bool:
        if not bucket or not query_key:
            return False
        return any(_keys_match(stored, query_key) for stored in bucket)

    # --- Verrous (portes / contenants verrouilles) ---

    def mark_locked(
        self,
        module: str,
        poi_tag: str | dict[str, Any] = "",
        *,
        poi_key: str | None = None,
        kind: str = "",
        x: float | None = None,
        y: float | None = None,
        poi: dict[str, Any] | None = None,
    ) -> str:
        mk, rk = _resolve_module_and_key(
            module,
            poi_tag,
            poi_key=poi_key,
            kind=kind,
            x=x,
            y=y,
            poi=poi,
            default_kind="door",
        )
        if not mk or not rk:
            return ""
        bucket = self._locked_pois.setdefault(mk, set())
        if self._add_key_to_bucket(bucket, rk):
            self._save()
        return rk

    def is_locked(
        self,
        module: str,
        poi_tag: str | dict[str, Any] = "",
        *,
        poi_key: str | None = None,
        kind: str = "",
        x: float | None = None,
        y: float | None = None,
        poi: dict[str, Any] | None = None,
    ) -> bool:
        mk, rk = _resolve_module_and_key(
            module,
            poi_tag,
            poi_key=poi_key,
            kind=kind,
            x=x,
            y=y,
            poi=poi,
            default_kind="",
        )
        if not mk or not rk:
            return False
        return self._bucket_matches(self._locked_pois.get(mk, set()), rk)

    # Alias historique
    is_known_locked = is_locked

    def unmark_locked(
        self,
        module: str,
        poi_tag: str | dict[str, Any] = "",
        *,
        poi_key: str | None = None,
        kind: str = "",
        x: float | None = None,
        y: float | None = None,
        poi: dict[str, Any] | None = None,
    ) -> bool:
        """Retire une porte/coffre de la liste des verrous apres deverrouillage confirme."""
        mk, rk = _resolve_module_and_key(
            module,
            poi_tag,
            poi_key=poi_key,
            kind=kind,
            x=x,
            y=y,
            poi=poi,
            default_kind="",
        )
        if not mk or not rk:
            return False
        bucket = self._locked_pois.get(mk)
        if not bucket:
            return False
        to_remove = [existing for existing in bucket if _keys_match(existing, rk)]
        if not to_remove:
            return False
        for existing in to_remove:
            bucket.discard(existing)
        self._save()
        return True

    # --- Contenants fouilles / etablis utilises ---

    def mark_looted(
        self,
        module: str,
        poi_tag: str | dict[str, Any] = "",
        *,
        poi_key: str | None = None,
        kind: str = "",
        x: float | None = None,
        y: float | None = None,
        poi: dict[str, Any] | None = None,
    ) -> str:
        mk, rk = _resolve_module_and_key(
            module,
            poi_tag,
            poi_key=poi_key,
            kind=kind,
            x=x,
            y=y,
            poi=poi,
            default_kind="container",
        )
        if not mk or not rk:
            return ""
        bucket = self._looted_pois.setdefault(mk, set())
        if self._add_key_to_bucket(bucket, rk):
            self._save()
        return rk

    def is_looted(
        self,
        module: str,
        poi_tag: str | dict[str, Any] = "",
        *,
        poi_key: str | None = None,
        kind: str = "",
        x: float | None = None,
        y: float | None = None,
        poi: dict[str, Any] | None = None,
    ) -> bool:
        mk, rk = _resolve_module_and_key(
            module,
            poi_tag,
            poi_key=poi_key,
            kind=kind,
            x=x,
            y=y,
            poi=poi,
            default_kind="",
        )
        if not mk or not rk:
            return False
        return self._bucket_matches(self._looted_pois.get(mk, set()), rk)

    # --- PNJ effectivement abordes (apres confirmation dlg_active=True) ---

    def mark_spoken(
        self,
        module: str,
        poi_tag: str | dict[str, Any] = "",
        *,
        poi_key: str | None = None,
        kind: str = "npc",
        x: float | None = None,
        y: float | None = None,
        poi: dict[str, Any] | None = None,
    ) -> str:
        mk, rk = _resolve_module_and_key(
            module,
            poi_tag,
            poi_key=poi_key,
            kind=kind,
            x=x,
            y=y,
            poi=poi,
            default_kind="npc",
        )
        if not mk or not rk:
            return ""
        bucket = self._spoken_pois.setdefault(mk, set())
        if self._add_key_to_bucket(bucket, rk):
            self._save()
        return rk

    def is_spoken(
        self,
        module: str,
        poi_tag: str | dict[str, Any] = "",
        *,
        poi_key: str | None = None,
        kind: str = "npc",
        x: float | None = None,
        y: float | None = None,
        poi: dict[str, Any] | None = None,
    ) -> bool:
        mk, rk = _resolve_module_and_key(
            module,
            poi_tag,
            poi_key=poi_key,
            kind=kind,
            x=x,
            y=y,
            poi=poi,
            default_kind="npc",
        )
        if not mk or not rk:
            return False
        return self._bucket_matches(self._spoken_pois.get(mk, set()), rk)

    has_spoken = is_spoken

    # --- Accesseurs de cles pour le prompt et l'exclusion dans sector_map / navigate_to ---

    def get_locked_keys(self, module: str) -> list[str]:
        return sorted(self._locked_pois.get(_norm(module), set()))

    def get_looted_keys(self, module: str) -> list[str]:
        return sorted(self._looted_pois.get(_norm(module), set()))

    def get_spoken_keys(self, module: str) -> list[str]:
        return sorted(self._spoken_pois.get(_norm(module), set()))

    def get_excluded_poi_keys(
        self,
        module: str,
        *,
        include_locked: bool = True,
        include_looted: bool = True,
        include_spoken: bool = False,
    ) -> set[str]:
        """Retourne les `poi_key` a exclure (en variantes .2f et .1f pour compatibilite pilote/carte)."""
        mk = _norm(module)
        raw_keys: set[str] = set()
        if include_locked:
            raw_keys.update(self._locked_pois.get(mk, set()))
        if include_looted:
            raw_keys.update(self._looted_pois.get(mk, set()))
        if include_spoken:
            raw_keys.update(self._spoken_pois.get(mk, set()))

        expanded: set[str] = set()
        for k in raw_keys:
            expanded.add(k)
            parsed = _parse_poi_key(k)
            if parsed["coords"] is not None and parsed["tag"]:
                eff_mod = parsed["module"] or mk
                eff_kind = parsed["kind"] or "poi"
                cx, cy = parsed["coords"]
                expanded.add(f"{eff_mod}:{eff_kind}:{parsed['tag']}@{round(cx, 2):.2f},{round(cy, 2):.2f}")
                expanded.add(f"{eff_mod}:{eff_kind}:{parsed['tag']}@{cx:.1f},{cy:.1f}")
        return expanded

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
        best: dict[str, Any] | None = None
        best_dist = float("inf")
        for p in pois:
            if not isinstance(p, dict):
                continue
            kind = _norm(p.get("kind"))
            if kind not in kinds:
                continue
            tag = _norm(p.get("tag") or p.get("name"))
            if not tag:
                continue
            if self.is_looted(mk, poi=p) or self.is_locked(mk, poi=p):
                continue
            if kind == "npc" and self.is_spoken(mk, poi=p):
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
        looted = self.get_looted_keys(mk)
        locked = self.get_locked_keys(mk)
        spoken = self.get_spoken_keys(mk)
        if not secs and not looted and not locked and not spoken:
            return ""
        parts = [f"secteurs visités ({len(secs)}): {', '.join(secs[-10:]) or '-'}"]
        if looted:
            parts.append(f"déjà fouillés/utilisés: {', '.join(looted[-6:])}")
        if locked:
            parts.append(f"verrouillés connus (instances): {', '.join(locked[-6:])}")
        if spoken:
            parts.append(f"PNJ déjà abordés: {', '.join(spoken[-5:])}")
        if pois and px is not None and py is not None:
            nxt = self.find_nearest_unexplored_poi(pois, mk, px, py)
            if nxt:
                pkey_hint = f" ({nxt['poi_key']})" if nxt.get("poi_key") else ""
                parts.append(
                    f"suggéré non exploré: {nxt.get('kind')}:{nxt.get('tag')}{pkey_hint} [{nxt.get('sector')}] ({nxt['distance']:.1f}m)"
                )
        return "MÉMOIRE EXPLORATION : " + " | ".join(parts)
