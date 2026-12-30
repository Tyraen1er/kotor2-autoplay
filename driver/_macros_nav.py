"""Sous-module interne : pas pause-pas, navigation sectorisée, combat et macros UI calibrées."""

from __future__ import annotations

import math
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import requests

sys.dont_write_bytecode = True

try:
    from core.paths import CLOUDSAVES_DIR, STOP_REQUEST_PATH
except ImportError:
    CLOUDSAVES_DIR = Path(
        r"D:\SteamLibrary\steamapps\common\Knights of the Old Republic II\cloudsaves\50430446"
    )
    STOP_REQUEST_PATH = Path(__file__).resolve().parents[1] / "logs" / "runtime" / "stop.request"

try:
    from core.kotor_io import EQUIP_SLOTS_1024, read_save_last_module
except ImportError:
    EQUIP_SLOTS_1024 = {
        "implant": (640, 210),
        "tete": (715, 210),
        "head": (715, 210),
        "gants": (790, 210),
        "hands": (790, 210),
        "gloves": (790, 210),
        "bras_gauche": (640, 290),
        "left_arm": (640, 290),
        "corps": (715, 290),
        "armor": (715, 290),
        "body": (715, 290),
        "bras_droit": (790, 290),
        "right_arm": (790, 290),
        "ceinture": (715, 365),
        "belt": (715, 365),
        "arme_gauche": (640, 445),
        "left_weapon": (640, 445),
        "offhand": (640, 445),
        "off_hand": (640, 445),
        "arme_droite": (790, 445),
        "right_weapon": (790, 445),
        "mainhand": (790, 445),
        "main_hand": (790, 445),
    }

    def read_save_last_module(save_dir: Path) -> str:
        return ""

from driver._win32_input import (
    StoppedByUser,
    get_stop_reason,
    interruptible_sleep,
    is_stop_requested,
)

EQUIP_LIST_ROWS_Y_1024: tuple[int, ...] = (192, 235, 278, 320, 362, 405)

_MENU_1280x720_OVERRIDES: dict[tuple[int, int], tuple[int, int]] = {
    (620, 340): (770, 320),
    (620, 355): (770, 333),
    (620, 390): (770, 365),
    (280, 512): (350, 480),
    (512, 384): (640, 360),
    (620, 540): (770, 505),
}


def _facade() -> Any:
    return sys.modules.get("driver.kotor2_driver") or sys.modules.get("kotor2_driver")


def scale_coords_1024(
    x: int,
    y: int,
    client_size: list[int] | tuple[int, int] | None,
) -> tuple[int, int]:
    """Met à l'échelle une coordonnée UI calibrée 1024x768 vers la taille cliente réelle."""
    if isinstance(client_size, (list, tuple)) and len(client_size) == 2:
        cw, ch = int(client_size[0]), int(client_size[1])
        if [cw, ch] == [1280, 720]:
            return _MENU_1280x720_OVERRIDES.get((x, y), (round(x * 1.25), round(y * 0.9375)))
        if [cw, ch] != [1024, 768] and cw > 0 and ch > 0:
            return round(x * cw / 1024.0), round(y * ch / 768.0)
    return x, y


def _resolve_client_size(
    explicit: Any = None,
    remote_url: str | None = None,
) -> list[int] | None:
    if isinstance(explicit, (list, tuple)) and len(explicit) == 2:
        return [int(explicit[0]), int(explicit[1])]
    drv = _facade()
    try:
        win_info: dict[str, Any] | None = None
        if remote_url:
            resp = requests.get(f"{remote_url.rstrip('/')}/status", timeout=2.0)
            if resp.status_code == 200:
                win_info = (resp.json() or {}).get("window")
        elif drv is not None:
            win_info = drv.find_kotor2_window()
        if (
            isinstance(win_info, dict)
            and int(win_info.get("width") or 0) > 0
            and int(win_info.get("height") or 0) > 0
        ):
            return [int(win_info["width"]), int(win_info["height"])]
    except Exception:
        pass
    return None


def control_issue(gs: dict[str, Any], module: str = "") -> str | None:
    if not gs.get("fresh") or gs.get("age_s", 0) > 0.8:
        return "TELEMETRY_UNAVAILABLE"
    if not gs.get("ingame") or not gs.get("leader_valid"):
        return "NO_LEADER"
    if not gs.get("module") or (module and module.casefold() != gs["module"].casefold()):
        return "MODULE_CHANGED"
    if gs.get("paused") is None or gs.get("pause_mask") is None:
        return "PAUSE_UNKNOWN"
    if gs["pause_mask"] & ~2:
        return "ENGINE_PAUSE"
    if not gs.get("hud_visible"):
        return "HUD_HIDDEN"
    return None


def _set_pause(
    gs: dict[str, Any], paused: bool, backend: str, remote_url: str | None, *, finalize_stop: bool = False
) -> dict[str, Any]:
    drv = _facade()
    issue = control_issue(gs)
    if issue:
        raise RuntimeError(issue)
    if gs["paused"] == paused:
        return gs
    if finalize_stop:
        # Only the server finalizer may emit one local Space during a stop.
        if not paused or remote_url is not None or not is_stop_requested():
            raise RuntimeError("Mise en pause d'urgence annulée")
        drv.focus_kotor2()
        gs = drv.read_game_state()
        if gs.get("paused") is not False or gs.get("pause_mask") != 0 or control_issue(gs) or not is_stop_requested():
            return gs
        sc, extended = drv.SCANCODES["space"]
        drv._send_scan_key(sc, extended, key_up=False)
        try:
            time.sleep(0.08)
        finally:
            drv._send_scan_key(sc, extended, key_up=True)
    else:
        drv.do_press("space", hold=0.08, backend=backend, remote_url=remote_url)
    deadline = time.monotonic() + 1.2
    while time.monotonic() < deadline:
        time.sleep(0.05)
        new = drv.read_game_state()
        if new.get("tick") != gs["tick"] and not control_issue(new, gs["module"]) and new["paused"] == paused:
            return new
    raise RuntimeError(f"Pause non confirmée (paused={int(paused)}). Aucun second appui.")


