"""Sous-module interne : journaux (combat_log, feedback_log) et télémétrie telemetry_dev v3/v4/v5."""

from __future__ import annotations

import ctypes
import json
import math
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from driver._menu import MENU_MAX_AGE_S, read_snapshot

sys.dont_write_bytecode = True

try:
    from core.paths import KOTOR2_DIR
except ImportError:
    KOTOR2_DIR = Path(r"D:\SteamLibrary\steamapps\common\Knights of the Old Republic II")

KOTOR2_DIR = Path(KOTOR2_DIR)
COMBAT_LOG = KOTOR2_DIR / "combat_log.txt"
FEEDBACK_LOG = KOTOR2_DIR / "feedback_log.txt"
GAME_STATE_FILE = KOTOR2_DIR / "game_state.txt"
MENU_STATE_FILE = KOTOR2_DIR / "menu_state.txt"
STATE_FILE = Path(tempfile.gettempdir()) / "kotor2_test_driver_state.json"


def _facade() -> Any:
    return sys.modules.get("driver.kotor2_driver") or sys.modules.get("kotor2_driver")


def _load_state() -> dict[str, Any]:
    sf = getattr(_facade(), "STATE_FILE", STATE_FILE)
    if sf.exists():
        try:
            return json.loads(sf.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_state(state: dict[str, Any]) -> None:
    sf = getattr(_facade(), "STATE_FILE", STATE_FILE)
    sf.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _generic_log_mark(log_path: Path, key_prefix: str) -> int:
    size = log_path.stat().st_size if log_path.exists() else 0
    state = _load_state()
    state[f"{key_prefix}_offset"] = size
    state[f"{key_prefix}_mtime"] = log_path.stat().st_mtime if log_path.exists() else 0
    _save_state(state)
    return size


def _generic_log_diff(log_path: Path, key_prefix: str, advance: bool = True) -> str:
    if not log_path.exists():
        return ""
    state = _load_state()
    offset = int(state.get(f"{key_prefix}_offset", 0))
    data = log_path.read_bytes()
    if offset > len(data):
        offset = 0
    chunk = data[offset:]
    if advance:
        state[f"{key_prefix}_offset"] = len(data)
        _save_state(state)
    return chunk.decode("cp1252", errors="replace")


def log_mark() -> int:
    return _generic_log_mark(getattr(_facade(), "COMBAT_LOG", COMBAT_LOG), "combat_log")


def log_diff(advance: bool = True) -> str:
    return _generic_log_diff(getattr(_facade(), "COMBAT_LOG", COMBAT_LOG), "combat_log", advance=advance)


def fblog_mark() -> int:
    return _generic_log_mark(getattr(_facade(), "FEEDBACK_LOG", FEEDBACK_LOG), "feedback_log")


def fblog_diff(advance: bool = True) -> str:
    return _generic_log_diff(getattr(_facade(), "FEEDBACK_LOG", FEEDBACK_LOG), "feedback_log", advance=advance)


def mark_all_logs() -> dict[str, int]:
    drv = _facade()
    return {
        "combat_log": (drv.log_mark if drv else log_mark)(),
        "feedback_log": (drv.fblog_mark if drv else fblog_mark)(),
    }


def diff_all_logs(advance: bool = True) -> dict[str, str]:
    drv = _facade()
    return {
        "combat_log": (drv.log_diff if drv else log_diff)(advance=advance),
        "feedback_log": (drv.fblog_diff if drv else fblog_diff)(advance=advance),
    }


def _parse_bool_val(raw: str | None) -> bool | None:
    if raw is None:
        return None
    v = raw.strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    return None


def _parse_float_or_scaled(
    kv: dict[str, str],
    float_keys: tuple[str, ...],
    milli_keys: tuple[str, ...],
) -> float | None:
    for k in float_keys:
        if k in kv and kv[k] != "":
            try:
                return float(kv[k])
            except ValueError:
                pass
    for k in milli_keys:
        if k in kv and kv[k] != "":
            try:
                return int(kv[k]) / 1000.0
            except ValueError:
                pass
    return None


def _parse_pair_or_ints(
    kv: dict[str, str],
    cur_key: str,
    max_key: str,
) -> tuple[int | None, int | None]:
    raw = kv.get(cur_key, "").strip()
    if "/" in raw:
        left, right = raw.split("/", 1)
        try:
            return int(left.strip()), int(right.strip())
        except ValueError:
            pass
    cur_v: int | None = None
    max_v: int | None = None
    if raw:
        try:
            cur_v = int(float(raw))
        except ValueError:
            pass
    raw_m = kv.get(max_key, "").strip()
    if raw_m:
        try:
            max_v = int(float(raw_m))
        except ValueError:
            pass
    return cur_v, max_v


def _tick_ms() -> int:
    return ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF


def _camera_heading(kv):
    """No synthetic camera angles from the leader or from stale menu data."""
    if (kv.get("telemetry_version") != "5" or kv.get("camera_valid") != "1"
            or kv.get("ingame") != "1" or kv.get("pause_mask") != "0" or kv.get("paused") != "0"
            or kv.get("hud_visible") != "1" or kv.get("leader_valid") != "1"
            or kv.get("dlg_active") != "0" or kv.get("combat") != "0"
            or kv.get("camera_mode", "exploration") != "exploration"):
        return None
    try:
        mr = int(kv["camera_yaw_mrad"])
    except (ValueError, KeyError, TypeError):
        return None
    if not -3142 <= mr <= 3142:
        return None
    return round((math.degrees(mr / 1000.) + 180.) % 360. - 180., 1)


def _valid_snapshot(kv: dict[str, str]) -> bool:
    """Contrat de telemetry_dev v4 et v5. La dernière ligne répète le tick d'ouverture."""
    version = kv.get("telemetry_version")
    if (version not in ("4", "5") or next(reversed(kv)) != "snapshot_tick"
            or kv.get("snapshot_tick") != kv.get("tick")):
        return False
    if version == "5":
        valid = kv.get("camera_valid")
        if valid == "1":
            yaw = kv.get("camera_yaw_mrad", "")
            if (not re.fullmatch(r"-?[0-9]{1,4}", yaw) or abs(int(yaw)) > 3142
                    or kv["ingame"] != "1" or kv["leader_valid"] != "1"
                    or kv.get("pause_mask") != "0" or kv.get("dlg_active") != "0"):
                return False
        elif valid != "0" or "camera_yaw_mrad" in kv:
            return False
    elif "camera_valid" in kv or "camera_yaw_mrad" in kv:
        return False
    if kv["ingame"] == "0":
        return len(kv) == (7 if version == "5" else 6)
    samples = kv.get("unpaused_samples", "")
    if not samples.isdecimal() or len(samples) > 10 or int(samples) > 0xFFFFFFFF:
        return False
    if kv["target_valid"] == "1":
        oid = kv.get("target_id", "")
        if (not oid.isdecimal() or len(oid) > 10 or not 0 < int(oid) <= 0xFFFFFFFF
                or int(oid) == 0x7F000000):
            return False
    elif "target_id" in kv:
        return False
    if kv.get("dlg_active") == "1":
        count = kv.get("dlg_reply_count", "")
        return (kv.get("dlg_kind") in ("1", "2") and len(count) == 1 and count.isdecimal()
                and "dlg_text" in kv and "dlg_speaker" in kv
                and all(f"dlg_reply_{i}" in kv for i in range(1, int(count) + 1)))
    return kv.get("dlg_active") == "0" and "dlg_kind" not in kv


def _snapshot_fields(raw: bytes) -> dict[str, str]:
    kv: dict[str, str] = {}
    for line in raw.decode("cp1252", errors="replace").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key = key.strip().lower()
        if not sep or not key or key in kv:
            return {}
        kv[key] = value.strip()
    if "ingame" not in kv:
        return kv if "tick" not in kv and "telemetry_version" not in kv else {}
    if not raw.endswith(b"\n") or not kv.get("tick", "").isdecimal() or len(kv["tick"]) > 10:
        return {}
    if int(kv["tick"]) > 0xFFFFFFFF:
        return {}
    if any(kv.get(k) not in ("0", "1") for k in ("ingame", "leader_valid", "target_valid")):
        return {}
    versioned = any(key in kv for key in ("telemetry_version", "snapshot_tick", "unpaused_samples",
                                           "dlg_kind", "camera_valid", "camera_yaw_mrad"))
    if versioned and not _valid_snapshot(kv):
        return {}
    if kv["ingame"] == "0":
        if kv["leader_valid"] != "0" or kv["target_valid"] != "0":
            return {}
        return kv if len(kv) == 4 or versioned else {}
    if any(kv.get(k) not in ("0", "1") for k in ("paused", "solo", "hud_visible", "combat")):
        return {}
    expected = {
        "tick", "ingame", "paused", "pause_mask", "solo", "hud_visible", "gui_panels",
        "module", "leader_valid", "combat", "target_valid",
    }
    if "hud_bar_active" in kv:
        if kv["hud_bar_active"] not in ("0", "1"):
            return {}
        expected.add("hud_bar_active")
    for prefix, fields in (
        ("leader", ("x_mm", "y_mm", "z_mm", "ox_milli", "oy_milli", "hp", "hp_max", "fp", "fp_max")),
        ("target", ("x_mm", "y_mm", "hp", "hp_max", "name")),
    ):
        if kv[prefix + "_valid"] == "1":
            expected.update(prefix + "_" + field for field in fields)
    if not expected.issubset(kv.keys()):
        return {}
    str_keys = {"module", "target_name", "dlg_speaker", "dlg_text", "party1_name", "party2_name"}
    try:
        for key in expected:
            if key not in str_keys:
                int(kv[key])
        for key, value in kv.items():
            if key in expected or key in str_keys or key.startswith("dlg_reply_"):
                if key == "dlg_reply_count":
                    rc = int(value)
                    if not 0 <= rc <= 16:
                        return {}
                continue
            if key in ("dlg_active", "party1_valid", "party2_valid", "party1_combat", "party2_combat"):
                if value not in ("0", "1"):
                    return {}
                continue
            if key == "party_count" or key.startswith(("party1_", "party2_")):
                int(value)
        mask = int(kv["pause_mask"])
        if not 0 <= mask <= 255 or bool(mask & 2) != (kv["paused"] == "1"):
            return {}
    except ValueError:
        return {}
    return kv


def read_menu_state(max_age_s: float = MENU_MAX_AGE_S) -> dict[str, Any]:
    """Dernier menu utilisable ou dictionnaire vide. Même répertoire que le HUD."""
    drv = _facade()
    path = getattr(drv, "MENU_STATE_FILE", MENU_STATE_FILE)
    if path == MENU_STATE_FILE:
        path = getattr(drv, "GAME_STATE_FILE", GAME_STATE_FILE).with_name("menu_state.txt")
    return read_snapshot(path, getattr(drv, "_tick_ms", _tick_ms), max_age_s)


def read_game_state(max_age_s: float = 3.0) -> dict[str, Any]:
    """Le menu v4 est indépendant, y compris avant le premier relevé du HUD."""
    state = _read_hud_state(max_age_s)
    if not state.get("raw") or state.get("telemetry_version") in ("4", "5"):
        state.update(read_menu_state(max_age_s))
    return state


def _read_hud_state(max_age_s: float) -> dict[str, Any]:
    gs_file = getattr(_facade(), "GAME_STATE_FILE", GAME_STATE_FILE)
    if not gs_file.exists():
        return {"available": False, "fresh": False}

    kv: dict[str, str] = {}
    mtime = 0.0
    for _ in range(3):
        try:
            mtime = gs_file.stat().st_mtime
            kv = _snapshot_fields(gs_file.read_bytes())
            if kv:
                break
        except OSError:
            pass
        time.sleep(0.01)

    if not kv:
        return {"available": True, "fresh": False, "raw": {}}

    tick_fn = getattr(_facade(), "_tick_ms", _tick_ms)
    tick = int(kv.get("tick", 0))
    age_s = ((tick_fn() - tick) & 0xFFFFFFFF) / 1000 if "tick" in kv else max(0.0, time.time() - mtime)
    x = _parse_float_or_scaled(kv, ("leader_x", "x", "pc_x"), ("leader_x_mm", "x_mm", "pc_x_mm"))
    y = _parse_float_or_scaled(kv, ("leader_y", "y", "pc_y"), ("leader_y_mm", "y_mm", "pc_y_mm"))
    z = _parse_float_or_scaled(kv, ("leader_z", "z", "pc_z"), ("leader_z_mm", "z_mm", "pc_z_mm"))
    ox = _parse_float_or_scaled(kv, ("leader_ox", "ox", "ori_x"), ("leader_ox_milli", "ox_milli"))
    oy = _parse_float_or_scaled(kv, ("leader_oy", "oy", "ori_y"), ("leader_oy_milli", "oy_milli"))

    yaw_deg: float | None = None
    if ox is not None and oy is not None and (abs(ox) > 1e-5 or abs(oy) > 1e-5):
        yaw_deg = round(math.degrees(math.atan2(oy, ox)), 1)
    elif "leader_yaw_mrad" in kv:
        try:
            yaw_rad = int(kv["leader_yaw_mrad"]) / 1000.0
            ox, oy = math.cos(yaw_rad), math.sin(yaw_rad)
            yaw_deg = round(math.degrees(yaw_rad), 1)
        except ValueError:
            pass

    hp, max_hp = _parse_pair_or_ints(kv, "leader_hp", "leader_hp_max")
    if max_hp is None:
        _, max_hp = _parse_pair_or_ints(kv, "leader_max_hp", "leader_max_hp")
        if max_hp is None and "leader_max_hp" in kv:
            try:
                max_hp = int(kv["leader_max_hp"])
            except ValueError:
                pass
    fp, max_fp = _parse_pair_or_ints(kv, "leader_fp", "leader_fp_max")
    thp, tmax_hp = _parse_pair_or_ints(kv, "target_hp", "target_hp_max")

    tx = _parse_float_or_scaled(kv, ("target_x",), ("target_x_mm",))
    ty = _parse_float_or_scaled(kv, ("target_y",), ("target_y_mm",))

    leader_valid = _parse_bool_val(kv.get("leader_valid"))
    if leader_valid is None:
        leader_valid = x is not None and y is not None

    paused = _parse_bool_val(kv.get("paused"))
    pause_mask: int | None = None
    if "pause_mask" in kv and kv["pause_mask"] != "":
        try:
            pause_mask = int(kv["pause_mask"], 0)
        except ValueError:
            pause_mask = None
    hud_visible = _parse_bool_val(kv.get("hud_visible"))
    hud_bar_active = _parse_bool_val(kv.get("hud_bar_active"))
    gui_panels: int | None = None
    if "gui_panels" in kv and kv["gui_panels"] != "":
        try:
            gui_panels = int(kv["gui_panels"], 0)
        except ValueError:
            gui_panels = None

    combat = _parse_bool_val(kv.get("combat") if "combat" in kv else kv.get("in_combat"))
    solo = _parse_bool_val(kv.get("solo") if "solo" in kv else kv.get("solo_mode"))
    ingame = _parse_bool_val(kv.get("ingame"))

    if leader_valid is False or ingame is False:
        x = y = z = ox = oy = yaw_deg = None

    tv_raw = _parse_bool_val(kv.get("target_valid"))
    if tv_raw is False:
        target_valid = False
    else:
        target_valid = bool(tv_raw) or bool(kv.get("target_name"))

    screen = kv.get("screen", kv.get("gui_screen", ""))
    if not screen:
        if ingame is False:
            screen = "menu_or_loading"
        elif ingame is True and hud_visible is not False and (gui_panels or 0) <= 3:
            screen = "hud_ingame"
        elif ingame is True:
            screen = f"gui_overlay(panels={gui_panels},hud={int(bool(hud_visible))},bar={int(hud_bar_active is not False)})"

    party_count: int | None = None
    if "party_count" in kv and kv["party_count"].lstrip("-").isdigit():
        party_count = int(kv["party_count"])
    party_members: list[dict[str, Any]] = []
    for p_idx in (1, 2):
        pfx = f"party{p_idx}"
        if _parse_bool_val(kv.get(f"{pfx}_valid")) is True:
            php, pmax_hp = _parse_pair_or_ints(kv, f"{pfx}_hp", f"{pfx}_hp_max")
            pfp, pmax_fp = _parse_pair_or_ints(kv, f"{pfx}_fp", f"{pfx}_fp_max")
            px_m = _parse_float_or_scaled(kv, (f"{pfx}_x",), (f"{pfx}_x_mm",))
            py_m = _parse_float_or_scaled(kv, (f"{pfx}_y",), (f"{pfx}_y_mm",))
            party_members.append(
                {
                    "slot": p_idx,
                    "name": kv.get(f"{pfx}_name", f"party{p_idx}"),
                    "hp": php,
                    "max_hp": pmax_hp,
                    "fp": pfp,
                    "max_fp": pmax_fp,
                    "x": px_m,
                    "y": py_m,
                    "combat": _parse_bool_val(kv.get(f"{pfx}_combat")),
                }
            )

    dlg_active = _parse_bool_val(kv.get("dlg_active"))
    dlg_speaker = kv.get("dlg_speaker", "") if dlg_active else ""
    dlg_text = kv.get("dlg_text", "") if dlg_active else ""
    dlg_reply_count: int | None = None
    dlg_replies: list[str] = []
    if dlg_active:
        if "dlg_reply_count" in kv:
            try:
                dlg_reply_count = max(0, min(16, int(kv.get("dlg_reply_count", "0") or "0")))
            except ValueError:
                dlg_reply_count = 0
        for r_idx in range(1, (dlg_reply_count or 0) + 1):
            dlg_replies.append(kv.get(f"dlg_reply_{r_idx}", ""))

    return {
        "available": True,
        "fresh": age_s <= max_age_s,
        "age_s": round(age_s, 2),
        "tick": tick,
        "ingame": ingame,
        "module": kv.get("module", ""),
        "screen": screen,
        "telemetry_version": kv.get("telemetry_version"),
        "unpaused_samples": int(kv["unpaused_samples"]) if kv.get("telemetry_version") in ("4", "5") and ingame else None,
        "dlg_kind": {"1": "dialogue", "2": "terminal"}.get(kv.get("dlg_kind")) if dlg_active else None,
        "target_id": (kv.get("target_id", "")[:64] or None) if target_valid else None,
        "quest_revision": kv.get("quest_revision", "")[:48],
        "interaction_result": kv.get("interaction_result", "")[:180],
        "hud_visible": hud_visible,
        "hud_bar_active": hud_bar_active,
        "gui_panels": gui_panels,
        "paused": paused,
        "pause_mask": pause_mask,
        "combat": combat,
        "solo": solo,
        "leader_valid": bool(leader_valid),
        "x": x,
        "y": y,
        "z": z,
        "ox": ox,
        "oy": oy,
        "yaw_deg": yaw_deg,
        "camera_yaw_deg": _camera_heading(kv) if age_s <= min(max_age_s, .8) else None,
        "hp": hp,
        "max_hp": max_hp,
        "fp": fp,
        "max_fp": max_fp,
        "target_valid": target_valid,
        "target_name": kv.get("target_name", kv.get("target_tag", "")),
        "target_x": tx,
        "target_y": ty,
        "target_hp": thp,
        "target_max_hp": tmax_hp,
        "party_count": party_count,
        "party_members": party_members,
        "dlg_active": dlg_active,
        "dlg_speaker": dlg_speaker,
        "dlg_text": dlg_text,
        "dlg_reply_count": dlg_reply_count,
        "dlg_replies": dlg_replies,
        "raw": kv,
    }


def format_game_state_digest(gs: dict[str, Any] | None = None) -> str:
    """Formate un bloc HUD textuel ultra-lisible pour Mistral 5 Nano."""
    drv = _facade()
    s = gs if gs is not None else (drv.read_game_state if drv else read_game_state)()
    from core.perception import menu_brief

    menu = menu_brief(s)
    if not s.get("available") or not s.get("fresh"):
        return menu or "ÉTAT MOTEUR (game_state.txt) : indisponible ou jeu sur menu hors-partie."

    parts_top: list[str] = []
    if s.get("module"):
        parts_top.append(f"module={s['module']}")
    if s.get("screen"):
        parts_top.append(f"écran={s['screen']}")
    if s.get("paused") is not None:
        parts_top.append(f"PAUSE={'OUI' if s['paused'] else 'NON'}")
    pm = s.get("pause_mask")
    if pm is not None and pm != 0 and not (pm == 2 and s.get("paused") is True):
        parts_top.append(f"pause_mask={pm}")
    if s.get("combat") is not None:
        parts_top.append(f"COMBAT={'OUI' if s['combat'] else 'NON'}")
    if s.get("solo") is not None:
        parts_top.append(f"SOLO={'OUI' if s['solo'] else 'NON'}")

    lines = [f"ÉTAT MOTEUR : {' | '.join(parts_top) if parts_top else 'actif'}"]
    if s.get("leader_valid") and s.get("x") is not None and s.get("y") is not None:
        hp_s = f" | PV={s['hp']}/{s['max_hp']}" if s.get("hp") is not None else ""
        fp_s = f" | PF={s['fp']}/{s['max_fp']}" if s.get("fp") is not None else ""
        yaw_s = f" | cap={s['yaw_deg']:+.0f}°" if s.get("yaw_deg") is not None else ""
        lines.append(f"  LEADER : pos=({s['x']:.2f}, {s['y']:.2f}){yaw_s}{hp_s}{fp_s}")

    if s.get("target_valid"):
        tname = s.get("target_name") or "cible"
        tdist = ""
        if (
            s.get("x") is not None
            and s.get("y") is not None
            and s.get("target_x") is not None
            and s.get("target_y") is not None
        ):
            d = math.hypot(float(s["target_x"]) - float(s["x"]), float(s["target_y"]) - float(s["y"]))
            tdist = f" | dist={d:.1f}m"
        thp_s = f" | PV={s['target_hp']}/{s['target_max_hp']}" if s.get("target_hp") is not None else ""
        lines.append(f"  CIBLE ACTIVE : {tname}{tdist}{thp_s}")

    for pm_info in s.get("party_members") or []:
        p_hp = f" | PV={pm_info['hp']}/{pm_info['max_hp']}" if pm_info.get("hp") is not None else ""
        p_fp = f" | PF={pm_info['fp']}/{pm_info['max_fp']}" if pm_info.get("fp") is not None else ""
        lines.append(f"  COMPAGNON #{pm_info.get('slot')} : {pm_info.get('name')}{p_hp}{p_fp}")

    if s.get("dlg_active"):
        spk = f" ({s['dlg_speaker']})" if s.get("dlg_speaker") else ""
        lines.append(f"  DIALOGUE ACTIF{spk} : {s.get('dlg_text') or '(sans texte)'}")
        for idx_r, r_txt in enumerate(s.get("dlg_replies") or [], start=1):
            lines.append(f"    [{idx_r}] {r_txt}")

    if menu:
        lines.append(menu)
    return "\n".join(lines)
