"""Outils specialises du nid Navigation pour Kotor2-autoplay (unifies sur driver.sector_map).

Strictement lecture seule sur l'installation KotOR 2 et les sauvegardes de reference.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[3]
for _p in (str(REPO_ROOT), str(REPO_ROOT / "driver")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.kotor_io import resolve_kotor_save_dir  # noqa: E402
from core.paths import CLOUDSAVES_DIR, KOTOR2_DIR  # noqa: E402
from driver import sector_map as drv_sm  # noqa: E402

def _get_default_map_json() -> Path:
    override = os.environ.get("KOTOR2_AREA_MAP_PATH", "").strip()
    if override:
        return Path(override)
    return Path(tempfile.gettempdir()) / "kotor2_area_map.json"


def _summarize_amap(
    amap: drv_sm.AreaSectorMap,
    map_path: Path,
    x: float | None,
    y: float | None,
) -> dict[str, Any]:
    pc = amap.pc_initial or {}
    px = float(x) if x is not None else float(pc.get("x", 0.0))
    py = float(y) if y is not None else float(pc.get("y", 0.0))
    current_sector = amap.world_to_sector(px, py)

    pois = list(amap.pois)
    doors = [
        {
            "tag": p.get("tag", ""),
            "poi_key": p.get("poi_key", ""),
            "sector": p.get("sector", ""),
            "x": p.get("x", 0.0),
            "y": p.get("y", 0.0),
            "locked": bool(p.get("locked", False)),
            "linked_to_module": p.get("linked_to_module", ""),
        }
        for p in pois
        if p.get("kind") == "door"
    ]
    exits = [
        {
            "tag": p.get("tag", ""),
            "poi_key": p.get("poi_key", ""),
            "sector": p.get("sector", ""),
            "linked_to_module": p.get("linked_to_module", ""),
            "x": p.get("x", 0.0),
            "y": p.get("y", 0.0),
        }
        for p in pois
        if p.get("kind") == "transition" or p.get("linked_to_module")
    ]
    pois_nearby = sorted(
        [
            {
                "kind": p.get("kind", "poi"),
                "tag": p.get("tag", ""),
                **{k: p[k] for k in ("template", "conversation") if p.get(k)},
                "poi_key": p.get("poi_key", ""),
                "name": p.get("name", ""),
                "sector": p.get("sector", ""),
                "distance": round(math.hypot(float(p.get("x", 0.0)) - px, float(p.get("y", 0.0)) - py), 2),
                "x": p.get("x", 0.0),
                "y": p.get("y", 0.0),
            }
            for p in pois
        ],
        key=lambda item: item["distance"],
    )[:12]

    return {
        "ok": True,
        "module": amap.module,
        "area_name": amap.area_name,
        "source": amap.data.get("source", ""),
        "sector_grid": {
            "cols": amap.grid_cols,
            "rows": amap.grid_rows,
        },
        "current_sector": current_sector,
        "current_xy": [round(px, 2), round(py, 2)],
        "exits": exits,
        "doors": doors,
        "pois_nearby": pois_nearby,
        "map_path": str(map_path),
    }


def rebuild_live_module_map(
    module_name: str,
    x: float | None = None,
    y: float | None = None,
    save_name: str = "latest",
) -> dict[str, Any]:
    """Extrait .are/.git (fusionnes avec la sauvegarde active si le module y figure) vers %TEMP%\\kotor2_area_map.json."""
    mod = str(module_name or "").strip()
    if not mod:
        return {"ok": False, "error": "module_name vide"}

    try:
        save_path: Path | None = None
        if save_name and str(save_name).strip().lower() not in ("none", "raw", "rim_only"):
            save_path = resolve_kotor_save_dir(save_name, cloudsaves_dir=CLOUDSAVES_DIR, module_hint=mod)

        map_out = _get_default_map_json()
        amap = drv_sm.extract_from_installation(
            mod,
            kotor2_dir=KOTOR2_DIR,
            save_path=save_path,
            map_out=map_out,
        )
        if x is not None or y is not None:
            if x is not None:
                amap.pc_initial["x"] = round(float(x), 3)
            if y is not None:
                amap.pc_initial["y"] = round(float(y), 3)
            amap.pc_initial["sector"] = amap.world_to_sector(
                float(amap.pc_initial.get("x", 0.0)),
                float(amap.pc_initial.get("y", 0.0)),
            )
            amap.data["pc"] = amap.pc_initial
            amap.save(map_out)
        return _summarize_amap(amap, map_out, x, y)
    except Exception as exc:
        return {"ok": False, "module": mod, "error": f"{type(exc).__name__}: {exc}"}


def _point_to_segment_dist(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom < 1e-9:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
    proj_x, proj_y = ax + t * dx, ay + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def plan_route(
    target: str,
    x: float | None = None,
    y: float | None = None,
    map_path: str = "",
    module_hint: str = "",
    exclude_keys: list[str] | None = None,
) -> dict[str, Any]:
    """Planifie un itineraire multi-waypoints depuis la carte sectorisee et liste les portes sur le trajet."""
    path = Path(map_path) if map_path else _get_default_map_json()
    mod_hint = str(module_hint or "").strip().lower()
    if mod_hint == "dry_run":
        mod_hint = ""

    try:
        amap: drv_sm.AreaSectorMap | None = None
        if path.is_file():
            loaded = drv_sm.AreaSectorMap.load(path)
            if (not mod_hint or loaded.module.lower() == mod_hint) and (
                    map_path or not mod_hint or loaded.data.get("map_schema") == 2):
                amap = loaded

        if amap is None:
            if mod_hint and not map_path:
                rebuilt = rebuild_live_module_map(mod_hint, x=x, y=y)
                if not rebuilt.get("ok"):
                    return {"ok": False, "error": f"Reconstruction carte '{mod_hint}' echouee: {rebuilt.get('error')}"}
                amap = drv_sm.AreaSectorMap.load(path)
            else:
                return {"ok": False, "error": f"Carte introuvable: {path}"}

        pc = amap.pc_initial or {}
        sx = float(x) if x is not None else float(pc.get("x", 0.0))
        sy = float(y) if y is not None else float(pc.get("y", 0.0))
        goal = amap.resolve_target(target, from_xy=(sx, sy), exclude_keys=exclude_keys)
        waypoints = amap.plan_path((sx, sy), (goal["x"], goal["y"]))

        pts = [(sx, sy)] + list(waypoints)
        total_dist = sum(
            math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
            for i in range(len(pts) - 1)
        )

        doors_on_route: list[dict[str, Any]] = []
        locked_doors: list[dict[str, Any]] = []
        for p in amap.pois:
            if p.get("kind") != "door":
                continue
            dx, dy = float(p.get("x", 0.0)), float(p.get("y", 0.0))
            near = any(
                _point_to_segment_dist(dx, dy, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) <= 3.5
                for i in range(len(pts) - 1)
            )
            if near:
                info = {
                    "tag": p.get("tag", ""),
                    "poi_key": p.get("poi_key", ""),
                    "sector": p.get("sector", ""),
                    "locked": bool(p.get("locked", False)),
                    "linked_to_module": p.get("linked_to_module", ""),
                    "x": dx,
                    "y": dy,
                }
                doors_on_route.append(info)
                if info["locked"]:
                    locked_doors.append(info)

        return {
            "ok": True,
            "module": amap.module,
            "planner": amap.planner,
            "clearance_m": amap.margin,
            "start": [round(sx, 2), round(sy, 2)],
            "start_sector": amap.world_to_sector(sx, sy),
            "goal": goal,
            "waypoints": [[round(wx, 2), round(wy, 2)] for wx, wy in waypoints],
            "total_distance_m": round(total_dist, 2),
            "doors_on_route": doors_on_route,
            "locked_doors": locked_doors,
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def diagnose_movement_block(
    positions_xy: list[list[float]],
    solo_mode: bool = False,
    party_members: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Analyse une trace de positions [[x, y], ...] (+ positions compagnons v3) et diagnostique un blocage."""
    if not isinstance(positions_xy, list) or len(positions_xy) < 2:
        return {
            "ok": True,
            "diagnosis": "INSUFFICIENT_DATA",
            "total_path_m": 0.0,
            "net_displacement_m": 0.0,
            "oscillation_radius_m": 0.0,
            "solo_mode": bool(solo_mode),
            "recommendations": ["collect_more_positions"],
        }

    pts = [(float(p[0]), float(p[1])) for p in positions_xy if isinstance(p, (list, tuple)) and len(p) >= 2]
    if len(pts) < 2:
        return {
            "ok": False,
            "error": "Format positions_xy invalide (attendu: [[x, y], ...])",
        }

    total_path = sum(
        math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
        for i in range(len(pts) - 1)
    )
    net_disp = math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    osc_radius = max(math.hypot(p[0] - cx, p[1] - cy) for p in pts)

    reversals = 0
    for i in range(1, len(pts) - 1):
        v1x, v1y = pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]
        v2x, v2y = pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]
        n1, n2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        if n1 > 0.05 and n2 > 0.05:
            cos_a = (v1x * v2x + v1y * v2y) / (n1 * n2)
            if cos_a < -0.35:
                reversals += 1

    last_x, last_y = pts[-1]
    nearby_companion: str | None = None
    if not solo_mode and party_members:
        for comp in party_members:
            if isinstance(comp, dict) and comp.get("x") is not None and comp.get("y") is not None:
                if math.hypot(float(comp["x"]) - last_x, float(comp["y"]) - last_y) <= 1.55:
                    nearby_companion = str(comp.get("name") or f"party{comp.get('slot', '')}")
                    break

    if total_path < 0.6 and net_disp < 0.5:
        if nearby_companion:
            diagnosis = "CONFIRMED_COMPANION_BLOCK"
            recs = ["toggle_solo", "strafe_left_or_right", "replan_route"]
        else:
            diagnosis = "SPATIAL_STAGNATION"
            recs = ["step_back", "strafe_left_or_right", "inspect_locked_doors"]
    elif total_path >= 1.2 and (net_disp / max(total_path, 1e-6) < 0.35 or reversals >= 2) and osc_radius <= 2.5:
        if nearby_companion:
            diagnosis = "CONFIRMED_COMPANION_BLOCK"
            recs = ["toggle_solo", "break_oscillation_with_lateral_step", "replan_route"]
        else:
            diagnosis = "OSCILLATION"
            recs = ["break_oscillation_with_lateral_step", "replan_route"]
    elif net_disp < 0.8 and nearby_companion:
        diagnosis = "CONFIRMED_COMPANION_BLOCK"
        recs = ["toggle_solo", "replan_route"]
    else:
        diagnosis = "FREE_MOVEMENT"
        recs = ["continue_route"]

    out: dict[str, Any] = {
        "ok": True,
        "diagnosis": diagnosis,
        "total_path_m": round(total_path, 3),
        "net_displacement_m": round(net_disp, 3),
        "oscillation_radius_m": round(osc_radius, 3),
        "direction_reversals": reversals,
        "samples": len(pts),
        "solo_mode": bool(solo_mode),
        "recommendations": recs,
    }
    if nearby_companion:
        out["blocking_companion"] = nearby_companion
    return out


TOOLS_REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    "rebuild_live_module_map": rebuild_live_module_map,
    "plan_route": plan_route,
    "diagnose_movement_block": diagnose_movement_block,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Outils Navigation (Kotor2-autoplay)")
    parser.add_argument("--list", action="store_true", help="Liste les outils disponibles")
    parser.add_argument("--call", default=None, help="Nom de l'outil a appeler")
    parser.add_argument("--args", default="{}", help="Arguments JSON de l'outil")
    args = parser.parse_args()

    if args.list:
        print(json.dumps({"tools": sorted(TOOLS_REGISTRY.keys())}, ensure_ascii=False, indent=2))
        return 0

    if args.call:
        fn = TOOLS_REGISTRY.get(args.call)
        if fn is None:
            print(json.dumps({"ok": False, "error": f"Outil inconnu: {args.call}"}, ensure_ascii=False))
            return 1
        try:
            call_args = json.loads(args.args) if args.args else {}
        except json.JSONDecodeError as exc:
            print(json.dumps({"ok": False, "error": f"JSON invalide: {exc}"}, ensure_ascii=False))
            return 1
        result = fn(**call_args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok", True) else 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