def smart_step(
    *,
    duration: float = 4.0,
    no_unpause: bool = False,
    no_repause: bool = False,
    want_paused_after: bool = True,
    backend: str = "scan",
    remote_url: str | None = None,
    mark_logs: bool = True,
    advance_logs: bool = True,
) -> dict[str, Any]:
    drv = _facade()
    stop_path = getattr(drv, "STOP_REQUEST_PATH", STOP_REQUEST_PATH)
    if mark_logs:
        drv.mark_all_logs()
    gs = drv.read_game_state()
    issue = control_issue(gs)
    if issue:
        raise RuntimeError(issue)
    if not no_unpause:
        gs = drv._set_pause(gs, False, backend, remote_url)
    module = gs["module"]
    world_ran = not gs["paused"] and duration > 0
    t0 = time.monotonic()
    while not gs["paused"]:
        if is_stop_requested():
            raise StoppedByUser(get_stop_reason())
        remaining = duration - (time.monotonic() - t0)
        if remaining <= 0:
            break
        time.sleep(min(0.1, remaining))
        gs = drv.read_game_state()
        issue = control_issue(gs, module)
        if issue:
            raise RuntimeError(issue)

    if want_paused_after and not no_repause and not gs["paused"]:
        last_tick = gs["tick"]
        deadline = time.monotonic() + 0.8
        while gs["tick"] == last_tick:
            if time.monotonic() >= deadline:
                raise RuntimeError("TELEMETRY_STALLED")
            time.sleep(0.05)
            gs = drv.read_game_state()
            issue = control_issue(gs, module)
            if issue:
                raise RuntimeError(issue)
    elapsed = time.monotonic() - t0
    auto_paused = gs["paused"]
    if want_paused_after and not no_repause and not auto_paused:
        gs = drv._set_pause(gs, True, backend, remote_url)
    diffs = drv.diff_all_logs(advance=advance_logs)
    return {
        "ok": True,
        "elapsed_s": round(elapsed, 2),
        "world_ran": world_ran,
        "auto_paused_mid_step": auto_paused,
        "combat_log_diff": diffs["combat_log"],
        "feedback_log_diff": diffs["feedback_log"],
        "game_state": gs,
    }


def heartbeat(
    seconds: float = 6.8,
    *,
    repause: bool = False,
    backend: str = "scan",
    remote_url: str | None = None,
) -> dict[str, Any]:
    drv = _facade()
    result = drv.smart_step(
        duration=max(6.8, seconds),
        no_repause=not repause,
        backend=backend,
        remote_url=remote_url,
        mark_logs=False,
        advance_logs=False,
    )
    if result["auto_paused_mid_step"]:
        raise RuntimeError(f"Heartbeat interrompu par une auto-pause après {result['elapsed_s']} s.")
    return result


def _angle_diff_rad(target_rad: float, current_rad: float) -> float:
    return (target_rad - current_rad + math.pi) % (2.0 * math.pi) - math.pi


class _StopMotion(Exception):
    """Arrêt contrôlé d'une série de touches."""


def _motion_state(
    module: str,
    stop_on_combat: bool = True,
    *,
    start: bool = False,
    ignore_existing_combat: bool = False,
) -> dict[str, Any]:
    drv = _facade()
    if is_stop_requested():
        raise _StopMotion("STOPPED_BY_USER")
    gs = drv.read_game_state()
    issue = control_issue(gs, module)
    if issue:
        raise _StopMotion(issue)
    if gs.get("dlg_active") or (gs.get("menu") or {}).get("screen_id") not in (None, "none", "hud", "unknown"):
        raise _StopMotion("HUD_HIDDEN")
    combat_stop = False
    if stop_on_combat:
        if ignore_existing_combat:
            combat_stop = bool(gs.get("target_valid"))
        else:
            combat_stop = bool(gs["combat"])
    if (not start and gs["paused"]) or combat_stop:
        raise _StopMotion("COMBAT_OR_AUTOPAUSE")
    if gs.get("x") is None or gs.get("y") is None:
        raise _StopMotion("NO_POSITION")
    return gs


def _motion_key(
    key: str,
    hold: float,
    *,
    module: str,
    backend: str,
    remote_url: str | None,
    stop_on_combat: bool = True,
    ignore_existing_combat: bool = False,
    on_sample=None,
) -> dict[str, Any]:
    drv = _facade()
    _motion_state(module, stop_on_combat, ignore_existing_combat=ignore_existing_combat)
    drv.do_press(key, hold=hold, backend=backend, remote_url=remote_url)
    tick = drv._tick_ms()
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        if not interruptible_sleep(0.05):
            raise _StopMotion("STOPPED_BY_USER")
        gs = _motion_state(module, stop_on_combat, ignore_existing_combat=ignore_existing_combat)
        if 0 < (gs["tick"] - tick) % (2**32) < 2**31:
            if on_sample:
                on_sample(gs, key, hold)
            return gs
    raise _StopMotion("TELEMETRY_STALLED")


