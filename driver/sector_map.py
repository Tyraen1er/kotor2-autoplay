"""Sectorisation de carte & planificateur de déplacements Odyssey pour KotOR 2 autoplay.

Double usage sans duplication :
  1. Extraction hors-jeu (avec `pykotor`) :
     - Depuis une sauvegarde (`extract_area_map_from_save`)
     - Directement depuis l'installation KotOR 2 (`extract_from_installation`), sans
       sauvegarde pré-préparée (supporte `005EBO`, `103per`, etc., insensible à la casse).
     Sauvegarde le JSON dans `%TEMP%\\kotor2_area_map.json`.

  2. Exploitation temps réel :
     A* sur les surfaces WOK (PyKotor et Shapely 2), grille de carte ou
     graphe de repères en l’absence de géométrie.
"""

from __future__ import annotations

import argparse
from functools import cached_property
import heapq
import json
import math
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from core.paths import (
        CLOUDSAVES_DIR as _CORE_CLOUDSAVES_DIR,
        KOTOR2_DIR as _CORE_KOTOR2_DIR,
        ensure_pykotor_path,
        resolve_save_dir,
    )
except ImportError:
    _CORE_KOTOR2_DIR = Path(r"D:\SteamLibrary\steamapps\common\Knights of the Old Republic II")
    _CORE_CLOUDSAVES_DIR = _CORE_KOTOR2_DIR / "cloudsaves" / "50430446"

    def ensure_pykotor_path() -> None:
        return None

    def resolve_save_dir(name: str) -> Path:
        cand = Path(name)
        return cand if cand.is_dir() else _CORE_CLOUDSAVES_DIR / name


_DEFAULT_MAP_SENTINEL: Any = object()


def get_default_map_json() -> Path:
    """Resout dynamiquement le chemin du cache carte via KOTOR2_AREA_MAP_PATH ou %TEMP%."""
    env_path = os.environ.get("KOTOR2_AREA_MAP_PATH", "").strip()
    if env_path:
        return Path(env_path)
    return Path(tempfile.gettempdir()) / "kotor2_area_map.json"


DEFAULT_MAP_JSON = get_default_map_json()


def make_poi_key(
    module: str,
    kind: str,
    tag: str,
    x: float,
    y: float,
    instance_id: str | int | None = None,
) -> str:
    """Construit une cle d'instance stable pour distinguer les objets homonymes."""
    mod = (module or "area").strip().lower()
    k = (kind or "poi").strip().lower()
    t = (tag or "unnamed").strip().lower()
    if instance_id is not None and str(instance_id).strip():
        return f"{mod}:{k}:{t}#{str(instance_id).strip()}"
    return f"{mod}:{k}:{t}@{float(x):.1f},{float(y):.1f}"