def _bounce(count: int, interact: bool, **motion: Any) -> dict[str, Any]:
    if interact:
        selected = _motion_key("e", 0.06, **motion)
        if selected.get("target_valid") and not selected.get("combat"):
            tname = str(selected.get("target_name") or "").strip().lower()
            party_names = {
                str(m.get("name") or "").strip().lower()
                for m in (selected.get("party_members") or [])
                if isinstance(m, dict) and m.get("name")
            }
            # Ne pas appuyer aveuglement sur 'r' si la cible cyclee est un compagnon ou une creature vivante (target_hp > 0)
            is_companion = bool(tname and tname in party_names)
            t_hp = selected.get("target_hp")
            t_max = selected.get("target_max_hp")
            is_living_creature = isinstance(t_hp, int) and isinstance(t_max, int) and t_max > 0 and t_hp > 0 and "porte" not in tname and "door" not in tname and "sas" not in tname
            if not is_companion and not is_living_creature:
                _motion_key("r", 0.08, **motion)
                raise _StopMotion("INTERACTION")
    _motion_key("s", 0.22, **motion)
    return _motion_key("a" if count % 2 else "d", 0.34 if count <= 2 else 0.55, **motion)


def advance_and_scan(
    *,
    max_seconds: float = 6.0,
    try_interact: bool = False,
    backend: str = "scan",
    remote_url: str | None = None,
) -> dict[str, Any]:
    drv = _facade()
    drv.mark_all_logs()
    gs = drv.read_game_state()
    use_state = gs["available"]
    motion = dict(module=gs.get("module", ""), backend=backend, remote_url=remote_url)
    t0 = time.monotonic()
    bounces = steps_done = 0
    stop_reason = "TIME_REACHED"
    unpaused_by_us = False
    try:
        if use_state:
            gs = _motion_state(motion["module"], start=True)
            if gs.get("paused") is True:
                gs = drv._set_pause(gs, False, backend, remote_url)
                unpaused_by_us = True
            else:
                gs = drv._set_pause(gs, False, backend, remote_url)
        else:
            prev_img = drv.do_capture(focus=True, remote_url=remote_url)
        while time.monotonic() - t0 < max_seconds:
            if is_stop_requested():
                raise _StopMotion("STOPPED_BY_USER")
            pulse = min(0.45, max_seconds - (time.monotonic() - t0))
            if pulse < 0.1:
                break
            steps_done += 1
            if use_state:
                cur = _motion_key("w", pulse, **motion)
                stuck = math.hypot(cur["x"] - gs["x"], cur["y"] - gs["y"]) < 0.16
                gs = cur
            else:
                drv.do_press("w", hold=pulse, backend=backend, remote_url=remote_url)
                cur_img = drv.do_capture(remote_url=remote_url)
                stuck = drv.compute_screen_diff_pct(prev_img, cur_img, center_only=True) < 1.25
                prev_img = cur_img
            if drv.log_diff(advance=False).strip():
                stop_reason = "COMBAT_LOG_ACTIVITY"
                break
            if stuck:
                if not use_state:
                    stop_reason = "SCREEN_UNCHANGED"
                    break
                bounces += 1
                gs = _bounce(bounces, try_interact, **motion)
    except StoppedByUser:
        stop_reason = "STOPPED_BY_USER"
    except _StopMotion as stop:
        stop_reason = str(stop)
    finally:
        if unpaused_by_us and not is_stop_requested():
            try:
                gs_rep = drv.read_game_state()
                if gs_rep.get("paused") is False and control_issue(gs_rep) is None:
                    drv._set_pause(gs_rep, True, backend, remote_url)
            except Exception:
                pass

    diffs = drv.diff_all_logs()
    return {
        "stopped": stop_reason == "STOPPED_BY_USER",
        "ok": stop_reason in ("TIME_REACHED", "COMBAT_OR_AUTOPAUSE", "COMBAT_LOG_ACTIVITY", "INTERACTION"),
        "stop_reason": stop_reason,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "pulses": steps_done,
        "world_ran": bool(use_state and steps_done),
        "wall_bounces": bounces,
        "combat_log_diff": diffs["combat_log"],
        "feedback_log_diff": diffs["feedback_log"],
        "game_state": drv.read_game_state(),
    }


def _is_companion_blocking_ahead(gs: dict[str, Any], max_dist: float = 1.5) -> bool:
    """Detecte via telemetry_dev v3 si un compagnon bloque le leader a courte distance (hors mode Solo)."""
    if not gs or gs.get("solo") is not False:
        return False
    px, py = gs.get("x"), gs.get("y")
    if px is None or py is None:
        return False
    ox, oy = gs.get("ox"), gs.get("oy")
    for comp in gs.get("party_members") or []:
        if not isinstance(comp, dict):
            continue
        cx, cy = comp.get("x"), comp.get("y")
        if cx is None or cy is None:
            continue
        dx = float(cx) - float(px)
        dy = float(cy) - float(py)
        dist = math.hypot(dx, dy)
        if dist > max_dist:
            continue
        if ox is not None and oy is not None and dist > 0.15:
            dot = (dx * float(ox) + dy * float(oy)) / dist
            if dot < -0.35:
                continue
        return True
    return False


def navigate_to(
    *,
    target: str | None = None,
    x: float | None = None,
    y: float | None = None,
    stop_dist: float = 2.2,
    max_seconds: float = 18.0,
    stop_on_combat: bool = True,
    map_path: Path | None = None,
    exclude_keys: set[str] | list[str] | None = None,
    backend: str = "scan",
    remote_url: str | None = None,
) -> dict[str, Any]:
    drv = _facade()
    sm = drv.sector_map
    resolved_map_path = Path(map_path) if map_path is not None else sm.get_default_map_json()
    try:
        amap = sm.AreaSectorMap.load(resolved_map_path) if resolved_map_path.exists() else None
    except (OSError, ValueError):
        amap = None
    drv.mark_all_logs()
    t0 = time.monotonic()
    wp_idx = bounces = 0
    stop_reason = "TIMEOUT"
    error_msg = ""
    goal: dict[str, Any] = {}
    waypoints: list[tuple[float, float]] = []
    surface = None
    trace, routes = [], []
    replans = 0

    def sample(state, key, hold=0.):
        if len(trace) < 160:
            trace.append(dict(key=key, hold=round(hold, 3), waypoint=wp_idx,
                              elapsed=round(time.monotonic() - t0, 3),
                              **{k: state.get(k) for k in ("tick", "x", "y", "yaw_deg", "camera_yaw_deg")}))

    def plan(pos):
        nonlocal error_msg
        from driver.walkmesh import RouteBlocked
        try:
            path = amap.plan_path(pos, (goal["x"], goal["y"]), stop_dist=stop_dist)
        except RouteBlocked as exc:
            error_msg = str(exc)
            raise _StopMotion("ROUTE_BLOCKED") from exc
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            raise _StopMotion("ROUTE_ERROR") from exc
        routes.append([[round(x, 3), round(y, 3)] for x, y in path])
        return path

    auto_solo_toggled = False
    unpaused_by_us = False
    csize = _resolve_client_size(remote_url=remote_url)

    def _toggle_solo_click() -> None:
        if is_stop_requested():
            raise _StopMotion("STOPPED_BY_USER")
        sx, sy = scale_coords_1024(832, 740, csize)
        c_res = drv.do_click(sx, sy, backend=backend, remote_url=remote_url)
        if isinstance(c_res, dict) and c_res.get("stopped"):
            raise _StopMotion("STOPPED_BY_USER")
        if not interruptible_sleep(0.2):
            raise _StopMotion("STOPPED_BY_USER")

    try:
        gs_probe = drv.read_game_state()
        live_mod = str(gs_probe.get("module") or "").strip().lower()
        outdated = amap and not map_path and amap.data.get("source") and amap.data.get("map_schema") != 2
        if live_mod and live_mod != "dry_run" and (amap is None or amap.module.lower() != live_mod or outdated):
            try:
                amap = sm.extract_from_installation(live_mod, save_path="auto", map_out=resolved_map_path)
            except Exception:
                if amap is not None and (amap.module.lower() != live_mod or outdated):
                    amap = None
        ignore_existing = bool(
            stop_on_combat and gs_probe.get("combat") and not gs_probe.get("target_valid")
        )
        gs = _motion_state(
            amap.module if amap else "",
            stop_on_combat,
            start=True,
            ignore_existing_combat=ignore_existing,
        )
        module = gs["module"]
        motion = dict(
            module=module,
            backend=backend,
            remote_url=remote_url,
            stop_on_combat=stop_on_combat,
            ignore_existing_combat=ignore_existing, on_sample=sample,
        )
        sample(gs, "start")
        start_xy = (gs["x"], gs["y"])
        if amap:
            try:
                goal = amap.resolve_target(target, x=x, y=y, from_xy=start_xy, exclude_keys=exclude_keys)
            except ValueError as exc:
                error_msg = str(exc)
                raise _StopMotion("TARGET_NOT_FOUND") from exc
            waypoints = plan(start_xy)
            surface = amap.surface
        elif x is not None and y is not None:
            goal = {"label": f"({x:.1f}, {y:.1f})", "kind": "coords", "x": x, "y": y}
        else:
            raise _StopMotion("MAP_MISSING")
        gx, gy = goal["x"], goal["y"]
        if not waypoints or (not surface and waypoints[-1] != (gx, gy)):
            waypoints.append((gx, gy))

        turn_sign = 1.0
        turn_rate = 2.6
        def arrived(pos):
            return math.dist(pos, (gx, gy)) <= stop_dist and (
                surface is None or surface.approach_ok(pos, (gx, gy)))

        if not arrived(start_xy):
            gs = drv._set_pause(gs, False, backend, remote_url)
            unpaused_by_us = True
        while time.monotonic() - t0 < max_seconds:
            if is_stop_requested():
                raise _StopMotion("STOPPED_BY_USER")
            px, py = gs["x"], gs["y"]
            if arrived((px, py)):
                stop_reason = "ARRIVED"
                if goal["kind"] in ("workbench", "terminal", "door", "container") and not gs["paused"]:
                    _motion_key("e", 0.07, **motion)
                break
            wx, wy = waypoints[wp_idx]
            dist = math.hypot(wx - px, wy - py)
            if surface:
                # A waypoint near a bend is never skipped through a wall.
                pos = (px, py)
                if (wp_idx + 1 < len(waypoints) and dist < 1.25
                        and surface.visible(pos, waypoints[wp_idx + 1], .16)):
                    wp_idx += 1
                    continue
                if not surface.visible(pos, (wx, wy)) or dist < .12:
                    if replans >= 3:
                        raise _StopMotion("ROUTE_DRIFT")
                    replans += 1
                    waypoints = plan(pos)
                    wp_idx = 0
                    continue
            elif wp_idx < len(waypoints) - 1 and dist <= max(1.0, stop_dist * 0.7):
                wp_idx += 1
                continue
            if gs.get("telemetry_version") == "5" and gs.get("camera_yaw_deg") is None:
                raise _StopMotion("CAMERA_LOST")
            if gs.get("yaw_deg") is None and gs.get("camera_yaw_deg") is None:
                raise _StopMotion("NO_HEADING")
            # With verified camera telemetry W follows the view. On v4 keep the
            # leader estimate and calibrate only after a measurable forward step.
            camera = gs.get("camera_yaw_deg")
            yaw = math.radians(camera if camera is not None else gs["yaw_deg"])
            err = _angle_diff_rad(math.atan2(wy - py, wx - px), yaw)
            if abs(err) > math.radians(12 if surface else 22):
                key = "a" if err * turn_sign > 0 else "d"
                hold = min(0.65, max(0.07, abs(err) / turn_rate))
                gs = _motion_key(key, hold, **motion)
                if camera is not None:
                    if gs.get("camera_yaw_deg") is None:
                        raise _StopMotion("CAMERA_LOST")
                    delta = _angle_diff_rad(math.radians(gs["camera_yaw_deg"]), yaw)
                    if abs(delta) >= math.radians(4):
                        turn_sign = 1.0 if (key == "a") == (delta > 0) else -1.0
                        turn_rate = .55 * turn_rate + .45 * min(5.5, max(1., abs(delta) / hold))
                    continue
                prev_px, prev_py = gs["x"], gs["y"]
                # Si la cible est derriere (>95 deg), mini impulsion 'w' pour aligner le cap sans foncer dans un mur
                if abs(err) > math.radians(95):
                    w_hold = 0.08
                elif abs(err) > math.radians(55):
                    w_hold = 0.14
                else:
                    w_hold = min(0.28, max(0.16, dist / 6.0))
                if surface:
                    w_hold = min(w_hold, max(.065, min(.15, dist / 8.0)))
                gs = _motion_key("w", w_hold, **motion)
                moved = math.hypot(gs["x"] - prev_px, gs["y"] - prev_py)
                # La vitesse dépend de la durée (accélération clavier). Apprendre à chaque
                # déplacement libre, sans figer le taux à celui d'une première impulsion courte.
                if hold >= 0.10 and moved >= 0.14 and gs.get("yaw_deg") is not None:
                    delta = _angle_diff_rad(math.radians(gs["yaw_deg"]), yaw)
                    if abs(delta) > math.radians(6):
                        turn_rate = .55 * turn_rate + .45 * min(5.5, max(1., abs(delta) / hold))
                        turn_sign = 1.0 if (key == "a") == (delta > 0) else -1.0
                if w_hold >= 0.10 and moved < 0.14:
                    bounces += 1
                    if bounces >= 2 and not auto_solo_toggled and _is_companion_blocking_ahead(gs):
                        _toggle_solo_click()
                        auto_solo_toggled = True
                    near_door = amap and any(
                        p["kind"] == "door" and not p.get("locked")
                        and math.hypot(p["x"] - prev_px, p["y"] - prev_py) < 2.5 for p in amap.pois
                    )
                    gs = _bounce(bounces, bool(near_door) and surface is None, **motion)
                continue

            hold = min(.30, max(.065, dist / 7.5)) if surface else min(.45, max(.1, dist / 5.5))
            gs = _motion_key("w", hold, **motion)
            if math.hypot(gs["x"] - px, gs["y"] - py) < 0.14:
                bounces += 1
                if bounces >= 2 and not auto_solo_toggled and _is_companion_blocking_ahead(gs):
                    _toggle_solo_click()
                    auto_solo_toggled = True
                near_door = amap and any(
                    p["kind"] == "door" and not p.get("locked")
                    and math.hypot(p["x"] - px, p["y"] - py) < 2.5 for p in amap.pois
                )
                gs = _bounce(bounces, bool(near_door) and surface is None, **motion)
    except StoppedByUser:
        stop_reason = "STOPPED_BY_USER"
    except _StopMotion as stop:
        stop_reason = str(stop)
    finally:
        if unpaused_by_us and not is_stop_requested():
            try:
                gs_rep = drv.read_game_state()
                if gs_rep.get("paused") is False and control_issue(gs_rep) is None:
                    drv._set_pause(gs_rep, True, backend, remote_url)
            except Exception:
                pass

    gs_end = drv.read_game_state()
    diffs = drv.diff_all_logs()
    sample(gs_end, "end")
    end_xy = [gs_end.get("x"), gs_end.get("y")]
    end_sec = None
    if amap and not control_issue(gs_end, amap.module) and None not in end_xy:
        end_sec = amap.world_to_sector(*end_xy)
    out: dict[str, Any] = {
        "ok": stop_reason in ("ARRIVED", "COMBAT_OR_AUTOPAUSE", "INTERACTION"),
        "stopped": stop_reason == "STOPPED_BY_USER",
        "mode": "telemetry_sector_nav",
        "world_ran": unpaused_by_us,
        "stop_reason": stop_reason,
        "goal": goal,
        "poi_key": str(goal.get("poi_key") or ""),
        "substituted": bool(goal.get("substituted", False)),
        "ambiguous_candidates": list(goal.get("ambiguous_candidates") or []),
        "planner": getattr(amap, "planner", "direct"),
        "clearance_m": getattr(amap, "margin", None),
        "routes": routes,
        "trace": trace,
        "replans": replans,
        "waypoints_count": len(waypoints),
        "waypoint_reached_idx": wp_idx,
        "wall_bounces": bounces,
        "auto_solo_unblocked": auto_solo_toggled,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "end_pos": end_xy,
        "end_sector": end_sec,
        "combat_log_diff": diffs["combat_log"],
        "feedback_log_diff": diffs["feedback_log"],
        "game_state": gs_end,
    }
    if error_msg:
        out["error"] = error_msg
    return out