def _poi_keys_equivalent(k1: str, k2: str) -> bool:
    """Compare deux poi_key en tolerant la precision de coordonnees (.1f vs .2f, <= 0.15 m)."""
    a = str(k1 or "").strip().lower()
    b = str(k2 or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    if "@" not in a or "@" not in b:
        return False
    pa, ca = a.rsplit("@", 1)
    pb, cb = b.rsplit("@", 1)
    if pa != pb or "," not in ca or "," not in cb:
        return False
    try:
        ax, ay = (float(v) for v in ca.split(",", 1))
        bx, by = (float(v) for v in cb.split(",", 1))
        return math.hypot(ax - bx, ay - by) <= 0.15
    except ValueError:
        return False


def _ensure_poi_keys(module: str, entries: list[dict[str, Any]]) -> None:
    for entry in entries:
        if not entry.get("poi_key"):
            entry["poi_key"] = make_poi_key(
                module,
                str(entry.get("kind", "poi")),
                str(entry.get("tag") or entry.get("name") or "poi"),
                float(entry.get("x", 0.0)),
                float(entry.get("y", 0.0)),
                instance_id=entry.get("instance_id"),
            )
KOTOR2_DIR = Path(_CORE_KOTOR2_DIR)
CLOUDSAVES_DIR = Path(_CORE_CLOUDSAVES_DIR)
PRESETS: dict[str, str] = {
    "avant-combat": "000007 - Game6",
    "etabli": "000008 - Game7",
    "test_auto": "000099 - TEST_AUTO",
}

# Factions standards Odyssey / KotOR 2 : 1 = Hostile1, 3 = Hostile2
HOSTILE_FACTIONS = {1, 3}

WORKBENCH_KEYWORDS = ("workbench", "etabli", "upg", "medben", "lab")
TERMINAL_KEYWORDS = ("sec", "term", "comp", "console", "panel", "droid")


def col_to_letters(col: int) -> str:
    """Convertit un index de colonne 0-based en lettres A..Z, AA..AZ."""
    c = max(0, int(col))
    out = ""
    while True:
        out = chr(ord("A") + (c % 26)) + out
        c = c // 26 - 1
        if c < 0:
            break
    return out


def letters_to_col(letters: str) -> int:
    val = 0
    for ch in letters.strip().upper():
        if not ("A" <= ch <= "Z"):
            raise ValueError(f"Lettre de secteur invalide: {letters!r}")
        val = val * 26 + (ord(ch) - ord("A") + 1)
    return val - 1


def parse_sector_code(code: str) -> tuple[int, int]:
    s = code.strip().upper()
    i = 0
    while i < len(s) and "A" <= s[i] <= "Z":
        i += 1
    if i == 0 or i == len(s) or not s[i:].isdigit():
        raise ValueError(f"Code secteur invalide (attendu ex. 'G5') : {code!r}")
    return letters_to_col(s[:i]), int(s[i:]) - 1


def format_sector_code(col: int, row: int) -> str:
    return f"{col_to_letters(col)}{int(row) + 1}"


def _safe_div(num: float, den: float, fallback: float = 1.0) -> float:
    return num / den if abs(den) > 1e-7 else fallback


class AreaSectorMap:
    """Modèle géométrique et topologique d'une zone KotOR 2 sectorisée."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.margin = 0.
        self.planner = "unknown"
        self.installation = KOTOR2_DIR
        self.module: str = str(data.get("module", ""))
        self.area_name: str = str(data.get("area_name", ""))
        self.grid_cols: int = max(4, int(data.get("grid_cols", 18)))
        self.grid_rows: int = max(4, int(data.get("grid_rows", 9)))
        self.map_calib: dict[str, float] = dict(data.get("map_calib", {}))
        self.pois: list[dict[str, Any]] = list(data.get("pois", []))
        self.waypoints: list[dict[str, Any]] = list(data.get("waypoints", []))
        _ensure_poi_keys(self.module, self.pois)
        _ensure_poi_keys(self.module, self.waypoints)
        self.pc_initial: dict[str, Any] = dict(data.get("pc", {}))
        self.fine_grid: dict[str, Any] | None = data.get("fine_grid")

    @classmethod
    def load(cls, path: Path | None = None) -> "AreaSectorMap":
        target_path = Path(path) if path is not None else get_default_map_json()
        return cls(json.loads(target_path.read_text(encoding="utf-8")))

    def save(self, path: Path | None = None) -> Path:
        target_path = Path(path) if path is not None else get_default_map_json()
        self.data["fine_grid"] = self.fine_grid
        target_path.parent.mkdir(parents=True, exist_ok=True)
        scratch = target_path.with_suffix(f".{os.getpid()}.tmp")
        try:
            scratch.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            scratch.replace(target_path)
        finally:
            scratch.unlink(missing_ok=True)
        return target_path

    # --- Projections Monde (X, Y) <-> Carte UV [0..1] <-> Secteurs ---

    def world_to_uv(self, wx: float, wy: float) -> tuple[float, float]:
        mc = self.map_calib
        na = int(mc.get("north_axis", 0))
        w1x, w1y = float(mc["world_pt1_x"]), float(mc["world_pt1_y"])
        w2x, w2y = float(mc["world_pt2_x"]), float(mc["world_pt2_y"])
        m1x, m1y = float(mc["map_pt1_x"]), float(mc["map_pt1_y"])
        m2x, m2y = float(mc["map_pt2_x"]), float(mc["map_pt2_y"])

        if na in (0, 1):
            u = m1x + (wx - w1x) * _safe_div(m2x - m1x, w2x - w1x)
            v = m1y + (wy - w1y) * _safe_div(m2y - m1y, w2y - w1y)
        else:
            u = m1x + (wy - w1y) * _safe_div(m2x - m1x, w2y - w1y)
            v = m1y + (wx - w1x) * _safe_div(m2y - m1y, w2x - w1x)
        return u, v

    def uv_to_world(self, u: float, v: float) -> tuple[float, float]:
        mc = self.map_calib
        na = int(mc.get("north_axis", 0))
        w1x, w1y = float(mc["world_pt1_x"]), float(mc["world_pt1_y"])
        w2x, w2y = float(mc["world_pt2_x"]), float(mc["world_pt2_y"])
        m1x, m1y = float(mc["map_pt1_x"]), float(mc["map_pt1_y"])
        m2x, m2y = float(mc["map_pt2_x"]), float(mc["map_pt2_y"])

        if na in (0, 1):
            wx = w1x + (u - m1x) * _safe_div(w2x - w1x, m2x - m1x)
            wy = w1y + (v - m1y) * _safe_div(w2y - w1y, m2y - m1y)
        else:
            wy = w1y + (u - m1x) * _safe_div(w2y - w1y, m2x - m1x)
            wx = w1x + (v - m1y) * _safe_div(w2x - w1x, m2y - m1y)
        return wx, wy

    def world_to_sector_rc(self, wx: float, wy: float) -> tuple[int, int]:
        u, v = self.world_to_uv(wx, wy)
        col = min(self.grid_cols - 1, max(0, int(u * self.grid_cols)))
        row = min(self.grid_rows - 1, max(0, int(v * self.grid_rows)))
        return col, row

    def world_to_sector(self, wx: float, wy: float) -> str:
        c, r = self.world_to_sector_rc(wx, wy)
        return format_sector_code(c, r)

    def sector_center_world(self, sector_code: str) -> tuple[float, float]:
        col, row = parse_sector_code(sector_code)
        col = min(self.grid_cols - 1, max(0, col))
        row = min(self.grid_rows - 1, max(0, row))
        u = (col + 0.5) / float(self.grid_cols)
        v = (row + 0.5) / float(self.grid_rows)
        return self.uv_to_world(u, v)

    # --- Résolution d'une cible (secteur, tag, mot-clé ou coordonnées) ---

    def resolve_target(
        self,
        target: str | None = None,
        *,
        x: float | None = None,
        y: float | None = None,
        from_xy: tuple[float, float] | None = None,
        exclude_keys: set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        if x is not None and y is not None:
            wx, wy = float(x), float(y)
            return {
                "label": f"({wx:.1f}, {wy:.1f})",
                "kind": "coords",
                "x": wx,
                "y": wy,
                "sector": self.world_to_sector(wx, wy),
                "substituted": False,
                "ambiguous_candidates": [],
            }

        if not target:
            raise ValueError("Cible de navigation manquante (fournir target ou x/y).")

        q = target.strip()
        ql = q.lower()
        excluded = {str(k).strip().lower() for k in (exclude_keys or ()) if str(k).strip()}
        all_entries = [
            p for p in (self.pois + self.waypoints)
            if not any(_poi_keys_equivalent(key, ek) for ek in excluded
                       for key in [p.get("poi_key", ""), *p.get("alias_keys", [])])
        ]

        # 0. Correspondance directe par cle d'instance stable `poi_key` (tolere .1f et .2f)
        for p in all_entries:
            pkey = str(p.get("poi_key", ""))
            if pkey and any(_poi_keys_equivalent(k, ql) for k in (pkey, *p.get("alias_keys", []))):
                return {
                    "label": f"{p.get('tag') or p.get('name')} [{p.get('sector')}]",
                    "kind": str(p.get("kind", "poi")),
                    "tag": str(p.get("tag", "")),
                    "poi_key": pkey,
                    "x": float(p["x"]),
                    "y": float(p["y"]),
                    "sector": str(p.get("sector", "")),
                    "substituted": False,
                    "ambiguous_candidates": [],
                }

        def _try_sector(code: str, preferred_kinds: tuple[str, ...] | None = None) -> dict[str, Any] | None:
            try:
                col, row = parse_sector_code(code)
            except ValueError:
                return None
            if not (0 <= col < self.grid_cols and 0 <= row < self.grid_rows):
                return None
            sec_code = format_sector_code(col, row)
            in_sec = [p for p in all_entries if p.get("sector") == sec_code]
            if preferred_kinds:
                typed_in_sec = [p for p in in_sec if str(p.get("kind", "")).lower() in preferred_kinds]
                if typed_in_sec:
                    in_sec = typed_in_sec
            else:
                safe_in_sec = [
                    p for p in in_sec
                    if str(p.get("kind", "")).lower() != "enemy"
                    and not (str(p.get("kind", "")).lower() == "door" and p.get("locked"))
                ]
                in_sec = safe_in_sec
            if in_sec:
                cx, cy = self.sector_center_world(sec_code)
                best = min(in_sec, key=lambda p: math.hypot(p["x"] - cx, p["y"] - cy))
                return {
                    "label": f"Secteur {sec_code} ({best.get('tag') or 'wp'})",
                    "kind": "sector",
                    "poi_key": str(best.get("poi_key", "")),
                    "x": float(best["x"]),
                    "y": float(best["y"]),
                    "sector": sec_code,
                    "substituted": False,
                    "ambiguous_candidates": [],
                }
            wx, wy = self.sector_center_world(sec_code)
            return {
                "label": f"Secteur {sec_code}",
                "kind": "sector",
                "x": wx,
                "y": wy,
                "sector": sec_code,
                "substituted": False,
                "ambiguous_candidates": [],
            }

        if ql.count(":") >= 2 and ("@" in ql or "#" in ql):
            raise ValueError(f"Instance absente ou exclue : {q}")
        matching_aliases = [p for p in all_entries if ql in p.get("aliases", [])]
        if len(matching_aliases) == 1 and not any(
                ql == f"{p.get('kind')}:{p.get('tag')}".lower() for p in all_entries):
            return self.resolve_target(matching_aliases[0]["poi_key"], from_xy=from_xy,
                                       exclude_keys=exclude_keys)
        sec_direct = _try_sector(q)
        if sec_direct is not None:
            return sec_direct

        aliases: dict[str, tuple[str, ...]] = {
            "etabli": ("workbench",),
            "workbench": ("workbench",),
            "ennemi": ("enemy",),
            "enemy": ("enemy",),
            "hostile": ("enemy",),
            "pnj": ("npc",),
            "npc": ("npc",),
            "porte": ("door",),
            "door": ("door",),
            "terminal": ("terminal",),
            "console": ("terminal",),
            "container": ("container",),
            "coffre": ("container",),
            "loot": ("container",),
            "waypoint": ("waypoint", "map_note"),
            "transition": ("transition",),
            "sortie": ("transition", "door"),
            "exit": ("transition", "door"),
        }

        candidates: list[dict[str, Any]] = []
        substituted = False
        if ":" in q:
            raw_prefix, raw_sub = q.split(":", 1)
            prefix = raw_prefix.strip().lower()
            sub = raw_sub.strip()
            sub_low = sub.lower()
            prefix_kinds = aliases.get(prefix)

            if sub:
                sec_sub = _try_sector(sub, preferred_kinds=prefix_kinds)
                if sec_sub is not None:
                    return sec_sub

                exact_typed: list[dict[str, Any]] = []
                partial_typed: list[dict[str, Any]] = []
                exact_any: list[dict[str, Any]] = []
                partial_any: list[dict[str, Any]] = []
                for p in all_entries:
                    tag = str(p.get("tag", "")).lower()
                    name = str(p.get("name", "")).lower()
                    kind = str(p.get("kind", "")).lower()
                    is_exact = sub_low == tag or (bool(name) and sub_low == name) or sub_low == p.get("template")
                    is_partial = (not is_exact) and (sub_low in tag or (bool(name) and sub_low in name))
                    if not (is_exact or is_partial):
                        continue
                    if prefix_kinds:
                        if kind in prefix_kinds:
                            if is_exact:
                                exact_typed.append(p)
                            else:
                                partial_typed.append(p)
                    else:
                        if is_exact:
                            exact_any.append(p)
                        else:
                            partial_any.append(p)

                if prefix_kinds:
                    if exact_typed:
                        candidates = exact_typed
                    elif partial_typed:
                        candidates = partial_typed
                        substituted = True
                else:
                    if exact_any:
                        candidates = exact_any
                    elif partial_any:
                        candidates = partial_any
                        substituted = True

            if not candidates and prefix_kinds:
                # Repli strict sur le type demande si sub_tag est hallucine (jamais un autre type)
                candidates = [p for p in all_entries if str(p.get("kind", "")).lower() in prefix_kinds]
                if candidates and sub:
                    substituted = True
        else:
            wanted_kinds = aliases.get(ql)
            if wanted_kinds:
                candidates = [p for p in all_entries if str(p.get("kind", "")).lower() in wanted_kinds]
            else:
                exact_any = []
                partial_any = []
                for p in all_entries:
                    tag = str(p.get("tag", "")).lower()
                    name = str(p.get("name", "")).lower()
                    if ql == tag or (bool(name) and ql == name) or ql == p.get("template"):
                        exact_any.append(p)
                    elif ql in tag or (bool(name) and ql in name):
                        partial_any.append(p)
                if exact_any:
                    candidates = exact_any
                elif partial_any:
                    candidates = partial_any
                    substituted = True

        if not candidates:
            raise ValueError(
                f"Cible {target!r} introuvable dans la carte {self.module}. "
                f"Exemples disponibles : {[p.get('tag') for p in self.pois[:10]]}"
            )

        if from_xy is not None:
            fx, fy = from_xy
            far = [c for c in candidates if math.hypot(c["x"] - fx, c["y"] - fy) > 0.4]
            pool = far if far else candidates
            chosen = min(pool, key=lambda c: math.hypot(c["x"] - fx, c["y"] - fy))
        else:
            chosen = candidates[0]

        ambiguous_candidates = [
            str(c.get("poi_key", ""))
            for c in candidates
            if c is not chosen and c.get("poi_key")
        ]

        return {
            "label": f"{chosen.get('tag') or chosen.get('name')} [{chosen.get('sector')}]",
            "kind": str(chosen.get("kind", "poi")),
            "tag": str(chosen.get("tag", "")),
            "poi_key": str(chosen.get("poi_key", "")),
            "x": float(chosen["x"]),
            "y": float(chosen["y"]),
            "sector": str(chosen.get("sector", "")),
            "substituted": substituted,
            "ambiguous_candidates": ambiguous_candidates,
        }

    # --- Calibration visuelle optionnelle depuis une capture 1024x768 de l'écran Carte (M) ---

    def calibrate_from_map_image(
        self,
        image_path: Path,
        *,
        fine_cols: int = 96,
        fine_rows: int = 48,
        viewport_box_1024: tuple[int, int, int, int] = (136, 213, 888, 589),
    ) -> dict[str, Any]:
        """Extrait une grille d'occupation praticable depuis une capture de l'écran Carte (`M`)."""
        from PIL import Image

        img = Image.open(image_path).convert("RGB")
        sx = img.width / 1024.0
        sy = img.height / 768.0
        left, top, right, bottom = (
            int(round(viewport_box_1024[0] * sx)),
            int(round(viewport_box_1024[1] * sy)),
            int(round(viewport_box_1024[2] * sx)),
            int(round(viewport_box_1024[3] * sy)),
        )
        crop = img.crop((left, top, right, bottom)).resize((fine_cols, fine_rows))
        px = crop.load()

        raw_grid: list[list[int]] = [[0] * fine_cols for _ in range(fine_rows)]
        walkable_count = 0
        for r in range(fine_rows):
            for c in range(fine_cols):
                red, green, blue = px[c, r]
                is_floor = (blue >= 24 and (green + blue) >= 38) or (red + green + blue >= 55)
                if is_floor:
                    raw_grid[r][c] = 1
                    walkable_count += 1

        center_cost: list[list[float]] = [[1.0] * fine_cols for _ in range(fine_rows)]
        for r in range(fine_rows):
            for c in range(fine_cols):
                if raw_grid[r][c] == 0:
                    continue
                near_wall = False
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        nr, nc = r + dr, c + dc
                        if not (0 <= nr < fine_rows and 0 <= nc < fine_cols) or raw_grid[nr][nc] == 0:
                            near_wall = True
                            break
                if near_wall:
                    center_cost[r][c] = 2.4

        self.fine_grid = {
            "cols": fine_cols,
            "rows": fine_rows,
            "cells": raw_grid,
            "weights": center_cost,
            "walkable_ratio": round(walkable_count / float(max(1, fine_cols * fine_rows)), 3),
        }
        return self.fine_grid

    # --- Planification d'itinéraire multi-waypoints (A* grille + graphe `.git`) ---

    def _plan_on_fine_grid(
        self, start_xy: tuple[float, float], goal_xy: tuple[float, float]
    ) -> list[tuple[float, float]] | None:
        if not self.fine_grid:
            return None
        cols = int(self.fine_grid["cols"])
        rows = int(self.fine_grid["rows"])
        cells = self.fine_grid["cells"]
        weights = self.fine_grid.get("weights") or [[1.0] * cols for _ in range(rows)]

        su, sv = self.world_to_uv(*start_xy)
        gu, gv = self.world_to_uv(*goal_xy)
        sc, sr = min(cols - 1, max(0, int(su * cols))), min(rows - 1, max(0, int(sv * rows)))
        gc, gr = min(cols - 1, max(0, int(gu * cols))), min(rows - 1, max(0, int(gv * rows)))

        def _nearest_open(c0: int, r0: int) -> tuple[int, int] | None:
            if cells[r0][c0] == 1:
                return (c0, r0)
            for rad in range(1, 8):
                for dr in range(-rad, rad + 1):
                    for dc in range(-rad, rad + 1):
                        nc, nr = c0 + dc, r0 + dr
                        if 0 <= nc < cols and 0 <= nr < rows and cells[nr][nc] == 1:
                            return (nc, nr)
            return None

        s_node = _nearest_open(sc, sr)
        g_node = _nearest_open(gc, gr)
        if s_node is None or g_node is None:
            return None

        pq: list[tuple[float, float, tuple[int, int]]] = [(0.0, 0.0, s_node)]
        came_from: dict[tuple[int, int], tuple[int, int]] = {}
        g_score: dict[tuple[int, int], float] = {s_node: 0.0}

        neighbors = [
            (-1, 0, 1.0),
            (1, 0, 1.0),
            (0, -1, 1.0),
            (0, 1, 1.0),
            (-1, -1, 1.414),
            (1, -1, 1.414),
            (-1, 1, 1.414),
            (1, 1, 1.414),
        ]

        while pq:
            _, cost_so_far, cur = heapq.heappop(pq)
            if cur == g_node:
                break
            if cost_so_far > g_score.get(cur, 1e18):
                continue
            cc, cr = cur
            for dc, dr, step_len in neighbors:
                nc, nr = cc + dc, cr + dr
                if not (0 <= nc < cols and 0 <= nr < rows) or cells[nr][nc] == 0:
                    continue
                new_g = cost_so_far + step_len * float(weights[nr][nc])
                nxt = (nc, nr)
                if new_g < g_score.get(nxt, 1e18):
                    g_score[nxt] = new_g
                    came_from[nxt] = cur
                    h = math.hypot(nc - g_node[0], nr - g_node[1])
                    heapq.heappush(pq, (new_g + h, new_g, nxt))

        if g_node != s_node and g_node not in came_from:
            return None

        chain: list[tuple[int, int]] = [g_node]
        cur = g_node
        while cur in came_from:
            cur = came_from[cur]
            chain.append(cur)
        chain.reverse()

        pts_world: list[tuple[float, float]] = []
        for idx, (cc, cr) in enumerate(chain):
            if idx == 0:
                continue
            if idx == len(chain) - 1 or idx % 3 == 0:
                wx, wy = self.uv_to_world((cc + 0.5) / cols, (cr + 0.5) / rows)
                pts_world.append((round(wx, 2), round(wy, 2)))
        if not pts_world or math.hypot(pts_world[-1][0] - goal_xy[0], pts_world[-1][1] - goal_xy[1]) > 1.2:
            pts_world.append((round(goal_xy[0], 2), round(goal_xy[1], 2)))
        return pts_world

    def _plan_on_waypoint_graph(
        self, start_xy: tuple[float, float], goal_xy: tuple[float, float]
    ) -> list[tuple[float, float]]:
        direct_dist = math.hypot(goal_xy[0] - start_xy[0], goal_xy[1] - start_xy[1])
        if direct_dist <= 3.5:
            return [(round(goal_xy[0], 2), round(goal_xy[1], 2))]

        nodes: list[tuple[float, float]] = [start_xy]
        for p in self.waypoints + self.pois:
            kind = p.get("kind")
            if kind == "door" and p.get("locked"):
                continue
            # Uniquement les vrais noeuds de transit (couloirs, portes ouvertes, transitions — pas les objets contre les murs)
            if kind in ("waypoint", "map_note", "door", "transition"):
                nodes.append((float(p["x"]), float(p["y"])))
        nodes.append(goal_xy)

        n = len(nodes)
        start_idx, goal_idx = 0, n - 1
        max_edge_m = 18.0

        pq: list[tuple[float, int]] = [(0.0, start_idx)]
        dist_cost: dict[int, float] = {start_idx: 0.0}
        parent: dict[int, int] = {}

        while pq:
            cost_u, u = heapq.heappop(pq)
            if u == goal_idx:
                break
            if cost_u > dist_cost.get(u, 1e18):
                continue
            ux, uy = nodes[u]
            for v in range(n):
                if v == u:
                    continue
                d = math.hypot(nodes[v][0] - ux, nodes[v][1] - uy)
                if d > max_edge_m:
                    continue
                edge_cost = d * (1.0 + 0.03 * d)
                nc = cost_u + edge_cost
                if nc < dist_cost.get(v, 1e18):
                    dist_cost[v] = nc
                    parent[v] = u
                    heapq.heappush(pq, (nc, v))

        if goal_idx not in parent:
            return [(round(goal_xy[0], 2), round(goal_xy[1], 2))]

        idx_chain: list[int] = [goal_idx]
        cur = goal_idx
        while cur in parent:
            cur = parent[cur]
            idx_chain.append(cur)
        idx_chain.reverse()

        waypoints_out: list[tuple[float, float]] = []
        for idx in idx_chain[1:]:
            wx, wy = nodes[idx]
            if not waypoints_out or math.hypot(wx - waypoints_out[-1][0], wy - waypoints_out[-1][1]) >= 2.0:
                waypoints_out.append((round(wx, 2), round(wy, 2)))
        return waypoints_out or [(round(goal_xy[0], 2), round(goal_xy[1], 2))]

    @cached_property
    def surface(self):
        if self.data.get("map_schema") != 2:
            return None
        from driver import walkmesh
        return walkmesh.load(self.installation, self.module.lower(), tuple(self.data.get("rooms") or ()))

    def plan_path(
        self, start_xy: tuple[float, float], goal_xy: tuple[float, float], stop_dist: float = 2.2,
    ) -> list[tuple[float, float]]:
        self.margin = 0.
        if self.surface is not None:
            self.planner = "wok"
            path, self.margin = self.surface.plan(start_xy, goal_xy, stop_dist)
            return path
        self.planner = "map_grid" if self.fine_grid else "waypoints"
        fine = self._plan_on_fine_grid(start_xy, goal_xy)
        if fine:
            return fine
        return self._plan_on_waypoint_graph(start_xy, goal_xy)

    # --- Briefing tactique ultra-compact pour Mistral 5 Nano ---

    def format_llm_briefing(
        self,
        *,
        px: float | None = None,
        py: float | None = None,
        ox: float | None = None,
        oy: float | None = None,
        max_pois: int = 8,
    ) -> str:
        if px is None or py is None:
            px = float(self.pc_initial.get("x", 0.0))
            py = float(self.pc_initial.get("y", 0.0))
        if ox is None or oy is None:
            ox = float(self.pc_initial.get("ox", 1.0))
            oy = float(self.pc_initial.get("oy", 0.0))

        p_col, p_row = self.world_to_sector_rc(px, py)
        p_sec = format_sector_code(p_col, p_row)
        yaw_rad = math.atan2(oy, ox)

        lines: list[str] = [
            f"CARTE SECTORISÉE ({self.module} — {self.area_name or 'Zone'}, grille {self.grid_cols}x{self.grid_rows}) :",
            f"  PJ : secteur {p_sec} (x={px:.1f}, y={py:.1f}, cap={math.degrees(yaw_rad):+.0f}°)",
        ]

        grouped: list[dict[str, Any]] = []
        enemy_by_sec: dict[str, dict[str, Any]] = {}
        for p in self.pois:
            if p.get("kind") == "enemy":
                sec = str(p.get("sector", ""))
                if sec not in enemy_by_sec:
                    enemy_by_sec[sec] = {**p, "count": 1}
                else:
                    enemy_by_sec[sec]["count"] += 1
            else:
                grouped.append(p)
        grouped.extend(enemy_by_sec.values())

        # Compter les homonymes (kind, tag) pour afficher la cle d'instance si ambiguite
        tag_counts: dict[tuple[str, str], int] = {}
        for p in grouped:
            tk = (str(p.get("kind", "")).lower(), str(p.get("tag") or p.get("name") or "poi").lower())
            tag_counts[tk] = tag_counts.get(tk, 0) + 1

        enriched: list[tuple[float, str]] = []
        for p in grouped:
            dx = float(p["x"]) - px
            dy = float(p["y"]) - py
            dist = math.hypot(dx, dy)
            target_ang = math.atan2(dy, dx)
            rel_deg = math.degrees((target_ang - yaw_rad + math.pi) % (2 * math.pi) - math.pi)
            if abs(rel_deg) <= 25:
                rel_dir = "DEVANT"
            elif 25 < rel_deg <= 115:
                rel_dir = f"GAUCHE (+{rel_deg:.0f}°)"
            elif -115 <= rel_deg < -25:
                rel_dir = f"DROITE ({rel_deg:.0f}°)"
            else:
                rel_dir = f"DERRIÈRE ({rel_deg:+.0f}°)"

            tag = str(p.get("tag") or p.get("name") or "poi")
            tk = (str(p.get("kind", "")).lower(), tag.lower())
            key_hint = f" (key={p['poi_key']})" if tag_counts.get(tk, 0) > 1 and p.get("poi_key") else ""
            cnt = int(p.get("count", 1))
            cnt_s = f" x{cnt}" if cnt > 1 else ""
            extra = ""
            if p.get("kind") == "door" and p.get("locked"):
                extra = " [verrouillée]"
            elif p.get("kind") == "transition" and p.get("linked_to_module"):
                extra = f" [->{p['linked_to_module']}]"
            enriched.append(
                (
                    dist,
                    f"  • [{p.get('sector')}] {p.get('kind')}:{tag}{cnt_s}{key_hint}{extra} — {dist:.1f}m ({rel_dir})",
                )
            )

        enriched.sort(key=lambda pair: pair[0])
        if enriched:
            lines.append("  POI PROCHES (utilisables via action 'navigate' avec target='<tag>' ou '<secteur>') :")
            for _, desc in enriched[:max_pois]:
                lines.append(desc)

        half_c, half_r = 5, 3
        c0 = max(0, min(self.grid_cols - 11, p_col - half_c))
        c1 = min(self.grid_cols, c0 + 11)
        r0 = max(0, min(self.grid_rows - 7, p_row - half_r))
        r1 = min(self.grid_rows, r0 + 7)

        symbols: dict[tuple[int, int], str] = {}
        priority = {"waypoint": 1, "map_note": 2, "container": 2, "transition": 3, "door": 4, "terminal": 5, "workbench": 6, "enemy": 7}
        glyph = {"waypoint": "·", "map_note": "*", "container": "c", "transition": ">", "door": "D", "terminal": "T", "workbench": "W", "enemy": "E"}

        for w in self.waypoints:
            wc, wr = self.world_to_sector_rc(float(w["x"]), float(w["y"]))
            symbols[(wc, wr)] = "·"
        for p in self.pois:
            pc_, pr_ = self.world_to_sector_rc(float(p["x"]), float(p["y"]))
            k = str(p.get("kind", "waypoint"))
            old = symbols.get((pc_, pr_), ".")
            old_pri = next((priority[kk] for kk, gg in glyph.items() if gg == old), 0)
            if priority.get(k, 1) >= old_pri:
                symbols[(pc_, pr_)] = glyph.get(k, "*")
        symbols[(p_col, p_row)] = "@"

        header_cols = " ".join(f"{col_to_letters(c):>2s}" for c in range(c0, c1))
        lines.append("  GRILLE (@=PJ, E=ennemi, W=établi, T=terminal, D=porte, *=salle, ·=couloir) :")
        lines.append(f"      {header_cols}")
        for r in range(r0, r1):
            row_cells = "  ".join(symbols.get((c, r), " ") for c in range(c0, c1))
            lines.append(f"  {r + 1:>2d}   {row_cells}")

        return "\n".join(lines)


# --- Helpers d'extraction GFF/ERF/RIM ---

def _extract_locstring_simple(struct: Any, field: str) -> str:
    if not struct.exists(field):
        return ""
    loc = struct.get_locstring(field)
    if loc is None:
        return ""
    try:
        from core.kotor_io import resolve_locstring

        txt = resolve_locstring(loc, KOTOR2_DIR)
        if txt:
            return txt
    except Exception:
        pass
    if hasattr(loc, "values"):
        for val in loc.values():
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _build_area_map_from_roots(
    *,
    module_name: str,
    area_name: str,
    are_root: Any,
    git_root: Any,
    pc_info: dict[str, Any] | None = None,
    source: str = "save",
    installation: Path = KOTOR2_DIR,
) -> AreaSectorMap:
    mp = are_root.get_struct("Map") if are_root.exists("Map") else None
    am = git_root.get_struct("AreaMap") if git_root.exists("AreaMap") else None

    if am is not None:
        grid_cols = int(am.acquire("AreaMapResX", mp.acquire("MapResX", 18) if mp else 18))
        grid_rows = int(am.acquire("AreaMapResY", max(6, grid_cols // 2)))
    elif mp is not None:
        grid_cols = int(mp.acquire("MapResX", 18))
        grid_rows = max(6, grid_cols // 2)
    else:
        grid_cols, grid_rows = 18, 9

    map_calib = {
        "north_axis": int(mp.acquire("NorthAxis", 0)) if mp else 0,
        "world_pt1_x": float(mp.acquire("WorldPt1X", 0.0)) if mp else 0.0,
        "world_pt1_y": float(mp.acquire("WorldPt1Y", 0.0)) if mp else 0.0,
        "world_pt2_x": float(mp.acquire("WorldPt2X", 100.0)) if mp else 100.0,
        "world_pt2_y": float(mp.acquire("WorldPt2Y", 100.0)) if mp else 100.0,
        "map_pt1_x": float(mp.acquire("MapPt1X", 0.0)) if mp else 0.0,
        "map_pt1_y": float(mp.acquire("MapPt1Y", 0.0)) if mp else 0.0,
        "map_pt2_x": float(mp.acquire("MapPt2X", 1.0)) if mp else 1.0,
        "map_pt2_y": float(mp.acquire("MapPt2Y", 1.0)) if mp else 1.0,
        "map_zoom": int(mp.acquire("MapZoom", 1)) if mp else 1,
    }

    pc = dict(pc_info) if pc_info else {"x": 0.0, "y": 0.0, "z": 0.0, "ox": 1.0, "oy": 0.0}
    resolved_area_name = area_name or _extract_locstring_simple(are_root, "Name") or module_name.lower()

    temp_map = AreaSectorMap(
        {
            "module": module_name.lower(),
            "area_name": resolved_area_name,
            "source": source,
            "map_schema": 2,
            "rooms": [str(room.acquire("RoomName", "")).strip().lower()
                      for room in are_root.get_list("Rooms")] if are_root.exists("Rooms") else [],
            "grid_cols": grid_cols,
            "grid_rows": grid_rows,
            "map_calib": map_calib,
            "pc": pc,
            "pois": [],
            "waypoints": [],
        }
    )
    temp_map.installation = installation
    pc["sector"] = temp_map.world_to_sector(float(pc.get("x", 0.0)), float(pc.get("y", 0.0)))
    temp_map.pc_initial["sector"] = pc["sector"]

    pois: list[dict[str, Any]] = []
    waypoints: list[dict[str, Any]] = []

    if git_root.exists("WaypointList"):
        for w in git_root.get_list("WaypointList"):
            wx = round(float(w.acquire("XPosition", 0.0)), 2)
            wy = round(float(w.acquire("YPosition", 0.0)), 2)
            tag = str(w.acquire("Tag", "")).strip()
            note_on = bool(w.acquire("MapNoteEnabled", 0)) or tag.lower().startswith("mn_")
            note_txt = _extract_locstring_simple(w, "MapNote")
            sec = temp_map.world_to_sector(wx, wy)
            if note_on:
                pois.append(
                    {
                        "kind": "map_note",
                        "tag": tag,
                        "name": note_txt or tag,
                        "x": wx,
                        "y": wy,
                        "sector": sec,
                    }
                )
            waypoints.append({"kind": "waypoint", "tag": tag, "x": wx, "y": wy, "sector": sec})

    if git_root.exists("Door List"):
        for d in git_root.get_list("Door List"):
            dx = round(float(d.acquire("X", 0.0)), 2)
            dy = round(float(d.acquire("Y", 0.0)), 2)
            tag = str(d.acquire("Tag", "")).strip()
            locked = bool(d.acquire("Locked", 0))
            linked_mod = str(d.acquire("LinkedToModule", "")).strip()
            pois.append(
                {
                    "kind": "door",
                    "tag": tag,
                    "x": dx,
                    "y": dy,
                    "locked": locked,
                    "linked_to_module": linked_mod,
                    "sector": temp_map.world_to_sector(dx, dy),
                }
            )

    if git_root.exists("Placeable List"):
        from driver import placeables
        placed, templates = placeables.index(installation, module_name.lower())
        for p in git_root.get_list("Placeable List"):
            px_ = round(float(p.acquire("X", 0.0)), 2)
            py_ = round(float(p.acquire("Y", 0.0)), 2)
            info = placeables.identify(p, placed, templates)
            tag, ref = info["tag"], info["template"]
            key_str = f"{tag} {ref}".lower()
            if any(k in key_str for k in WORKBENCH_KEYWORDS):
                kind = "workbench"
            elif info["on_used"] == "a_compdlg" or any(k in key_str for k in TERMINAL_KEYWORDS):
                kind = "terminal"
            elif info["useable"] or info["inventory"] or "container" in key_str or "locker" in key_str:
                kind = "container"
            else:
                continue
            aliases = []
            if ref and ref != tag:
                aliases.append(f"{kind}:{ref}")
                if kind == "terminal" and info["useable"] and not any(k in tag for k in TERMINAL_KEYWORDS):
                    aliases.append(f"container:{tag}")  # Old saved maps labelled usable consoles as loot.
            keys = [make_poi_key(module_name, *alias.split(":", 1), px_, py_) for alias in aliases]
            pois.append(dict(info, kind=kind, x=px_, y=py_, aliases=aliases, alias_keys=keys,
                             sector=temp_map.world_to_sector(px_, py_)))

    if git_root.exists("TriggerList"):
        for t in git_root.get_list("TriggerList"):
            linked_mod = str(t.acquire("LinkedToModule", "")).strip()
            if not linked_mod:
                continue
            tx = float(t.acquire("XPosition", 0.0))
            ty = float(t.acquire("YPosition", 0.0))
            if t.exists("Geometry"):
                glist = t.get_list("Geometry")
                if glist and len(glist) > 0:
                    gx = sum(float(v.acquire("PointX", 0.0)) for v in glist) / len(glist)
                    gy = sum(float(v.acquire("PointY", 0.0)) for v in glist) / len(glist)
                    tx += gx
                    ty += gy
            tx, ty = round(tx, 2), round(ty, 2)
            pois.append(
                {
                    "kind": "transition",
                    "tag": str(t.acquire("Tag", "")).strip() or f"to_{linked_mod}",
                    "linked_to_module": linked_mod,
                    "x": tx,
                    "y": ty,
                    "sector": temp_map.world_to_sector(tx, ty),
                }
            )

    if git_root.exists("Creature List"):
        for c in git_root.get_list("Creature List"):
            hp = int(c.acquire("CurrentHitPoints", 1))
            has_hp_field = c.exists("CurrentHitPoints")
            if has_hp_field and hp <= 0 and not bool(c.acquire("Min1HP", 0)):
                continue
            cx = round(float(c.acquire("XPosition", 0.0)), 2)
            cy = round(float(c.acquire("YPosition", 0.0)), 2)
            tag = str(c.acquire("Tag", "")).strip()
            resref = str(c.acquire("TemplateResRef", "")).strip()
            conversation = (
                str(c.acquire("Conversation", "")).strip()
                if c.exists("Conversation")
                else ""
            )
            faction = int(c.acquire("FactionID", 0))
            kind = "enemy" if faction in HOSTILE_FACTIONS else "npc"
            entry: dict[str, Any] = {
                "kind": kind,
                "tag": tag,
                "resref": resref,
                "name": _extract_locstring_simple(c, "FirstName") or tag or resref,
                "x": cx,
                "y": cy,
                "hp": hp,
                "max_hp": int(c.acquire("MaxHitPoints", hp)),
                "faction_id": faction,
                "sector": temp_map.world_to_sector(cx, cy),
            }
            if conversation:
                entry["conversation"] = conversation
            pois.append(entry)

    _ensure_poi_keys(module_name.lower(), pois)
    _ensure_poi_keys(module_name.lower(), waypoints)
    temp_map.pois = pois
    temp_map.waypoints = waypoints
    temp_map.data["pois"] = pois
    temp_map.data["waypoints"] = waypoints
    temp_map.data["pc"] = pc
    return temp_map


def extract_area_map_from_save(
    save_dir: Path,
    *,
    module_override: str | None = None,
    out_json: Path | None = _DEFAULT_MAP_SENTINEL,
) -> AreaSectorMap:
    """Extrait la carte sectorisée complète du module actif d'une sauvegarde KotOR 2."""
    ensure_pykotor_path()
    from pykotor.resource.formats.erf import read_erf
    from pykotor.resource.formats.gff import read_gff

    nfo = read_gff(save_dir / "savenfo.res").root
    area_name = str(nfo.acquire("AREANAME", ""))
    last_module = (module_override or str(nfo.acquire("LASTMODULE", ""))).strip()
    if not last_module:
        raise RuntimeError(f"LASTMODULE vide dans {save_dir / 'savenfo.res'}")

    sav = read_erf(save_dir / "SAVEGAME.sav")
    mod_res = next(
        (
            r
            for r in sav
            if str(r.resref).lower() == last_module.lower() and r.restype.extension == "sav"
        ),
        None,
    )
    if mod_res is None:
        raise FileNotFoundError(f"Module {last_module!r} absent de {save_dir / 'SAVEGAME.sav'}")

    mod_erf = read_erf(mod_res.data)
    are_root = read_gff(next(r.data for r in mod_erf if r.restype.extension == "are")).root
    git_root = read_gff(next(r.data for r in mod_erf if r.restype.extension == "git")).root
    ifo_root = read_gff(next(r.data for r in mod_erf if r.restype.extension == "ifo")).root

    pc_info: dict[str, Any] = {"x": 0.0, "y": 0.0, "z": 0.0, "ox": 1.0, "oy": 0.0}
    if ifo_root.exists("Mod_PlayerList"):
        plist = ifo_root.get_list("Mod_PlayerList")
        if plist and len(plist) > 0:
            pc = plist[0]
            pc_info = {
                "x": round(float(pc.acquire("XPosition", 0.0)), 3),
                "y": round(float(pc.acquire("YPosition", 0.0)), 3),
                "z": round(float(pc.acquire("ZPosition", 0.0)), 3),
                "ox": round(float(pc.acquire("XOrientation", 1.0)), 4),
                "oy": round(float(pc.acquire("YOrientation", 0.0)), 4),
            }

    amap = _build_area_map_from_roots(
        module_name=last_module,
        area_name=area_name,
        are_root=are_root,
        git_root=git_root,
        pc_info=pc_info,
        source=f"save:{save_dir.name}",
    )
    if out_json is not None:
        resolved_out = get_default_map_json() if out_json is _DEFAULT_MAP_SENTINEL else Path(out_json)
        amap.save(resolved_out)
    return amap


def extract_from_installation(
    module_name: str,
    kotor2_dir: Path | str | None = None,
    save_path: Path | str | None = None,
    map_out: Path | str | None = _DEFAULT_MAP_SENTINEL,
) -> AreaSectorMap:
    """Charge `.are` et `.git` directement depuis l'installation KotOR 2 (`Modules/<mod>.rim` et `_s.rim`).

    Fonctionne sans sauvegarde pré-préparée (ex. `005EBO`, `103per`, insensible à la casse).
    Si `save_path` est fourni et correspond au même module, fusionne la position/état
    du joueur et la carte dynamique de la sauvegarde.
    """
    ensure_pykotor_path()
    from pykotor.extract.installation import Installation
    from pykotor.resource.formats.erf import read_erf
    from pykotor.resource.formats.gff import read_gff
    from pykotor.resource.formats.rim import read_rim

    root_dir = Path(kotor2_dir) if kotor2_dir is not None else KOTOR2_DIR
    if not root_dir.is_dir():
        raise FileNotFoundError(f"Dossier KotOR 2 introuvable : {root_dir}")

    mod_clean = module_name.strip().removesuffix(".rim").removesuffix(".mod").removesuffix(".sav")
    if not mod_clean:
        raise ValueError("module_name vide.")
    mod_low = mod_clean.lower()

    # 1. Tenter de fusionner depuis save_path (ou "auto" -> derniere sauvegarde active)
    area_name = ""
    pc_info: dict[str, Any] | None = None
    save_are_root: Any = None
    save_git_root: Any = None

    resolved_sp: Path | None = None
    if isinstance(save_path, str) and save_path.strip().lower() in ("auto", "latest"):
        try:
            from core.kotor_io import resolve_kotor_save_dir

            resolved_sp = resolve_kotor_save_dir("latest", cloudsaves_dir=CLOUDSAVES_DIR, module_hint=mod_low)
        except Exception:
            resolved_sp = None
    elif save_path is not None:
        resolved_sp = Path(save_path)

    if resolved_sp is not None:
        sp = resolved_sp
        if sp.is_dir() and (sp / "SAVEGAME.sav").is_file():
            try:
                last_mod = ""
                if (sp / "savenfo.res").is_file():
                    nfo = read_gff(sp / "savenfo.res").root
                    last_mod = str(nfo.acquire("LASTMODULE", "")).strip()
                    if last_mod.lower() == mod_low:
                        area_name = str(nfo.acquire("AREANAME", ""))
                # SAVEGAME.sav contient <mod>.sav pour chaque module deja visite dans la campagne !
                sav = read_erf(sp / "SAVEGAME.sav")
                mod_res = next(
                    (
                        r
                        for r in sav
                        if str(r.resref).lower() == mod_low and r.restype.extension == "sav"
                    ),
                    None,
                )
                if mod_res is not None:
                    mod_erf = read_erf(mod_res.data)
                    are_res = next((r for r in mod_erf if r.restype.extension == "are"), None)
                    git_res = next((r for r in mod_erf if r.restype.extension == "git"), None)
                    ifo_res = next((r for r in mod_erf if r.restype.extension == "ifo"), None)
                    if are_res is not None:
                        save_are_root = read_gff(are_res.data).root
                    if git_res is not None:
                        save_git_root = read_gff(git_res.data).root
                    if ifo_res is not None and last_mod.lower() == mod_low:
                        ifo_root = read_gff(ifo_res.data).root
                        if ifo_root.exists("Mod_PlayerList"):
                            plist = ifo_root.get_list("Mod_PlayerList")
                            if plist and len(plist) > 0:
                                pc = plist[0]
                                pc_info = {
                                    "x": round(float(pc.acquire("XPosition", 0.0)), 3),
                                    "y": round(float(pc.acquire("YPosition", 0.0)), 3),
                                    "z": round(float(pc.acquire("ZPosition", 0.0)), 3),
                                    "ox": round(float(pc.acquire("XOrientation", 1.0)), 4),
                                    "oy": round(float(pc.acquire("YOrientation", 0.0)), 4),
                                }
            except Exception:
                # Repli silencieux sur les RIM d'installation
                pass

    # 2. Charger .are / .git / .ifo depuis l'installation KotOR 2 (insensible à la casse)
    are_root = save_are_root
    git_root = save_git_root
    ifo_root_inst: Any = None

    modules_dir = root_dir / "Modules"
    candidate_archives: list[Path] = []
    if modules_dir.is_dir():
        target_names = (f"{mod_low}.rim", f"{mod_low}_s.rim", f"{mod_low}.mod")
        for f in modules_dir.iterdir():
            if f.is_file() and f.name.lower() in target_names:
                candidate_archives.append(f)
        # Premier fichier retenu pour chaque ressource, priorité au .mod.
        order = {f"{mod_low}.rim": 0, f"{mod_low}_s.rim": 1, f"{mod_low}.mod": 2}
        candidate_archives.sort(key=lambda p: order.get(p.name.lower(), 9), reverse=True)

    for arch_path in candidate_archives:
        ext = arch_path.suffix.lower()
        reader = read_rim if ext == ".rim" else read_erf
        arch = reader(arch_path)
        for res in arch:
            r_ext = res.restype.extension.lower()
            if r_ext == "are" and are_root is None:
                are_root = read_gff(res.data).root
            elif r_ext == "git" and git_root is None:
                git_root = read_gff(res.data).root
            elif r_ext == "ifo" and ifo_root_inst is None:
                ifo_root_inst = read_gff(res.data).root

    # 3. Fallback via pykotor Installation API si non trouvé en scan direct
    if are_root is None or git_root is None:
        inst = Installation(root_dir)
        for res in inst.module_resources(f"{mod_low}.rim"):
            r_ext = res.restype().extension.lower()
            if r_ext == "are" and are_root is None:
                are_root = read_gff(res.data()).root
            elif r_ext == "git" and git_root is None:
                git_root = read_gff(res.data()).root
            elif r_ext == "ifo" and ifo_root_inst is None:
                ifo_root_inst = read_gff(res.data()).root

    if are_root is None or git_root is None:
        raise FileNotFoundError(
            f"Impossible de trouver .are/.git pour le module {module_name!r} dans {modules_dir}"
        )

    if pc_info is None and ifo_root_inst is not None:
        try:
            entry_x = float(ifo_root_inst.acquire("Mod_Entry_X", 0.0))
            entry_y = float(ifo_root_inst.acquire("Mod_Entry_Y", 0.0))
            entry_z = float(ifo_root_inst.acquire("Mod_Entry_Z", 0.0))
            dir_x = float(ifo_root_inst.acquire("Mod_Entry_Dir_X", 1.0))
            dir_y = float(ifo_root_inst.acquire("Mod_Entry_Dir_Y", 0.0))
            pc_info = {
                "x": round(entry_x, 3),
                "y": round(entry_y, 3),
                "z": round(entry_z, 3),
                "ox": round(dir_x, 4),
                "oy": round(dir_y, 4),
            }
        except Exception:
            pc_info = {"x": 0.0, "y": 0.0, "z": 0.0, "ox": 1.0, "oy": 0.0}

    src_label = f"installation:{mod_low}"
    if save_git_root is not None and resolved_sp is not None:
        src_label += f"+save:{resolved_sp.name}"

    amap = _build_area_map_from_roots(
        module_name=mod_low,
        area_name=area_name,
        are_root=are_root,
        git_root=git_root,
        pc_info=pc_info,
        source=src_label,
        installation=root_dir,
    )
    if map_out is not None:
        resolved_out = get_default_map_json() if map_out is _DEFAULT_MAP_SENTINEL else Path(map_out)
        amap.save(resolved_out)
    return amap


def resolve_save_path(preset_or_dir: str) -> Path:
    key = preset_or_dir.strip().lower()
    if key in PRESETS:
        return CLOUDSAVES_DIR / PRESETS[key]
    cand = Path(preset_or_dir)
    if cand.is_dir():
        return cand
    return resolve_save_dir(preset_or_dir)


def main() -> int:
    p = argparse.ArgumentParser(description="Sectoriseur de carte et navigateur Odyssey")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_ex = sub.add_parser("extract", help="Extrait la carte sectorisée d'une sauvegarde")
    sp_ex.add_argument("source", help="Preset (avant-combat, etabli, test_auto) ou dossier de save")
    sp_ex.add_argument("--module", default=None, help="Forcer un module spécifique de SAVEGAME.sav")
    sp_ex.add_argument("--out", default=str(DEFAULT_MAP_JSON), help="Chemin du JSON exporté")

    sp_in = sub.add_parser("extract-inst", help="Extrait la carte directement depuis Modules/*.rim")
    sp_in.add_argument("module", help="Nom du module (ex. 005EBO, 103per)")
    sp_in.add_argument("--kotor2-dir", default=None)
    sp_in.add_argument("--save", default=None)
    sp_in.add_argument("--out", default=str(DEFAULT_MAP_JSON))

    sp_br = sub.add_parser("brief", help="Affiche le briefing tactique depuis le JSON exporté")
    sp_br.add_argument("--map", default=str(DEFAULT_MAP_JSON))
    sp_br.add_argument("--x", type=float, default=None)
    sp_br.add_argument("--y", type=float, default=None)

    sp_pl = sub.add_parser("plan", help="Calcule un itinéraire multi-waypoints vers une cible")
    sp_pl.add_argument("target", help="Nom de secteur (ex. G5) ou tag de POI (ex. workbench)")
    sp_pl.add_argument("--map", default=str(DEFAULT_MAP_JSON))
    sp_pl.add_argument("--from-x", type=float, default=None)
    sp_pl.add_argument("--from-y", type=float, default=None)

    sp_cal = sub.add_parser("calibrate-image", help="Extrait la grille praticable depuis un PNG 1024x768 de la Carte (M)")
    sp_cal.add_argument("image", help="Capture PNG 1024x768 de l'écran Carte")
    sp_cal.add_argument("--map", default=str(DEFAULT_MAP_JSON))

    args = p.parse_args()

    if args.cmd == "extract":
        sdir = resolve_save_path(args.source)
        amap = extract_area_map_from_save(sdir, module_override=args.module, out_json=Path(args.out))
        print(f"[OK] Carte sectorisée exportée -> {args.out}")
        print(amap.format_llm_briefing())
        return 0

    if args.cmd == "extract-inst":
        amap = extract_from_installation(
            args.module,
            kotor2_dir=args.kotor2_dir,
            save_path=args.save,
            map_out=Path(args.out),
        )
        print(f"[OK] Carte sectorisée (installation) exportée -> {args.out}")
        print(amap.format_llm_briefing())
        return 0

    if args.cmd == "brief":
        amap = AreaSectorMap.load(Path(args.map))
        print(amap.format_llm_briefing(px=args.x, py=args.y))
        return 0

    if args.cmd == "plan":
        amap = AreaSectorMap.load(Path(args.map))
        sx = args.from_x if args.from_x is not None else float(amap.pc_initial.get("x", 0.0))
        sy = args.from_y if args.from_y is not None else float(amap.pc_initial.get("y", 0.0))
        goal = amap.resolve_target(args.target, from_xy=(sx, sy))
        wps = amap.plan_path((sx, sy), (goal["x"], goal["y"]))
        print(
            json.dumps(
                {"start": [sx, sy], "goal": goal, "waypoints": wps},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.cmd == "calibrate-image":
        amap = AreaSectorMap.load(Path(args.map))
        fg = amap.calibrate_from_map_image(Path(args.image))
        amap.save(Path(args.map))
        print(f"[OK] Grille fine calibrée ({fg['cols']}x{fg['rows']}, walkable={fg['walkable_ratio']*100:.1f}%)")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