def run_combat_rounds(
    *,
    rounds: int = 3,
    action_key: str = "1",
    step_duration: float = 4.2,
    cycle_target_if_idle: bool = True,
    backend: str = "scan",
    remote_url: str | None = None,
) -> dict[str, Any]:
    drv = _facade()
    rounds = min(8, max(1, int(rounds)))
    combat_lines: list[str] = []
    feedback_lines: list[str] = []
    idle_streak = 0
    rounds_run = 0
    stop_reason = "ROUNDS_COMPLETED"
    drv.mark_all_logs()
    module = ""

    for r_idx in range(1, rounds + 1):
        gs = drv.read_game_state()
        issue = control_issue(gs, module)
        if issue:
            stop_reason = issue
            break
        module = gs["module"]
        if r_idx > 1 and not gs["combat"]:
            stop_reason = "COMBAT_ENDED"
            break

        drv.do_press(action_key, hold=0.08, backend=backend, remote_url=remote_url)
        time.sleep(0.18)
        st = drv.smart_step(
            duration=step_duration,
            mark_logs=False,
            no_unpause=False,
            no_repause=False,
            want_paused_after=True,
            backend=backend,
            remote_url=remote_url,
        )
        rounds_run += 1
        c_chunk = st["combat_log_diff"].strip()
        f_chunk = st["feedback_log_diff"].strip()
        if c_chunk:
            combat_lines.extend(c_chunk.splitlines())
        if f_chunk:
            feedback_lines.extend(f_chunk.splitlines())

        if not c_chunk and not f_chunk:
            idle_streak += 1
            if cycle_target_if_idle:
                drv.do_press("e", hold=0.07, backend=backend, remote_url=remote_url)
                time.sleep(0.12)
            if idle_streak >= 2:
                stop_reason = "NO_COMBAT_ACTIVITY"
                break
        else:
            idle_streak = 0

    return {
        "ok": stop_reason in ("ROUNDS_COMPLETED", "COMBAT_ENDED"),
        "rounds_executed": rounds_run,
        "stop_reason": stop_reason,
        "combat_log_diff": "\n".join(combat_lines),
        "feedback_log_diff": "\n".join(feedback_lines),
        "game_state": drv.read_game_state(),
    }


def _quicksave_snapshot(qs_dir: Path) -> dict[str, tuple[int, int] | None]:
    """Releve (size, mtime_ns) pour les fichiers requis d'une sauvegarde KotOR 2."""
    snap: dict[str, tuple[int, int] | None] = {}
    for fname in ("SAVEGAME.sav", "savenfo.res"):
        f = qs_dir / fname
        try:
            st = f.stat()
            snap[fname] = (int(st.st_size), int(st.st_mtime_ns))
        except OSError:
            snap[fname] = None
    return snap


def _get_quicksave_mtime() -> float | None:
    cs_dir = getattr(_facade(), "CLOUDSAVES_DIR", CLOUDSAVES_DIR)
    qs_dir = Path(cs_dir) / "000000 - QUICKSAVE"
    if not qs_dir.exists():
        return None
    nfo = qs_dir / "savenfo.res"
    target = nfo if nfo.exists() else qs_dir
    try:
        return target.stat().st_mtime
    except OSError:
        return None


def _stopped_macro(macro: str, reason: str | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "stopped": True,
        "stop_reason": reason or get_stop_reason(),
        "macro": macro,
    }


def run_ui_macro(
    macro: str,
    *,
    args: dict[str, Any] | None = None,
    backend: str = "scan",
    remote_url: str | None = None,
) -> dict[str, Any]:
    drv = _facade()
    a = args or {}
    m = macro.strip().lower()
    if is_stop_requested():
        return _stopped_macro(m)
    resolved_csize = _resolve_client_size(a.get("client_size"), remote_url=remote_url)

    def _guard_stop() -> None:
        if is_stop_requested():
            raise StoppedByUser(get_stop_reason())

    def _sleep(dur: float) -> None:
        if not interruptible_sleep(dur):
            raise StoppedByUser(get_stop_reason())

    def menu_click(x: int, y: int) -> dict[str, Any]:
        _guard_stop()
        sx, sy = scale_coords_1024(x, y, resolved_csize)
        res = drv.do_click(sx, sy, backend=backend, remote_url=remote_url)
        if isinstance(res, dict) and res.get("stopped"):
            raise StoppedByUser(str(res.get("stop_reason") or get_stop_reason()))
        if isinstance(res, dict) and res.get("ok") is False:
            raise RuntimeError(f"Clic refusé ({res.get('error', 'pilote')})")
        return res

    def press_key(key: str, *, hold: float = 0.08) -> None:
        _guard_stop()
        drv.do_press(key, hold=hold, backend=backend, remote_url=remote_url)

    try:
        if m == "new_game":
            # Bouton "Nouvelle partie" au menu principal (1024x768 : (620, 355))
            click_res = menu_click(620, 355)
            wait_total = float(a.get("wait_s", 1.5))
            # Laisser d'abord le moteur Odyssey enregistrer le clic et quitter le menu principal !
            _sleep(max(0.0, min(1.2, wait_total)))
            # Garer ensuite seulement le curseur en (40, 40) pour ne pas survoler la 4e silhouette sur class_select
            _guard_stop()
            park_x, park_y = scale_coords_1024(40, 40, resolved_csize)
            try:
                if remote_url:
                    requests.post(f"{remote_url.rstrip('/')}/move", json={"x": park_x, "y": park_y}, timeout=2.0)
                else:
                    win_now = drv.find_kotor2_window()
                    if win_now:
                        drv._move_cursor_abs(win_now["left"] + park_x, win_now["top"] + park_y)
            except Exception:
                pass
            if wait_total > 1.2:
                _sleep(wait_total - 1.2)
            return {"ok": True, "macro": m, "click": click_res, "game_state": drv.read_game_state()}

        if m == "select_feat":
            # Bouton "CHOISIR DON" en bas a droite de l'ecran Dons (1024x768 : (708, 618))
            click_res = menu_click(708, 618)
            _sleep(float(a.get("wait_s", 0.35)))
            return {"ok": True, "macro": m, "click": click_res}

        if m in ("recommended_feat", "recommended_skills"):
            # Filet de securite sur les ecrans Dons / Competences : "RECOMMANDE" (520, 678) puis "OK" (330, 678)
            c1 = menu_click(520, 678)
            _sleep(0.5)
            c2 = menu_click(330, 678)
            _sleep(float(a.get("wait_s", 0.8)))
            return {"ok": True, "macro": m, "click_recommended": c1, "click_ok": c2}

        if m == "dismiss_popup":
            # Bouton "[ OK ]" centré des notifications HUD / popups didacticielles en jeu :
            # la hauteur varie selon le nombre de lignes (y ~ 400 sur "NOUVELLE ENTRÉE DANS LE JOURNAL",
            # y ~ 440..573 sur les grands tutoriels), et plusieurs popups peuvent être empilées.
            wait_s = float(a.get("wait_s", 0.35))
            max_dismiss = max(1, min(4, int(a.get("max_dismiss", 3))))
            locate_fn = getattr(drv, "locate_popup_ok_1024", None)

            def _grab_popup_image(seed_img: Any = None) -> Any:
                if seed_img is not None:
                    return seed_img
                try:
                    if remote_url:
                        return drv.do_capture(grid=False, focus=False, remote_url=remote_url)
                    win_live = drv.find_kotor2_window()
                    if isinstance(win_live, dict) and win_live.get("hwnd"):
                        return drv.do_capture(grid=False, focus=False, remote_url=None)
                except Exception:
                    return None
                return None

            clicks_done: list[dict[str, Any]] = []
            coords_1024: list[tuple[int, int]] = []
            cur_img = _grab_popup_image(a.get("image"))
            detected = locate_fn(cur_img) if (callable(locate_fn) and cur_img is not None) else None

            if detected is None:
                # Une simple mention PAUSE ne justifie aucun clic dans le monde.
                return {"ok": False, "macro": m, "detected": False, "coords_1024": [],
                        "dismissed_count": 0, "error": "NO_POPUP_OK"}

            prev_btn: tuple[int, int] | None = None
            same_btn_streak = 0
            for idx in range(max_dismiss):
                if detected is None:
                    break
                if prev_btn is not None and abs(detected[0] - prev_btn[0]) <= 3 and abs(detected[1] - prev_btn[1]) <= 3:
                    same_btn_streak += 1
                    if same_btn_streak >= 2:
                        break
                else:
                    same_btn_streak = 0
                prev_btn = detected
                bx, by = int(detected[0]), int(detected[1])
                click_res = menu_click(bx, by)
                clicks_done.append(click_res)
                coords_1024.append((bx, by))
                _sleep(wait_s)
                if isinstance(click_res, dict) and click_res.get("ok") is False:
                    break
                if idx + 1 >= max_dismiss:
                    break
                next_img = _grab_popup_image(None)
                if next_img is None:
                    break
                detected = locate_fn(next_img) if callable(locate_fn) else None

            last_click = clicks_done[-1] if clicks_done else {"ok": False}
            return {
                "ok": not (isinstance(last_click, dict) and last_click.get("ok") is False),
                "macro": m,
                "detected": True,
                "coords_1024": coords_1024,
                "dismissed_count": len(clicks_done),
                "click": last_click,
            }

        if m == "quicksave":
            cs_dir = Path(getattr(drv, "CLOUDSAVES_DIR", CLOUDSAVES_DIR))
            qs_dir = cs_dir / "000000 - QUICKSAVE"
            before_snap = _quicksave_snapshot(qs_dir)
            before_mtime = _get_quicksave_mtime()
            press_key("f4", hold=0.08)
            wait_s = float(a.get("wait_s", 2.5))
            poll_s = max(0.02, float(a.get("poll_s", 0.12)))
            deadline = time.monotonic() + max(0.5, wait_s)
            prev_snap: dict[str, tuple[int, int] | None] | None = None
            stable_reads = 0
            savegame_updated = False
            verified = False

            while time.monotonic() < deadline:
                _sleep(poll_s)
                cur_snap = _quicksave_snapshot(qs_dir)
                sav_before = before_snap.get("SAVEGAME.sav")
                sav_now = cur_snap.get("SAVEGAME.sav")
                nfo_now = cur_snap.get("savenfo.res")
                sav_valid = sav_now is not None and sav_now[0] > 0
                nfo_valid = nfo_now is not None and nfo_now[0] > 0
                savegame_updated = sav_valid and (sav_before is None or sav_now[1] > sav_before[1])
                if savegame_updated and sav_valid and nfo_valid:
                    if prev_snap is not None and cur_snap == prev_snap:
                        stable_reads += 1
                    else:
                        stable_reads = 1
                    prev_snap = cur_snap
                    if stable_reads >= 2:
                        verified = True
                        break
                else:
                    prev_snap = None
                    stable_reads = 0

            after_mtime = _get_quicksave_mtime()
            last_module = read_save_last_module(qs_dir) if qs_dir.is_dir() else ""
            return {
                "ok": bool(verified),
                "macro": m,
                "quicksave_dir_exists": qs_dir.exists(),
                "mtime_before": before_mtime,
                "mtime_after": after_mtime,
                "mtime_updated": bool(verified),
                "savegame_updated": bool(savegame_updated),
                "stable_reads": stable_reads,
                "last_module": last_module,
            }

        if m == "toggle_solo":
            click_res = menu_click(832, 740)
            _sleep(0.25)
            return {"ok": True, "macro": m, "click": click_res, "game_state": drv.read_game_state()}

        if m == "equip_slot":
            slot_key = str(a.get("slot", "arme_droite")).strip().lower()
            if slot_key not in EQUIP_SLOTS_1024:
                raise ValueError(f"Slot inconnu {slot_key!r}. Valides: {sorted(EQUIP_SLOTS_1024)}")
            row = min(6, max(1, int(a.get("row", 2))))

            sx, sy = EQUIP_SLOTS_1024[slot_key]
            ry = EQUIP_LIST_ROWS_Y_1024[row - 1]
            press_key("u", hold=0.08)
            _sleep(0.55)
            menu_click(sx, sy)
            _sleep(0.45)
            menu_click(280, ry)
            _sleep(0.35)
            menu_click(312, 678)
            _sleep(0.45)
            press_key("esc", hold=0.08)
            _sleep(0.40)
            _guard_stop()
            hb_auto_paused = False
            try:
                drv.heartbeat(backend=backend, remote_url=remote_url)
            except StoppedByUser:
                raise
            except RuntimeError as exc:
                if "auto-pause" in str(exc).lower():
                    hb_auto_paused = True
                else:
                    raise
            return {
                "ok": True,
                "macro": m,
                "slot": slot_key,
                "row": row,
                "heartbeat": not hb_auto_paused,
                "heartbeat_auto_paused": hb_auto_paused,
            }

        if m == "calibrate_map":
            sm = drv.sector_map
            map_json = Path(a["map_json"]) if a.get("map_json") else sm.get_default_map_json()
            amap = sm.AreaSectorMap.load(map_json)
            issue = control_issue(drv.read_game_state(), amap.module)
            if issue:
                raise RuntimeError(issue)
            press_key("m", hold=0.08)
            _sleep(0.60)
            _guard_stop()
            img = drv.do_capture(grid=False, focus=False, remote_url=remote_url)
            tmp_png = Path(tempfile.gettempdir()) / "kotor2_map_calib.png"
            img.save(tmp_png, format="PNG")
            press_key("esc", hold=0.08)
            _sleep(0.35)
            fg = amap.calibrate_from_map_image(tmp_png)
            amap.save(map_json)
            return {"ok": True, "macro": m, "walkable_ratio": fg["walkable_ratio"]}

        if m == "load_first_save":
            from_ingame = bool(a.get("from_ingame", False))
            from_game_over = bool(a.get("from_game_over", False))
            if a.get("startup") in ("main_menu", "save_list") and not from_game_over and not from_ingame:
                from driver.startup import load_native
                result = load_native(drv, a["startup"], menu_click, _sleep)
                if result is not None:
                    return result
            else:
                if from_game_over:
                    press_key("enter", hold=0.08)
                    _sleep(0.8)
                    gs_chk = drv.read_game_state()
                    if gs_chk.get("fresh") and gs_chk.get("ingame") is True and gs_chk.get("hp", 1) <= 0:
                        menu_click(300, 195)
                        _sleep(0.35)
                        menu_click(340, 678)
                elif from_ingame:
                    press_key("esc", hold=0.08)
                    _sleep(0.55)
                    menu_click(280, 235)
                    _sleep(0.65)
                    menu_click(300, 195)
                    _sleep(0.35)
                    menu_click(340, 678)
                    _sleep(0.45)
                    menu_click(512, 384)
                else:
                    menu_click(620, 390)
                    _sleep(0.75)
                    menu_click(300, 195)
                    _sleep(0.35)
                    menu_click(340, 678)
                _sleep(float(a.get("wait_load_s", 7.5)))
                if not drv.read_game_state().get("leader_valid"):
                    menu_click(512, 384)
                    _sleep(0.5)
                deadline = time.monotonic() + 15
                while control_issue(drv.read_game_state()) and time.monotonic() < deadline:
                    _sleep(0.2)
                final_gs = drv.read_game_state()
                final_issue = control_issue(final_gs)
                if final_issue is not None:
                    return {
                        "ok": False,
                        "macro": m,
                        "error": f"Rechargement non confirme ({final_issue})",
                        "game_state": final_gs,
                    }
            _guard_stop()
            hb_auto_paused = False
            try:
                state = drv.heartbeat(backend=backend, remote_url=remote_url)["game_state"]
            except StoppedByUser:
                raise
            except RuntimeError as exc:
                if "auto-pause" in str(exc).lower():
                    hb_auto_paused = True
                    state = drv.read_game_state()
                else:
                    raise
            return {"ok": True, "macro": m, "game_state": state, "heartbeat_auto_paused": hb_auto_paused}

        if m == "quit_clean":
            gs = drv.read_game_state()
            if gs.get("fresh") and gs.get("ingame") is True:
                press_key("esc", hold=0.08)
                _sleep(0.55)
                menu_click(280, 512)
                _sleep(0.45)
                menu_click(512, 384)
                _sleep(1.8)
                menu_click(620, 540)
            else:
                menu_click(170, 678)
                _sleep(0.7)
                menu_click(620, 540)
            return {"ok": True, "macro": m}
    except StoppedByUser as exc:
        return _stopped_macro(m, str(exc) or get_stop_reason())

    raise ValueError(f"Macro UI inconnue : {macro!r}")
