"""Agent Joueur autonome pour KotOR 2 (boucle max_steps + StuckDetector + escalade Resolveur)."""

from __future__ import annotations

import inspect
import json
import math
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
NEST_DIR = SCRIPT_DIR.parent
PROJECT_ROOT = NEST_DIR.parents[1]
for _p in (str(PROJECT_ROOT), str(SCRIPT_DIR), str(PROJECT_ROOT / "driver")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from auto_save import AutoSaveManager  # noqa: E402
from combat_tactics import TacticalCombatController  # noqa: E402
from core.basalt_manager import encode_pil_image_b64  # noqa: E402
from core import objectives, perception, procedures
from core.campaign import Campaign, EFFECTS
from core.handoff import HandoffReport, list_incident_reports  # noqa: E402
from core.paths import RUNTIME_DIR, SESSIONS_DIR, STOP_REQUEST_PATH  # noqa: E402
from core.specialist_runner import load_nest_module  # noqa: E402
from core.tactics_memory import TacticsMemory  # noqa: E402
from core.ui_knowledge import UIKnowledge  # noqa: E402
from exploration_tracker import ExplorationTracker  # noqa: E402
from levelup_controller import LevelUpController  # noqa: E402
from npc_tracker import NpcInteractionTracker  # noqa: E402
from stuck_detector import MAX_CONSECUTIVE_ERRORS, StuckDetector, classify_lock_feedback  # noqa: E402

PROMPT_PATH = NEST_DIR / "documentation" / "prompt_mistral.md"
MANUAL_PATH = NEST_DIR / "documentation" / "manuel_jeu_llm.md"
MAX_DIRECTIVE_LINES = 12
PLAYER_JOURNAL_NAME = "player_actions.jsonl"
MAX_SONDEUR_ESCALATIONS_PER_TURN = 2
DIRECTIVE_UNBLOCK_DIST_M = 1.5
_SECTOR_MAP_CACHE: dict[str, tuple[int, Any]] = {}
_UI_KNOWLEDGE = UIKnowledge()

_LOOT_CONFIRM_KEYWORDS = (
    "objet obtenu",
    "objets obtenus",
    "item acquired",
    "items acquired",
    "crédits",
    "credits",
    "composants",
    "vide",
    "rien d'utile",
)
_PROGRESS_FEEDBACK_KEYWORDS = (
    "journal",
    "quête",
    "quete",
    "expérience",
    "experience",
    "xp",
    "déverrouill",
    "deverrouill",
    "objet obtenu",
    "objets obtenus",
)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _count_session_sondeur_turns(session_id: str) -> int:
    """Compte les escalades deja traitees par le Sondeur dans la session (persistant entre tours/processus)."""
    if not session_id:
        return 0
    try:
        return len(list_incident_reports(session_id, "", from_nests={"Sondeur"}))
    except Exception:
        return 0


def _ui_knowledge_brief(img: Any, uk: UIKnowledge | None = None) -> str:
    """Ce que le Sondeur a deja conclu sur l'ecran affiche (vide si ecran inconnu ou sans capture)."""
    if img is None:
        return ""
    try:
        entry, _dist = (uk or _UI_KNOWLEDGE).match(img)
    except Exception:
        return ""
    return UIKnowledge.format_for_prompt(entry)


def log_player_event(
    session_id: str,
    payload: dict[str, Any],
    *,
    sessions_dir: Path | None = None,
) -> None:
    """Trace un evenement du Joueur dans <sessions_dir>/<session_id>/player_actions.jsonl (ISO-8601 avec fuseau)."""
    try:
        base = Path(sessions_dir) if sessions_dir is not None else SESSIONS_DIR
        out_dir = base / str(session_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        rec = {"ts": _now_iso(), **payload}
        with (out_dir / PLAYER_JOURNAL_NAME).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass


def _truncate_directive(text: str | None, max_lines: int = MAX_DIRECTIVE_LINES) -> str:
    if not text:
        return ""
    lines = [ln.rstrip() for ln in str(text).splitlines() if ln.strip()]
    return "\n".join(lines[:max_lines])


def _load_system_prompt() -> str:
    parts: list[str] = []
    if PROMPT_PATH.is_file():
        parts.append(PROMPT_PATH.read_text(encoding="utf-8").strip())
    else:
        parts.append(
            "Tu es l'agent Joueur autonome pour KotOR 2. "
            'Retourne uniquement un JSON strict {"screen":"...","thought":"...","actions":[{"action":"...","args":{}}]}.'
        )
    return "\n\n".join(parts)


def _get_cached_area_map(module_name: str) -> Any | None:
    """Charge ou extrait la carte sectorisee fusionnee avec la derniere sauvegarde, mise en cache par (module, mtime_ns)."""
    cur_mod = (module_name or "").strip().lower()
    if not cur_mod or cur_mod == "dry_run":
        return None
    try:
        import sector_map as sm_mod

        map_file = sm_mod.get_default_map_json() if hasattr(sm_mod, "get_default_map_json") else sm_mod.DEFAULT_MAP_JSON
        if map_file.is_file():
            mtime_ns = map_file.stat().st_mtime_ns
            cached = _SECTOR_MAP_CACHE.get(cur_mod)
            if cached is not None and cached[0] == mtime_ns:
                return cached[1]
            loaded = sm_mod.AreaSectorMap.load(map_file)
            if loaded.module.lower() == cur_mod and loaded.data.get("map_schema") == 2:
                _SECTOR_MAP_CACHE[cur_mod] = (mtime_ns, loaded)
                return loaded
        amap = sm_mod.extract_from_installation(cur_mod, save_path="auto", map_out=map_file)
        mtime_ns = map_file.stat().st_mtime_ns if map_file.is_file() else 0
        _SECTOR_MAP_CACHE[cur_mod] = (mtime_ns, amap)
        return amap
    except Exception:
        return None


def _build_sector_map_brief(gs: dict[str, Any] | None, exploration_tracker: ExplorationTracker | None = None) -> str:
    if not gs or not gs.get("module") or gs.get("module") == "dry_run":
        return ""
    cur_mod = str(gs.get("module") or "").strip().lower()
    amap = _get_cached_area_map(cur_mod)
    if amap is None:
        if exploration_tracker is not None:
            return exploration_tracker.format_prompt_brief(cur_mod)
        return ""
    try:
        px, py = gs.get("x"), gs.get("y")
        if exploration_tracker is not None and px is not None and py is not None:
            exploration_tracker.record_sector(cur_mod, amap.world_to_sector(float(px), float(py)))
        brief = amap.format_llm_briefing(
            px=px,
            py=py,
            ox=gs.get("ox"),
            oy=gs.get("oy"),
            max_pois=8,
        )
        if exploration_tracker is not None:
            exp_note = exploration_tracker.format_prompt_brief(cur_mod, pois=amap.pois, px=px, py=py)
            if exp_note:
                brief = brief + "\n  " + exp_note
        return brief
    except Exception:
        return ""


def _format_state_brief(gs: dict[str, Any] | None) -> str:
    if not gs:
        return "ÉTAT MOTEUR : indisponible."
    parts = [
        f"module={gs.get('module') or '?'}",
        f"paused={gs.get('paused')} mask={gs.get('pause_mask')} fresh={gs.get('fresh')}",
        f"orientation={gs.get('yaw_deg')} FP={gs.get('fp')}/{gs.get('max_fp')}",
        f"combat={gs.get('combat')} solo={gs.get('solo')}",
        f"hud_visible={gs.get('hud_visible')}",
        f"pos=({gs.get('x')}, {gs.get('y')})",
    ]
    if gs.get("camera_yaw_deg") is not None:
        parts.append(f"caméra={gs['camera_yaw_deg']}°")
    if gs.get("telemetry_version") == "5" and objectives.controlled(gs):
        parts.append("rotate_camera(steps) disponible en exploration, +1 = 45° gauche, -1 = droite")
    if gs.get("unpaused_samples") is not None:
        parts.append(f"unpaused_samples={gs['unpaused_samples']}")
    if gs.get("_popup_ok") is not None:
        parts.append(f"bouton_OK={gs['_popup_ok']}")
    if gs.get("hp") is not None:
        parts.append(f"PV={gs.get('hp')}/{gs.get('max_hp')}")
    if gs.get("target_valid"):
        parts.append(f"cible={gs.get('target_name')}({gs.get('target_hp')}/{gs.get('target_max_hp')})")
        if gs.get("target_id"):
            parts.append(f"id={gs['target_id']}")
    if gs.get("fresh") and gs.get("interaction_result"):
        parts.append(f"résultat moteur={gs['interaction_result']}")
    party_parts = [
        f"{m.get('name')}({m.get('hp')}/{m.get('max_hp')})"
        for m in (gs.get("party_members") or [])
        if isinstance(m, dict) and m.get("hp") is not None
    ]
    if party_parts:
        parts.append("equipe=" + ",".join(party_parts))
    return "ÉTAT MOTEUR : " + " | ".join(parts)


def _extract_directive_and_ttl(input_report: HandoffReport | dict[str, Any] | None) -> tuple[str, int]:
    """Extrait UNIQUEMENT `directive` (<= 12 lignes) et `directive_ttl_steps`. N'accède JAMAIS à `input_report.data`."""
    if input_report is None:
        return "", 0
    if isinstance(input_report, dict):
        raw = input_report.get("directive") or ""
        raw_ttl = input_report.get("directive_ttl_steps", 4)
    else:
        raw = getattr(input_report, "directive", "") or ""
        raw_ttl = getattr(input_report, "directive_ttl_steps", 4)
    directive = _truncate_directive(raw, MAX_DIRECTIVE_LINES)
    if not directive:
        return "", 0
    try:
        ttl = max(1, int(raw_ttl))
    except (TypeError, ValueError):
        ttl = 4
    return directive, ttl


def _extract_directive(input_report: HandoffReport | dict[str, Any] | None) -> str:
    return _extract_directive_and_ttl(input_report)[0]


def _new_incident_id(
    input_report: HandoffReport | dict[str, Any] | None,
    session_id: str,
    next_seq: int,
) -> tuple[str, str]:
    """Genere un nouvel incident_id frais pour chaque escalade Joueur -> Resolveur, tout en conservant le parent."""
    prev_inc = ""
    if input_report is not None:
        prev_inc = str(
            (input_report.get("incident_id") if isinstance(input_report, dict) else getattr(input_report, "incident_id", ""))
            or ""
        )
    return f"{session_id}-inc-{next_seq:04d}", prev_inc


def _build_user_prompt(
    *,
    goal: str,
    directive: str,
    step_idx: int,
    max_steps: int,
    ui_mode: str,
    gs: dict[str, Any] | None,
    combat_diff: str,
    feedback_diff: str,
    recent_actions: list[str],
    map_brief: str = "",
    screen_diff_pct: float | None = None,
    ui_knowledge: str = "",
) -> str:
    sd_part = f" | SCREEN_DIFF={screen_diff_pct:.2f}%" if screen_diff_pct is not None else ""
    blocks = [
        f"OBJECTIF : {goal}",
        f"PAS : {step_idx}/{max_steps} | UI_MODE={ui_mode}{sd_part}",
        _format_state_brief(gs),
    ]
    menu = perception.menu_brief(gs, ui_mode)
    if menu:
        blocks.append(menu)
    if ui_knowledge.strip():
        blocks.append("ECRAN CONNU (effets de touches deja mesures sur cet ecran, applique-les) :\n" + ui_knowledge.strip())
    if map_brief.strip():
        blocks.append(map_brief.strip())
    if directive:
        blocks.append("DIRECTIVE RESOLVEUR (prioritaire, <=12 lignes) :\n" + directive)
    if _manual_pause(gs, ui_mode):
        blocks.append("Pause joueur normale pendant la réflexion (mask=2). Pour laisser agir le monde, "
                      "utilise step, même si la directive parle d'Espace. Le pilote remet ensuite en pause. "
                      "La mention PAUSE seule ne justifie ni dismiss_popup ni une escalade.")
    elif ui_mode == "TERMINAL":
        blocks.append("Console informatique visible. Le relevé du HUD peut être figé. Lis les choix sur "
                      "l'image, envoie une seule touche numérique correspondant au choix voulu, puis réobserve.")
    if recent_actions:
        blocks.append("ACTIONS RÉCENTES : " + " -> ".join(recent_actions[-5:]))
    if combat_diff.strip():
        blocks.append("COMBAT_LOG :\n" + combat_diff.strip()[-600:])
    if feedback_diff.strip():
        blocks.append("FEEDBACK_LOG :\n" + feedback_diff.strip()[-600:])
    blocks.append("Retourne uniquement le JSON strict attendu.")
    return "\n\n".join(blocks)


def _is_dialogue_active(gs: dict[str, Any] | None, ui_mode: str) -> bool:
    mode = (ui_mode or "").strip().upper()
    return mode in ("DIALOGUE", "DIALOGUE_OR_CUTSCENE") or bool((gs or {}).get("dlg_active"))


def _norm_ui_mode_for_invariant(ui_mode: str, gs: dict[str, Any] | None = None) -> str:
    if _is_dialogue_active(gs, ui_mode):
        return "DIALOGUE"
    return (ui_mode or "HUD_INGAME").strip().upper()


def _decision_invariants(gs: dict[str, Any] | None, ui_mode: str) -> dict[str, Any]:
    state = gs or {}
    ingame_val = state.get("ingame") if "ingame" in state else state.get("in_game")
    norm_mode = _norm_ui_mode_for_invariant(ui_mode, state)
    tx = state.get("target_x")
    ty = state.get("target_y")
    td = state.get("target_dist")
    target_pos = (
        round(float(tx), 1) if isinstance(tx, (int, float)) else None,
        round(float(ty), 1) if isinstance(ty, (int, float)) else None,
        round(float(td), 1) if isinstance(td, (int, float)) else None,
    )
    return {
        "module": str(state.get("module") or "").strip().lower(),
        "ui_mode": norm_mode,
        "dlg_kind": state.get("dlg_kind"),
        "dlg_active": _is_dialogue_active(state, ui_mode),
        "combat": bool(state.get("combat")),
        # Sur un ecran modal (MODAL_GUI), Odyssey cesse de rafraichir game_state.txt apres 3 s :
        # ne pas invalider une decision valide pour une simple expiration de `fresh` hors HUD_INGAME.
        "fresh": state.get("fresh") if norm_mode == "HUD_INGAME" else None,
        "paused": state.get("paused"),
        "pause_mask": state.get("pause_mask") if norm_mode == "HUD_INGAME" else None,
        "popup_ok": state.get("_popup_ok") if norm_mode == "HUD_INGAME" else None,
        "target": (state.get("target_valid"), state.get("target_name"), state.get("target_id"), target_pos),
        "ingame": bool(ingame_val) if ingame_val is not None else None,
    }


def _controllable_hud(gs: dict[str, Any] | None, ui_mode: str) -> bool:
    """Vérifier le contrôle du monde avant de toucher à la pause."""
    if not gs:
        return False
    if (ui_mode or "").strip().upper() != "HUD_INGAME":
        return False
    if gs.get("fresh") is not True:
        return False
    age_s = gs.get("age_s")
    if age_s is not None and float(age_s) > 0.8:
        return False
    ingame_val = gs.get("ingame") if "ingame" in gs else gs.get("in_game")
    if ingame_val is not True:
        return False
    if gs.get("leader_valid") is not True:
        return False
    if gs.get("hud_visible") is not True:
        return False
    return not (gs.get("dlg_active") or gs.get("_popup_ok")
                or (gs.get("menu") or {}).get("screen_id") == "message_box")


def _can_pause_hud_ingame(gs: dict[str, Any] | None, ui_mode: str) -> bool:
    return (_controllable_hud(gs, ui_mode) and gs.get("paused") is False
            and gs.get("pause_mask") == 0)


def _manual_pause(gs: dict[str, Any] | None, ui_mode: str) -> bool:
    return (_controllable_hud(gs, ui_mode) and gs.get("paused") is True
            and gs.get("pause_mask") == 2)


def _resume_duration(actions: list, gs: dict, mode: str) -> float | None:
    """Accepter uniquement Espace seul ou Espace puis attente, sous pause joueur."""
    if len(actions) not in (1, 2) or not _manual_pause(gs, mode):
        return None
    if any(not isinstance(a, dict) or not isinstance(a.get("args", {}), dict) for a in actions):
        return None
    args = actions[0].get("args", {})
    if (str(actions[0].get("action")).strip().lower() != "press"
            or str(args.get("key")).strip().lower() != "space" or args.get("repeat", 1) != 1):
        return None
    if len(actions) == 1:
        return 1.0
    if str(actions[1].get("action")).strip().lower() != "wait":
        return None
    try:
        seconds = float(actions[1].get("args", {}).get("seconds", 1.0))
    except (TypeError, ValueError, OverflowError):
        return None
    return min(2.0, seconds) if math.isfinite(seconds) and seconds >= 0.1 else None


def _safe_pause_and_capture(
    driver_mod: Any,
    remote_url: str | None,
    session_id: str,
    seq: int,
) -> str:
    screenshot_path = ""
    try:
        gs = driver_mod.read_game_state()
        if _can_pause_hud_ingame(gs, "HUD_INGAME"):
            check = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
            if (check is not None and driver_mod.detect_ui_mode(gs, check) == "HUD_INGAME"
                    and driver_mod.locate_popup_ok_1024(check) is None):
                driver_mod._set_pause(gs, True, "scan", remote_url)
    except Exception:
        pass
    try:
        img = driver_mod.capture_crop_hd(region="full_1024", focus=False, remote_url=remote_url)
        out_dir = SESSIONS_DIR / str(session_id) / "shots"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"escalate_{seq:04d}.png"
        img.save(out_file, format="PNG")
        screenshot_path = str(out_file)
        try:
            RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(out_file, RUNTIME_DIR / "latest_shot.png")
        except Exception:
            pass
    except Exception:
        pass
    return screenshot_path


def _normalize_ref_coords_1024(rx: float, ry: float, args: dict[str, Any]) -> tuple[float, float]:
    """Convertit en repère 1024x768 si le modèle indique avoir lu ses coordonnées sur l'aperçu 768x576."""
    space = str(args.get("space") or args.get("coord_space") or "").strip().lower()
    if space in ("768x576", "768"):
        return rx * (1024.0 / 768.0), ry * (768.0 / 576.0)
    return rx, ry


def _execute_live_action(
    driver_mod: Any,
    action: str,
    args: dict[str, Any],
    remote_url: str | None,
    *,
    exclude_keys: set[str] | None = None,
) -> dict[str, Any]:
    act = action.strip().lower()
    if act == "press":
        raw_key = str(args.get("key") or "").strip()
        if not raw_key:
            return {"ok": False, "error": "MISSING_KEY"}
        try:
            rep = int(args.get("repeat", 1))
        except (TypeError, ValueError):
            return {"ok": False, "error": "INVALID_REPEAT"}
        if rep < 1:
            return {"ok": False, "error": "INVALID_REPEAT"}
        rep = min(12, rep)
        res = driver_mod.do_press(
            raw_key,
            hold=min(2.0, max(0.02, float(args.get("hold", 0.08)))),
            repeat=rep,
            delay=min(1.0, max(0.03, float(args.get("delay", 0.12)))),
            remote_url=remote_url,
        )
        if isinstance(res, dict):
            if "ok" not in res and not res.get("stopped"):
                res = {"ok": True, **res}
            return res
        return {"ok": True}
    if act == "click":
        try:
            rx = float(args["x"])
            ry = float(args["y"])
        except (KeyError, TypeError, ValueError):
            return {"ok": False, "error": "INVALID_CLICK_COORDS"}
        rx, ry = _normalize_ref_coords_1024(rx, ry, args)
        if not (0.0 <= rx < 1024.0 and 0.0 <= ry < 768.0):
            return {"ok": False, "error": "OUT_OF_REFERENCE_BOUNDS", "ref": [rx, ry]}
        res = driver_mod.do_click(
            rx / 1024.0,
            ry / 768.0,
            norm=True,
            button=str(args.get("button", "left")),
            double=bool(args.get("double", False)),
            remote_url=remote_url,
        )
        return res if isinstance(res, dict) else {"ok": True}
    if act == "step":
        return driver_mod.smart_step(
            duration=float(args.get("duration", 2.5)),
            remote_url=remote_url,
        )
    if act == "wait":
        dur = min(10.0, max(0.1, float(args.get("seconds", 1.5))))
        if hasattr(driver_mod, "interruptible_sleep"):
            completed = driver_mod.interruptible_sleep(dur)
            if not completed:
                return {"ok": False, "stopped": True, "stop_reason": "STOPPED_BY_USER"}
        else:
            time.sleep(dur)
        return {"ok": True}
    if act == "rotate_camera":
        from driver.camera import Camera
        camera = Camera(driver_mod, remote_url)
        yaw = camera.rotate(args.get("steps"))
        return {"ok": True, "camera_yaw_deg": yaw, "trace": camera.log}
    if act == "navigate":
        nav_kwargs: dict[str, Any] = {
            "target": args.get("target"),
            "x": args.get("x"),
            "y": args.get("y"),
            "max_seconds": float(args.get("max_seconds", 18.0)),
            "remote_url": remote_url,
        }
        if exclude_keys:
            nav_kwargs["exclude_keys"] = exclude_keys
        return driver_mod.navigate_to(**nav_kwargs)
    if act == "advance_scan":
        return driver_mod.advance_and_scan(
            max_seconds=float(args.get("seconds", 5.0)),
            try_interact=bool(args.get("interact", False)),
            remote_url=remote_url,
        )
    if act == "combat_rounds":
        tactics = TacticalCombatController(
            attack_key=str(args.get("key", "1")),
            party_cycle=bool(args.get("party_cycle", False)),
        )
        return tactics.run_tactical_rounds(
            rounds=int(args.get("rounds", 3)),
            step_duration=float(args.get("step_duration", 4.2)),
            remote_url=remote_url,
        )
    if act == "scroll":
        sx_raw = args.get("x")
        sy_raw = args.get("y")
        if sx_raw is not None and sy_raw is not None:
            try:
                sx, sy = _normalize_ref_coords_1024(float(sx_raw), float(sy_raw), args)
            except (TypeError, ValueError):
                return {"ok": False, "error": "INVALID_SCROLL_COORDS"}
            if not (0.0 <= sx < 1024.0 and 0.0 <= sy < 768.0):
                return {"ok": False, "error": "OUT_OF_REFERENCE_BOUNDS", "ref": [sx, sy]}
            res = driver_mod.do_scroll(
                int(args.get("clicks", -3)),
                x=sx / 1024.0,
                y=sy / 768.0,
                norm=True,
                remote_url=remote_url,
            )
        else:
            res = driver_mod.do_scroll(
                int(args.get("clicks", -3)),
                remote_url=remote_url,
            )
        return res if isinstance(res, dict) else {"ok": True}
    if act == "type_text":
        res = driver_mod.do_type_text(
            str(args.get("text", "")),
            delay=float(args.get("delay", 0.05)),
            clear_first=bool(args.get("clear_first", False)),
            remote_url=remote_url,
        )
        return res if isinstance(res, dict) else {"ok": True}
    if act == "macro":
        return driver_mod.run_ui_macro(
            str(args.get("name", "")),
            args=args,
            remote_url=remote_url,
        )
    raise ValueError(f"Action inconnue : {action!r}")


def _action_target_desc(act_name: str, act_args: dict[str, Any], res_dict: dict[str, Any]) -> str:
    goal = res_dict.get("goal") if isinstance(res_dict.get("goal"), dict) else {}
    if act_name == "navigate":
        if act_args.get("target") is not None:
            return str(act_args.get("target"))
        if act_args.get("x") is not None and act_args.get("y") is not None:
            return f"({act_args.get('x')},{act_args.get('y')})"
        if goal.get("poi_key") or goal.get("tag") or goal.get("label"):
            return str(goal.get("poi_key") or goal.get("tag") or goal.get("label"))
    for k in ("target", "name", "key", "text"):
        if act_args.get(k) is not None and str(act_args.get(k)) != "":
            return str(act_args.get(k))
    if "x" in act_args and "y" in act_args:
        return f"({act_args.get('x')},{act_args.get('y')})"
    return ""


def _classify_action_outcome(
    act_name: str,
    act_args: dict[str, Any],
    raw_res: Any,
    exc: BaseException | None = None,
) -> dict[str, Any]:
    """Unifie l'interpretation des retours du pilote live et du driver_adapter.

    Retourne un dict avec `kind` parmi:
      - `"stopped"` : arret utilisateur F12 / HTTP 423 / stop.request -> STOPPED_BY_USER
      - `"interrupted"` : interruption legitime (COMBAT / DIALOGUE pendant navigate) -> couper lot sans erreur technique
      - `"error"` : echec d'execution (exception, ok=False, TIMEOUT, TARGET_NOT_FOUND, STUCK, etc.)
      - `"ok"` : succes effectif
    """
    res_dict: dict[str, Any] = raw_res if isinstance(raw_res, dict) else {}
    target_desc = _action_target_desc(act_name, act_args, res_dict)

    if STOP_REQUEST_PATH.is_file():
        return {"kind": "stopped", "stop_reason": "STOPPED_BY_USER", "reason": "stop.request actif", "target": target_desc}

    if exc is not None:
        http_code = getattr(getattr(exc, "response", None), "status_code", None)
        exc_txt = str(exc)
        if (
            exc.__class__.__name__ == "StoppedByUser"
            or http_code == 423
            or "HTTP 423" in exc_txt.upper()
            or "423 CLIENT ERROR" in exc_txt.upper()
            or "STOPPED_BY_USER" in exc_txt.upper()
        ):
            return {"kind": "stopped", "stop_reason": "STOPPED_BY_USER", "reason": exc_txt or "HTTP 423", "target": target_desc}
        return {
            "kind": "error",
            "stop_reason": "EXCEPTION",
            "reason": f"{exc.__class__.__name__}: {exc_txt}",
            "target": target_desc,
        }

    sr_raw = str(res_dict.get("stop_reason") or "").strip()
    sr_up = sr_raw.upper()
    st_up = str(res_dict.get("status") or "").strip().upper()
    if (
        res_dict.get("stopped") is True
        or res_dict.get("http_status") == 423
        or res_dict.get("status_code") == 423
        or st_up in ("STOPPED", "STOPPED_BY_USER")
        or sr_up in ("STOPPED", "STOPPED_BY_USER")
        or sr_raw.lower().startswith("hotkey:")
    ):
        return {
            "kind": "stopped",
            "stop_reason": sr_raw or "STOPPED_BY_USER",
            "reason": str(res_dict.get("error") or res_dict.get("reason") or sr_raw or "STOPPED_BY_USER"),
            "target": target_desc,
        }

    if act_name in ("navigate", "advance_scan") and isinstance(raw_res, dict):
        ok_flag = res_dict.get("ok", True)
        end_gs = res_dict.get("game_state") if isinstance(res_dict.get("game_state"), dict) else {}

        # Interruption legitime par COMBAT ou DIALOGUE (couper le lot pour reobserver sans presser r)
        is_combat_or_dlg_sr = sr_up in (
            "COMBAT",
            "COMBAT_OR_AUTOPAUSE",
            "DIALOGUE",
            "DIALOGUE_OR_CUTSCENE",
            "INTERACTION",
        ) or (sr_up == "HUD_HIDDEN" and bool(end_gs.get("dlg_active")))
        if is_combat_or_dlg_sr:
            explicitly_inactive = (
                ok_flag is False
                and bool(end_gs)
                and end_gs.get("combat") is False
                and end_gs.get("dlg_active") is False
            )
            if not explicitly_inactive:
                return {
                    "kind": "interrupted",
                    "stop_reason": sr_up or "INTERRUPTED",
                    "reason": f"{act_name} interrompu par {sr_up or 'evenement moteur'}",
                    "target": target_desc,
                }

        if act_name == "advance_scan":
            if ok_flag is False:
                err_reason = str(res_dict.get("error") or res_dict.get("reason") or sr_raw or "advance_scan en echec")
                return {"kind": "error", "stop_reason": sr_up or "ACTION_FAILED", "reason": err_reason, "target": target_desc}
            return {"kind": "ok", "stop_reason": sr_up or "OK", "reason": "", "target": target_desc}

        if ok_flag is True and (sr_up == "ARRIVED" or (not sr_up and "stop_reason" not in res_dict)):
            return {"kind": "ok", "stop_reason": "ARRIVED", "reason": "", "target": target_desc}

        err_reason = str(
            res_dict.get("error")
            or res_dict.get("reason")
            or (f"Navigation non aboutie (stop_reason={sr_up})" if sr_up else "Navigation en echec (ok=False)")
        )
        return {
            "kind": "error",
            "stop_reason": sr_up or "NAVIGATION_FAILED",
            "reason": err_reason,
            "target": target_desc,
        }

    if isinstance(raw_res, dict) and res_dict.get("ok") is False:
        err_reason = str(res_dict.get("error") or res_dict.get("reason") or sr_raw or "Action retourne ok=False")
        return {
            "kind": "error",
            "stop_reason": sr_up or "ACTION_FAILED",
            "reason": err_reason,
            "target": target_desc,
        }

    return {"kind": "ok", "stop_reason": sr_up or "OK", "reason": "", "target": target_desc}


def _format_navigate_notes(exec_res: dict[str, Any]) -> str:
    """Extrait poi_key, substituted et ambiguous_candidates d'un retour navigate_to pour le prompt suivant."""
    g_info = exec_res.get("goal") if isinstance(exec_res.get("goal"), dict) else {}
    notes: list[str] = []
    pkey = str(exec_res.get("poi_key") or g_info.get("poi_key") or "").strip()
    if pkey:
        notes.append(f"poi_key={pkey}")
    substituted = bool(exec_res.get("substituted") or g_info.get("substituted"))
    if substituted:
        notes.append("substituted=True")
    amb = exec_res.get("ambiguous_candidates")
    if not amb and isinstance(g_info.get("ambiguous_candidates"), list):
        amb = g_info.get("ambiguous_candidates")
    if isinstance(amb, list) and amb:
        preview = ", ".join(str(x) for x in amb[:4])
        more = f" (+{len(amb) - 4})" if len(amb) > 4 else ""
        notes.append(f"ambiguous_candidates=[{preview}{more}]")
    return (" | " + " | ".join(notes)) if notes else ""


def _call_backend_json(
    backend: Any,
    system_prompt: str,
    user_prompt: str,
    image: Any = None,
) -> dict[str, Any]:
    if not hasattr(backend, "chat_json"):
        raise TypeError("Le backend doit exposer une méthode chat_json(...).")
    mime, image_b64 = encode_pil_image_b64(image)
    sig = inspect.signature(backend.chat_json)
    params = sig.parameters
    accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {
        "system_prompt": system_prompt,
        "user_text": user_prompt,
        "image_b64": image_b64,
        "agent_name": "Joueur",
    }
    if mime and ("image_mime" in params or accepts_kw):
        kwargs["image_mime"] = mime
    res = backend.chat_json(**kwargs)
    if isinstance(res, dict):
        return res
    return json.loads(str(res))


def run_player_turn(
    backend: Any,
    input_report: HandoffReport | dict[str, Any] | None = None,
    session_id: str = "default",
    next_seq: int = 1,
    max_steps: int = 8,
    dry_run: bool = False,
    driver_adapter: Any = None,
    goal: str = "Explorer et progresser de maniere autonome dans KotOR 2.",
    continuous: bool = False,
    *,
    tactics_memory: TacticsMemory | None = None,
    objective: dict | None = None,
    baseline: dict | None = None,
) -> HandoffReport:
    """Exécute un tour du Joueur jusqu'à DONE, ESCALATE (StuckDetector ou Mistral), STOPPED_BY_USER ou max_steps."""
    system_prompt = _load_system_prompt()
    directive, directive_ttl_remaining = _extract_directive_and_ttl(input_report)
    incoming_from = (
        input_report.get("from_nest") if isinstance(input_report, dict) else getattr(input_report, "from_nest", "")
    ) if input_report is not None else ""
    incoming_inc_id = (
        str((input_report.get("incident_id") if isinstance(input_report, dict) else getattr(input_report, "incident_id", "")) or "")
        if input_report is not None
        else ""
    )
    has_resolveur_directive = bool(directive and incoming_inc_id and incoming_from == "Resolveur")
    has_specialist_directive = bool(directive and incoming_from in ("Resolveur", "Sondeur"))
    tactics_mem = tactics_memory or getattr(driver_adapter, "tactics_memory", None) or TacticsMemory()
    outcome_reported = False

    def _report_directive_outcome(succeeded: bool, note: str = "") -> None:
        nonlocal outcome_reported
        if outcome_reported or not has_resolveur_directive:
            return
        outcome_reported = True
        try:
            tactics_mem.mark_outcome(incoming_inc_id, succeeded=succeeded, note=note)
        except Exception:
            pass

    grace_steps_remaining = (
        min(2, directive_ttl_remaining)
        if (directive and incoming_from in ("Resolveur", "Sondeur"))
        else 0
    )
    detector = StuckDetector()
    sessions_dir_override = getattr(driver_adapter, "sessions_dir", None)
    campaign = Campaign(session_id, sessions_dir_override)
    if objective:
        goal = objectives.describe(objective)
        campaign.focus(objective["id"], renewed=incoming_from == "Resolveur")
        catalog = system_prompt.partition("Actions autorisées :")[2]
        system_prompt = PROMPT_PATH.with_name("execution.md").read_text(encoding="utf-8")
        system_prompt += "\nActions autorisées :" + catalog
    ui_knowledge_inst = getattr(driver_adapter, "ui_knowledge", None) or _UI_KNOWLEDGE

    def _emit_event(payload: dict[str, Any]) -> None:
        log_player_event(session_id, payload, sessions_dir=sessions_dir_override)

    auto_saver = AutoSaveManager(
        session_id=session_id,
        sessions_dir=sessions_dir_override,
        create_named_save=not dry_run and driver_adapter is None,
        max_periodic_saves=20,
    )
    npc_tracker = NpcInteractionTracker(session_id=session_id, sessions_dir=sessions_dir_override)
    exploration_tracker = (
        getattr(driver_adapter, "exploration_tracker", None)
        or ExplorationTracker(session_id=session_id, sessions_dir=sessions_dir_override)
    )

    use_live_driver = (not dry_run) and (driver_adapter is None)
    driver_mod: Any = None
    remote_url: str | None = None
    if use_live_driver:
        import kotor2_driver as driver_mod  # type: ignore[no-redef]

        remote_url = driver_mod.resolve_remote_url("auto")
        if next_seq == 1:
            try:
                driver_mod.mark_all_logs()
            except Exception:
                pass

    action_history: list[dict[str, Any]] = []
    action_labels: list[str] = []
    nav_failure = None
    pending_combat_chunks: list[str] = []
    pending_feedback_chunks: list[str] = []
    llm_error_count = 0
    action_error_count = 0
    missing_window_streak = 0
    obs_failed_steps = 0
    unknown_screen_escalations = 0
    chargen_attempted = False
    dialogue_attempted = False
    levelup_attempted = False
    pending_levelup = False
    expected_module: str | None = None
    prev_img: Any = None
    last_gs: dict[str, Any] = {}
    last_ui_mode = "HUD_INGAME"
    last_shot_path = ""
    prefetched_obs: dict[str, Any] | None = None

    # Suivi de progression sous directive Resolveur (ne JAMAIS valider sur simple expiration du TTL)
    directive_baseline: dict[str, Any] | None = None
    directive_actions_succeeded = 0
    directive_action_errors = 0
    directive_progression_note = ""

    # Separation stricte arrivee / interaction tentee / resultat confirme (P1 #4)
    arrived_poi: dict[str, Any] | None = None
    pending_interaction_poi: dict[str, Any] | None = None
    pending_interaction_module = ""
    pending_interaction_gui_panels = 0

    def _stopped_report(step_idx: int, reason_detail: str = "") -> HandoffReport:
        _emit_event(
            {"hop": next_seq, "type": "stop", "step": step_idx, **({"detail": reason_detail} if reason_detail else {})},
        )
        return HandoffReport(
            session_id=session_id,
            seq=next_seq,
            from_nest="Joueur",
            to_nest="Organisateur",
            status="STOPPED_BY_USER",
            reason=reason_detail or "Arrêt propre demandé par l'utilisateur (STOPPED_BY_USER).",
            summary_md="Session arrêtée proprement à la demande de l'utilisateur (`STOPPED_BY_USER`).",
            game_state=last_gs,
        )

    def _confirm_pending_interaction(
        cur_gs: dict[str, Any],
        cur_ui_mode: str,
        fb_text: str,
    ) -> None:
        """Valide mark_looted ou mark_spoken uniquement lorsque l'etat relu confirme l'interaction."""
        nonlocal pending_interaction_poi
        if pending_interaction_poi is None:
            return
        poi = pending_interaction_poi
        mod = pending_interaction_module or str(cur_gs.get("module") or "").strip().lower()
        p_kind = str(poi.get("kind") or "").strip().lower()
        fb_low_local = (fb_text or "").lower()
        lock_state = classify_lock_feedback(fb_text)

        if lock_state == "locked" and mod:
            exploration_tracker.mark_locked(mod, poi=poi)
            pending_interaction_poi = None
            return
        if lock_state == "unlocked" and mod:
            exploration_tracker.unmark_locked(mod, poi=poi)
            pending_interaction_poi = None
            return

        if p_kind == "npc":
            if _is_dialogue_active(cur_gs, cur_ui_mode) and mod:
                exploration_tracker.mark_spoken(mod, poi=poi)
                npc_id = str(poi.get("tag") or poi.get("resref") or poi.get("name") or "")
                if npc_id:
                    npc_tracker.mark_spoken(mod, npc_id, poi=poi)
            pending_interaction_poi = None
            return

        if p_kind == "workbench":
            # Service reutilisable (etabli / laboratoire) : ne jamais l'exclure comme "vide"
            pending_interaction_poi = None
            return

        if p_kind == "container":
            loot_msg = any(kw in fb_low_local for kw in _LOOT_CONFIRM_KEYWORDS)
            if loot_msg and mod:
                exploration_tracker.mark_looted(mod, poi=poi)
            pending_interaction_poi = None

    def _evaluate_directive_progression(
        cur_gs: dict[str, Any],
        cur_ui_mode: str,
        fb_text: str,
    ) -> None:
        """Verifie si un resultat concret de progression a ete observe depuis la reception de la directive."""
        nonlocal directive_progression_note
        if (
            not has_resolveur_directive
            or outcome_reported
            or directive_baseline is None
            or directive_actions_succeeded <= 0
            or directive_action_errors > 0
            or action_error_count > 0
        ):
            return
        cur_mod = str(cur_gs.get("module") or "").strip().lower()
        base_mod = str(directive_baseline.get("module") or "")
        if base_mod and cur_mod and cur_mod != "dry_run" and cur_mod != base_mod:
            directive_progression_note = f"changement de module observe ({base_mod} -> {cur_mod})"
        elif not directive_baseline.get("dlg_active") and _is_dialogue_active(cur_gs, cur_ui_mode):
            directive_progression_note = "ouverture de dialogue observee"
        elif (
            directive_baseline.get("ui_mode") not in ("", "HUD_INGAME")
            and (cur_ui_mode or "").strip().upper() == "HUD_INGAME"
            and (cur_gs.get("ingame") is True or cur_gs.get("in_game") is True)
        ):
            directive_progression_note = f"sortie d'ecran {directive_baseline.get('ui_mode')} vers HUD_INGAME"
        elif any(kw in (fb_text or "").lower() for kw in _PROGRESS_FEEDBACK_KEYWORDS):
            directive_progression_note = "avancement journal/XP/interaction observe"
        elif (
            directive_baseline.get("pos") is not None
            and cur_gs.get("x") is not None
            and cur_gs.get("y") is not None
        ):
            bx, by = directive_baseline["pos"]
            moved = math.hypot(float(cur_gs["x"]) - bx, float(cur_gs["y"]) - by)
            if moved >= DIRECTIVE_UNBLOCK_DIST_M:
                directive_progression_note = f"deblocage spatial observe ({moved:.2f} m)"

        if directive_progression_note:
            _report_directive_outcome(True, note=directive_progression_note)

    def _peek_fresh_post_action_state() -> tuple[dict[str, Any], str, str] | None:
        """Relit l'etat immediatement apres une action si le pilote ou l'adaptateur expose un accesseur d'etat."""
        if use_live_driver:
            gs_now = driver_mod.read_game_state()
            diffs_now = driver_mod.diff_all_logs(advance=True)
            c_now = str(diffs_now.get("combat_log", "") or "").strip()
            f_now = str(diffs_now.get("feedback_log", "") or "").strip()
            if c_now:
                pending_combat_chunks.append(c_now)
            if f_now:
                pending_feedback_chunks.append(f_now)
            img_now = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
            if img_now is None:
                raise RuntimeError("Capture absente entre deux actions")
            mode_now = driver_mod.detect_ui_mode(gs_now, img_now)
            if callable(locate_popup_fn):
                gs_now["_popup_ok"] = locate_popup_fn(img_now) is not None
            return gs_now, mode_now, f_now
        if driver_adapter is not None:
            for getter_name in ("get_state", "read_state"):
                getter = getattr(driver_adapter, getter_name, None)
                if callable(getter):
                    raw_st = getter() or {}
                    if isinstance(raw_st, dict) and ("game_state" in raw_st or "gs" in raw_st or "ui_mode" in raw_st):
                        gs_now = dict(raw_st.get("game_state") or raw_st.get("gs") or {})
                        mode_now = str(raw_st.get("ui_mode") or last_ui_mode)
                        fb_now = str(raw_st.get("feedback_log_diff") or raw_st.get("feedback_lines") or "")
                        return gs_now, mode_now, fb_now
                    if isinstance(raw_st, dict):
                        mode_now = "DIALOGUE_OR_CUTSCENE" if raw_st.get("dlg_active") else last_ui_mode
                        return dict(raw_st), mode_now, ""
        return None

    def _build_stuck_escalation(
        stuck: dict[str, str],
        step_idx: int,
        *,
        img_for_check: Any = None,
        screen_known_val: bool | None = None,
    ) -> HandoffReport:
        nonlocal unknown_screen_escalations, last_shot_path, last_gs
        inc_id, parent_inc = _new_incident_id(input_report, session_id, next_seq)

        if has_resolveur_directive and not outcome_reported:
            if (
                stuck["trigger"] in ("MODULE_CHANGED", "DIALOGUE_DETECTED")
                and directive_actions_succeeded > 0
                and directive_action_errors == 0
                and action_error_count == 0
            ):
                _report_directive_outcome(True, note=stuck["reason"])
            elif step_idx > 1 or directive_action_errors > 0 or stuck["trigger"] in ("PARTY_WIPED", "CONSECUTIVE_ERRORS"):
                _report_directive_outcome(False, note=stuck["reason"])

        if stuck["trigger"] == "VISUAL_STAGNATION" and img_for_check is not None:
            try:
                matched_entry, _d = ui_knowledge_inst.match(img_for_check)
                if matched_entry is not None:
                    ui_knowledge_inst.record_failure(matched_entry["id"], reason=stuck["reason"])
            except Exception:
                pass

        to_nest = "Resolveur"
        question = ""
        if stuck["trigger"] == "UNKNOWN_SCREEN":
            sondeur_count = max(unknown_screen_escalations, _count_session_sondeur_turns(session_id))
            unknown_screen_escalations = sondeur_count + 1
            if sondeur_count < MAX_SONDEUR_ESCALATIONS_PER_TURN:
                to_nest = "Sondeur"
                question = stuck["reason"]
        _emit_event(
            {
                "hop": next_seq,
                "type": "stuck",
                "step": step_idx,
                "trigger": stuck["trigger"],
                "to_nest": to_nest,
                "ui_mode": last_ui_mode,
                "screen_known": screen_known_val,
                "action_error_count": action_error_count,
                "llm_error_count": llm_error_count,
            },
        )
        reloaded_after_wipe = False
        if stuck["trigger"] == "PARTY_WIPED":
            if driver_adapter is not None and hasattr(driver_adapter, "execute"):
                try:
                    ad_res = driver_adapter.execute("macro", {"name": "load_first_save", "from_ingame": True, "from_game_over": True})
                    reloaded_after_wipe = not (isinstance(ad_res, dict) and ad_res.get("ok") is False)
                except Exception:
                    pass
            elif use_live_driver:
                try:
                    reload_res = driver_mod.run_ui_macro(
                        "load_first_save",
                        args={"from_ingame": True, "from_game_over": True},
                        remote_url=remote_url,
                    )
                    last_gs = driver_mod.read_game_state()
                    reloaded_after_wipe = bool(isinstance(reload_res, dict) and reload_res.get("ok"))
                except Exception:
                    pass
            if reloaded_after_wipe:
                auto_saver.mark_save_loaded("party_wiped_reload")
                campaign.reset_after_load()

        if use_live_driver:
            last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
        elif driver_adapter is not None and hasattr(driver_adapter, "pause_safe"):
            try:
                driver_adapter.pause_safe()
            except Exception:
                pass
        wipe_note = " (dernière sauvegarde rechargée automatiquement)" if reloaded_after_wipe else ""
        return HandoffReport(
            session_id=session_id,
            seq=next_seq,
            from_nest="Joueur",
            to_nest=to_nest,
            incident_id=inc_id,
            status="ESCALATE",
            reason=stuck["reason"] + wipe_note,
            question=question,
            screenshot_path=last_shot_path,
            game_state=last_gs,
            data={
                **({"parent_incident_id": parent_inc} if parent_inc else {}),
                **({"reloaded_after_wipe": True, "reset_plan": True} if reloaded_after_wipe else {}),
                "ui_mode": last_ui_mode,
                "screen_known": screen_known_val,
                "suggested_nest": stuck.get("suggested_nest"),
                "action_error_count": action_error_count,
                "llm_error_count": llm_error_count,
                "campaign_brief": campaign.brief(),
            },
            summary_md=(
                f"Déclencheur `{stuck['trigger']}` (sévérité={stuck['severity']}, "
                f"suggestion={stuck['suggested_nest']}) : {stuck['reason']}{wipe_note}"
            ),
        )

    eff_max_steps = max(1, int(max_steps))
    last_auto_dismiss_step = -99
    for step_idx in range(1, eff_max_steps + 1):
        if STOP_REQUEST_PATH.is_file():
            return _stopped_report(step_idx)
        if use_live_driver and campaign.data.get("pending"):
            # Laisser passer un cycle de télémétrie après une commande instantanée.
            if not driver_mod.interruptible_sleep(0.25):
                return _stopped_report(step_idx)

        # 1. Observer l'état courant
        img: Any = None
        screen_diff_pct: float | None = None
        combat_diff = ""
        feedback_diff = ""

        if driver_adapter is not None and hasattr(driver_adapter, "observe"):
            if prefetched_obs is not None:
                obs = prefetched_obs
                prefetched_obs = None
            else:
                obs = driver_adapter.observe() or {}
            last_gs = dict(obs.get("game_state") or obs.get("gs") or {})
            combat_diff = str(obs.get("combat_log_diff") or obs.get("combat_lines") or "")
            feedback_diff = str(obs.get("feedback_log_diff") or obs.get("feedback_lines") or "")
            screen_diff_pct = obs.get("screen_diff_pct")
            last_ui_mode = str(obs.get("ui_mode") or "HUD_INGAME")
            last_shot_path = str(obs.get("screenshot_path") or last_shot_path)
            img = obs.get("image")
        elif use_live_driver:
            last_gs = driver_mod.read_game_state()
            diffs = driver_mod.diff_all_logs(advance=True)
            c_live = str(diffs.get("combat_log", "") or "").strip()
            f_live = str(diffs.get("feedback_log", "") or "").strip()
            if c_live:
                pending_combat_chunks.append(c_live)
            if f_live:
                pending_feedback_chunks.append(f_live)
            combat_diff = "\n".join(pending_combat_chunks)
            feedback_diff = "\n".join(pending_feedback_chunks)
            pending_combat_chunks.clear()
            pending_feedback_chunks.clear()
            capture_missing_win = False
            capture_err_msg = ""
            try:
                img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                if prev_img is not None:
                    screen_diff_pct = driver_mod.compute_screen_diff_pct(prev_img, img, center_only=True)
                prev_img = img
            except Exception as cap_exc:
                img = None
                capture_err_msg = str(cap_exc)
                http_code = getattr(getattr(cap_exc, "response", None), "status_code", None)
                if http_code == 404 or "404" in capture_err_msg or "introuvable" in capture_err_msg.lower():
                    capture_missing_win = True
            if capture_missing_win and not last_gs.get("fresh"):
                missing_window_streak += 1
                obs_failed_steps += 1
                _emit_event(
                    {
                        "hop": next_seq,
                        "type": "game_window_missing",
                        "step": step_idx,
                        "streak": missing_window_streak,
                        "error": capture_err_msg,
                    },
                )
                if missing_window_streak >= 2:
                    return HandoffReport(
                        session_id=session_id,
                        seq=next_seq,
                        from_nest="Joueur",
                        to_nest="Organisateur",
                        status="GAME_NOT_RUNNING",
                        reason="Fenêtre KotOR 2 introuvable (jeu fermé ou crashé).",
                        summary_md=f"Arrêt propre : fenêtre KotOR 2 introuvable à {missing_window_streak} observations consécutives ({capture_err_msg}).",
                        game_state=last_gs,
                    )
                if hasattr(driver_mod, "interruptible_sleep"):
                    if not driver_mod.interruptible_sleep(1.5):
                        return _stopped_report(step_idx)
                else:
                    time.sleep(1.5)
                continue
            missing_window_streak = 0
            last_ui_mode = driver_mod.detect_ui_mode(last_gs, img)
            locate_popup_fn = getattr(driver_mod, "locate_popup_ok_1024", None)
            popup_btn = locate_popup_fn(img) if (callable(locate_popup_fn) and img is not None) else None
            # Fermeture 0-LLM immediate des notifications/tutoriels centres a bouton unique [ OK ] en jeu
            # (ex. QUETES EN COURS + NOUVELLE ENTREE DANS LE JOURNAL empilees au debut de 001ebo).
            menu_buttons = ((last_gs.get("menu") or {}).get("buttons") or {}) if isinstance(last_gs.get("menu"), dict) else {}
            cancel_enabled = bool((menu_buttons.get("BTN_CANCEL") or {}).get("enabled"))
            if (
                popup_btn is not None
                and last_gs.get("ingame") is True
                and not last_gs.get("dlg_active")
                and last_ui_mode in ("HUD_INGAME", "MODAL_GUI")
                and not cancel_enabled
                and step_idx > last_auto_dismiss_step + 1
                and not STOP_REQUEST_PATH.is_file()
            ):
                last_auto_dismiss_step = step_idx
                try:
                    dm_res = driver_mod.run_ui_macro(
                        "dismiss_popup",
                        args={"image": img},
                        remote_url=remote_url,
                    )
                    if _classify_action_outcome("macro", {"name": "dismiss_popup"}, dm_res)["kind"] == "stopped":
                        return _stopped_report(step_idx)
                    _emit_event(
                        {
                            "hop": next_seq,
                            "type": "auto_dismiss_popup",
                            "step": step_idx,
                            "coords_1024": (dm_res or {}).get("coords_1024") if isinstance(dm_res, dict) else [list(popup_btn)],
                            "dismissed_count": (dm_res or {}).get("dismissed_count", 1) if isinstance(dm_res, dict) else 1,
                        },
                    )
                    action_labels.append("macro(dismiss_popup:auto)")
                    last_gs = driver_mod.read_game_state()
                    img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                    if prev_img is not None and img is not None:
                        screen_diff_pct = driver_mod.compute_screen_diff_pct(prev_img, img, center_only=True)
                    prev_img = img
                    last_ui_mode = driver_mod.detect_ui_mode(last_gs, img)
                    popup_btn = locate_popup_fn(img) if (callable(locate_popup_fn) and img is not None) else None
                except Exception as dm_exc:
                    if STOP_REQUEST_PATH.is_file() or type(dm_exc).__name__ == "StoppedByUser":
                        return _stopped_report(step_idx)
            if img is not None and callable(locate_popup_fn):
                last_gs["_popup_ok"] = popup_btn is not None
        else:
            last_gs = {"available": True, "fresh": True, "module": "dry_run", "paused": True, "combat": False}
            last_ui_mode = "HUD_INGAME"

        verdict = campaign.observe(last_gs, last_ui_mode, feedback_diff)
        if verdict:
            _emit_event({"hop": next_seq, "type": "effect", "step": step_idx, **verdict})
        if continuous and campaign.data.get("review") and last_gs.get("fresh"):
            # Une transition sera réévaluée par le Joueur une fois le HUD stabilisé.
            expected_module = last_gs.get("module") or expected_module
        if expected_module is None and last_gs.get("module"):
            expected_module = str(last_gs["module"])

        if has_resolveur_directive and directive_baseline is None:
            init_pos = (
                (float(last_gs["x"]), float(last_gs["y"]))
                if last_gs.get("x") is not None and last_gs.get("y") is not None
                else None
            )
            directive_baseline = {
                "module": str(last_gs.get("module") or "").strip().lower(),
                "pos": init_pos,
                "dlg_active": _is_dialogue_active(last_gs, last_ui_mode),
                "ui_mode": (last_ui_mode or "").strip().upper(),
            }

        # Confirmation differee d'interaction (butin / dialogue PNJ) et de progression directive
        _confirm_pending_interaction(last_gs, last_ui_mode, feedback_diff)
        _evaluate_directive_progression(last_gs, last_ui_mode, feedback_diff)

        # 1b. Sauvegarde automatique reguliere (changement de lieu hors chargement de save + periodique)
        def _do_auto_save() -> dict[str, Any]:
            if driver_adapter is not None and hasattr(driver_adapter, "execute"):
                res = driver_adapter.execute("macro", {"name": "quicksave"})
                return res if isinstance(res, dict) else {"ok": True}
            if use_live_driver:
                return driver_mod.run_ui_macro("quicksave", remote_url=remote_url)
            return {"ok": True, "dry_run": True}

        auto_save_res = auto_saver.observe_and_maybe_save(
            last_gs,
            last_ui_mode,
            save_callback=_do_auto_save,
        )
        if auto_save_res and _classify_action_outcome(
            "macro", {"name": "quicksave"}, auto_save_res.get("callback_result")
        )["kind"] == "stopped":
            return _stopped_report(step_idx)
        if auto_save_res and auto_save_res.get("ok"):
            action_labels.append(f"auto_save({auto_save_res.get('reason', '')})")
            if use_live_driver and auto_save_res.get("savenfo_patched") and auto_save_res.get("save_dir"):
                try:
                    tools = load_nest_module("Dialogues-Quetes", "content/tools.py")
                    journal = tools.inspect_active_quests(save_name=auto_save_res["save_dir"])
                    if journal.get("ok"):
                        campaign.quests(journal["quests"])
                    else:
                        _emit_event({"hop": next_seq, "type": "quest_read_error", "error": journal.get("error")})
                except Exception as exc:
                    _emit_event({"hop": next_seq, "type": "quest_read_error", "error": str(exc)})

        poi = None
        if objective is not None:
            review = campaign.data.get("review", "")
            if not objective:
                event = ("PLAN_REQUIRED", "Première observation. Choisir le prochain objectif.")
            else:
                marker = ""
                if last_ui_mode == "TERMINAL":
                    marker = "terminal"
                elif objective["kind"] == "COMBATTRE" and last_gs.get("combat") and last_gs.get("fresh"):
                    marker = "combat"
                if marker and marker not in campaign.data.get("gestures", []):
                    campaign.data.setdefault("gestures", []).append(marker)
                    campaign.save()
                if last_ui_mode == "HUD_INGAME" and objectives.controlled(last_gs):
                    area = (_get_cached_area_map(last_gs["module"]) if use_live_driver
                            else getattr(driver_adapter, "area", None))
                    poi = objectives.exact_poi(objective, last_gs, area)
                event = objectives.assess(objective, baseline or {}, last_gs, last_ui_mode, poi,
                                          review, campaign.data.get("gestures", []))
            if event:
                status, reason = event
                verified = status == "OBJECTIVE_REACHED"
                if verified:
                    _report_directive_outcome(True, note=reason)
                if use_live_driver:
                    last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
                data = {"verified": verified, "ui_mode": last_ui_mode, "review": review,
                        "feedback": feedback_diff.strip()[-360:],
                        "map": _build_sector_map_brief(last_gs, exploration_tracker)[:1050] if use_live_driver else ""}
                return HandoffReport(session_id=session_id, seq=next_seq, from_nest="Joueur", to_nest="Resolveur",
                                     status=status, reason=reason, summary_md=reason, screenshot_path=last_shot_path,
                                     game_state=last_gs, data=data)

        # 1c. Detection PNJ non hostile proche non encore interroge (en mode exploration hors combat et sans directive specialiste)
        if (
            use_live_driver
            and objective is None
            and not has_specialist_directive
            and not STOP_REQUEST_PATH.is_file()
            and last_ui_mode == "HUD_INGAME"
            and not last_gs.get("combat")
            and last_gs.get("leader_valid")
            and last_gs.get("x") is not None
            and last_gs.get("y") is not None
        ):
            try:
                cur_mod = str(last_gs.get("module") or "").strip().lower()
                amap = _get_cached_area_map(cur_mod)
                if amap is not None:
                    party_names = {
                        str(m.get("name") or "").strip().lower()
                        for m in (last_gs.get("party_members") or [])
                        if isinstance(m, dict) and m.get("name")
                    }
                    unspoken_pois = [
                        p
                        for p in amap.pois
                        if isinstance(p, dict) and not exploration_tracker.is_spoken(cur_mod, poi=p)
                    ]
                    nearby_npc = npc_tracker.find_nearby_unspoken_npc(
                        unspoken_pois,
                        cur_mod,
                        float(last_gs["x"]),
                        float(last_gs["y"]),
                        max_dist=6.0,
                        party_names=party_names,
                        require_conversation=True,
                    )
                    if nearby_npc:
                        npc_id = str(nearby_npc.get("tag") or nearby_npc.get("resref") or nearby_npc.get("name") or "")
                        nav_npc = driver_mod.navigate_to(
                            x=nearby_npc["x"],
                            y=nearby_npc["y"],
                            stop_dist=2.2,
                            max_seconds=8.0,
                            remote_url=remote_url,
                        )
                        if isinstance(nav_npc, dict) and nav_npc.get("stopped"):
                            return _stopped_report(step_idx)
                        if isinstance(nav_npc, dict) and nav_npc.get("ok") and nav_npc.get("stop_reason") == "ARRIVED":
                            driver_mod.do_press("e", hold=0.08, remote_url=remote_url)
                            time.sleep(0.15)
                            driver_mod.do_press("r", hold=0.08, remote_url=remote_url)
                            time.sleep(0.6)
                        # Relire l'etat moteur AVANT de marquer le PNJ comme aborde (P1 #4) !
                        last_gs = driver_mod.read_game_state()
                        try:
                            img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                            prev_img = img
                        except Exception:
                            img = None
                        last_ui_mode = driver_mod.detect_ui_mode(last_gs, img)
                        if _is_dialogue_active(last_gs, last_ui_mode):
                            npc_tracker.mark_spoken(cur_mod, npc_id, poi=nearby_npc)
                            exploration_tracker.mark_spoken(cur_mod, poi=nearby_npc)
                            action_labels.append(f"talk_npc({npc_id}:DIALOGUE_OPENED)")
                        else:
                            action_labels.append(f"talk_npc_attempt({npc_id}:NO_DIALOGUE)")
            except Exception:
                pass

        # 1d. Pilotage direct des dialogues, chargen et montees de niveau en live
        panel = (last_gs.get("menu") or {}).get("screen_id")
        level_panel = panel in ("leveluppnl_p", "pwrlvlup_p") or (
            panel in ("abchrgen_p", "skchrgen_p", "ftchrgen_p") and last_gs.get("ingame") is True
        )
        if (
            use_live_driver
            and last_ui_mode == "CHARGEN"
            and not level_panel
            and not has_specialist_directive
            and not chargen_attempted
            and expected_module is None
        ):
            chargen_attempted = True
            try:
                cg_mod = load_nest_module("Joueur", "content/chargen_controller.py")
                cg_res = cg_mod.CharacterCreationController(backend, max_steps=0, dry_run=False).run()
                action_labels.append(f"chargen({cg_res.get('status', '')})")
                if cg_res.get("status") == "STOPPED_BY_USER":
                    return _stopped_report(step_idx)
                last_gs = driver_mod.read_game_state()
                try:
                    img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                    prev_img = img
                except Exception:
                    img = None
                last_ui_mode = driver_mod.detect_ui_mode(last_gs, img)
                if cg_res.get("ok") and last_ui_mode != "CHARGEN":
                    continue
                if last_ui_mode == "CHARGEN":
                    inc_id, parent_inc = _new_incident_id(input_report, session_id, next_seq)
                    last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
                    return HandoffReport(
                        session_id=session_id,
                        seq=next_seq,
                        from_nest="Joueur",
                        to_nest="Resolveur",
                        incident_id=inc_id,
                        status="ESCALATE",
                        reason=f"Creation de personnage non terminee ({cg_res.get('status', 'ECHEC')}).",
                        screenshot_path=last_shot_path,
                        game_state=last_gs,
                        data={
                            **({"parent_incident_id": parent_inc} if parent_inc else {}),
                            "ui_mode": last_ui_mode,
                        },
                        summary_md=f"CharacterCreationController arrete avec statut `{cg_res.get('status')}`.",
                    )
            except Exception:
                pass

        if (use_live_driver and not level_panel and _is_dialogue_active(last_gs, last_ui_mode)
                and (objective or not has_specialist_directive) and not dialogue_attempted):
            try:
                dlg_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
                dlg_ctrl = dlg_mod.DialogueController(
                    backend,
                    max_turns=12,
                    dry_run=False,
                    save_name="latest",
                    module_hint=str(last_gs.get("module") or ""),
                    escalate_terminals=True,
                    objective=(goal + " " + directive).strip() if objective else "",
                )
                dlg_res = dlg_ctrl.run()
                action_labels.append(f"dialogue({dlg_res.get('turns', 0)}t:{dlg_res.get('status', '')})")
                if dlg_res.get("status") == "STOPPED_BY_USER":
                    return _stopped_report(step_idx)
                last_gs = driver_mod.read_game_state()
                if dlg_res.get("status") == "TERMINAL_OR_PUZZLE_DETECTED":
                    inc_id, parent_inc = _new_incident_id(input_report, session_id, next_seq)
                    last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
                    return HandoffReport(
                        session_id=session_id,
                        seq=next_seq,
                        from_nest="Joueur",
                        to_nest="Resolveur",
                        incident_id=inc_id,
                        status="ESCALATE",
                        reason="Terminal informatique ou énigme détecté via la télémétrie du dialogue.",
                        screenshot_path=last_shot_path,
                        game_state=last_gs,
                        data={"parent_incident_id": parent_inc} if parent_inc else {},
                        summary_md="Terminal/énigme actif (`dlg_active=1`, texte et options transmis en texte pur dans `game_state`). Suggestion : `Enigmes`.",
                    )
                try:
                    img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                    prev_img = img
                except Exception:
                    img = None
                last_ui_mode = driver_mod.detect_ui_mode(last_gs, img)
                if dlg_res.get("status") in ("DIALOGUE_ENDED", "DONE") and not _is_dialogue_active(last_gs, last_ui_mode):
                    continue
                dialogue_attempted = True
            except Exception:
                dialogue_attempted = True

        fb_low = feedback_diff.lower()
        fb_lock_state = classify_lock_feedback(feedback_diff)
        # Memoriser ou retirer par instance (`poi_key`) toute porte/coffre verrouille/deverrouille proche signale dans feedback_log
        if (
            fb_lock_state in ("locked", "unlocked")
            and last_gs.get("module")
            and last_gs.get("x") is not None
            and last_gs.get("y") is not None
        ):
            try:
                cur_m = str(last_gs.get("module") or "").strip().lower()
                amap_lk = _get_cached_area_map(cur_m) if use_live_driver else None
                if amap_lk is not None:
                    px, py = float(last_gs["x"]), float(last_gs["y"])
                    nearby_lk: list[tuple[float, dict[str, Any]]] = []
                    for p in amap_lk.pois:
                        if not isinstance(p, dict) or p.get("kind") not in ("door", "container"):
                            continue
                        d = math.hypot(float(p.get("x", 0.0)) - px, float(p.get("y", 0.0)) - py)
                        if d < 4.5:
                            nearby_lk.append((d, p))
                    nearby_lk.sort(key=lambda item: item[0])
                    # Ne pas deviner si deux objets sont quasi-equidistants (ambiguite)
                    if nearby_lk and (len(nearby_lk) == 1 or (nearby_lk[1][0] - nearby_lk[0][0]) >= 0.8):
                        nearest_lk = nearby_lk[0][1]
                        if fb_lock_state == "locked":
                            exploration_tracker.mark_locked(cur_m, poi=nearest_lk)
                        else:
                            exploration_tracker.unmark_locked(cur_m, poi=nearest_lk)
            except Exception:
                pass

        if any(k in fb_low for k in ("niveau sup", "nouveau niveau", "level up", "montée de niveau", "montee de niveau")):
            pending_levelup = True

        if (
            use_live_driver
            and not last_gs.get("combat")
            and not has_specialist_directive
            and not levelup_attempted
            and (
                level_panel or (last_ui_mode == "MODAL_GUI" and any(k in fb_low for k in ("niveau", "level")))
                or (pending_levelup and last_ui_mode in ("HUD_INGAME", "MODAL_GUI"))
            )
        ):
            levelup_attempted = True
            pending_levelup = False
            try:
                if last_ui_mode == "HUD_INGAME" and not level_panel:
                    driver_mod.do_press("c", hold=0.08, remote_url=remote_url)
                    time.sleep(0.6)
                lu_res = LevelUpController(backend, dry_run=False).run()
                _emit_event({"type": "levelup", "step": step_idx, "status": lu_res.get("status"),
                             "level": (lu_res.get("plan") or {}).get("current_level"),
                             "level_submitted": lu_res.get("level_submitted"),
                             "choices": lu_res.get("choices"), "menu_checks": lu_res.get("menu_checks")})
                action_labels.append(f"levelup({lu_res.get('status', '')})")
                if lu_res.get("status") == "STOPPED_BY_USER":
                    return _stopped_report(step_idx)
                last_gs = driver_mod.read_game_state()
                try:
                    img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                    prev_img = img
                except Exception:
                    img = None
                last_ui_mode = driver_mod.detect_ui_mode(last_gs, img)
                if lu_res.get("ok") and last_ui_mode == "HUD_INGAME":
                    continue
            except Exception as exc:
                _emit_event({"type": "levelup_error", "step": step_idx, "error": str(exc)})

        # 2. Vérifier StuckDetector avant d'appeler le modèle
        if STOP_REQUEST_PATH.is_file():
            return _stopped_report(step_idx)
        grace_active = grace_steps_remaining > 0
        ui_brief = _ui_knowledge_brief(img, ui_knowledge_inst) if last_ui_mode != "HUD_INGAME" else ""
        screen_known = bool(ui_brief) if (img is not None and last_ui_mode != "HUD_INGAME") else None
        if verdict and campaign.data["failures"] >= 2:
            campaign.data["failures"] = 0
            campaign.save()
            return _build_stuck_escalation(
                {"trigger": "EFFECT_MISSED", "severity": "medium", "suggested_nest": "Resolveur",
                 "reason": f"Deux effets attendus absents sur des états frais. Dernier essai {verdict['action']} "
                           f"→ {verdict.get('expected_result')} [not_observed]"},
                step_idx, img_for_check=img, screen_known_val=screen_known)
        stuck = detector.evaluate(
            gs=last_gs,
            screen_diff_pct=screen_diff_pct,
            action_history=action_history,
            feedback_lines=feedback_diff,
            combat_lines=combat_diff,
            ui_mode=last_ui_mode,
            error_count=action_error_count,
            expected_module=expected_module,
            grace_active=grace_active,
            screen_known=screen_known,
            action_error_count=action_error_count,
            llm_error_count=llm_error_count,
        )
        if stuck is not None:
            return _build_stuck_escalation(
                stuck,
                step_idx,
                img_for_check=img,
                screen_known_val=screen_known,
            )

        # 3. P1 #6 : Mise en pause sûre avant un appel long au modèle (uniquement si HUD_INGAME contrôlable et pause permise)
        if _can_pause_hud_ingame(last_gs, last_ui_mode):
            if use_live_driver:
                paused_ok = False
                try:
                    if hasattr(driver_mod, "_set_pause") and last_gs.get("tick") is not None:
                        last_gs = driver_mod._set_pause(last_gs, True, "scan", remote_url)
                        paused_ok = bool(last_gs.get("paused"))
                    else:
                        driver_mod.do_press("space", hold=0.08, remote_url=remote_url)
                        time.sleep(0.1)
                        last_gs = driver_mod.read_game_state()
                        paused_ok = bool(last_gs.get("paused"))
                    if paused_ok:
                        # Aligner l'image et le relevé envoyés au modèle après la pause du pilote.
                        img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                        if img is None:
                            raise RuntimeError("Capture absente après la pause")
                        prev_img = img
                        last_ui_mode = driver_mod.detect_ui_mode(last_gs, img)
                        if callable(locate_popup_fn):
                            last_gs["_popup_ok"] = locate_popup_fn(img) is not None
                        paused_ok = _manual_pause(last_gs, last_ui_mode)
                except Exception as exc:
                    if (STOP_REQUEST_PATH.is_file() or type(exc).__name__ == "StoppedByUser"
                            or getattr(getattr(exc, "response", None), "status_code", None) == 423):
                        return _stopped_report(step_idx)
                    paused_ok = False
                _emit_event(
                    {"hop": next_seq, "type": "pre_llm_pause", "step": step_idx, "paused_confirmed": paused_ok},
                )
                if not paused_ok:
                    # Ne pas tuer la campagne sur un echec transitoire (ex. dialogue/cinematique au meme instant) :
                    # relire l'etat et reobserver au pas suivant (escalade Resolveur si echec repete).
                    try:
                        recheck_gs = driver_mod.read_game_state()
                        recheck_mode = driver_mod.detect_ui_mode(recheck_gs, None)
                    except Exception:
                        recheck_gs = last_gs
                        recheck_mode = last_ui_mode
                    if _can_pause_hud_ingame(recheck_gs, recheck_mode):
                        action_error_count += 1
                    continue
            elif driver_adapter is not None and hasattr(driver_adapter, "pause_before_llm"):
                try:
                    p_res = driver_adapter.pause_before_llm()
                    if isinstance(p_res, dict) and p_res:
                        last_gs = dict(p_res.get("game_state") or p_res)
                except Exception:
                    pass

        pre_llm_invariants = _decision_invariants(last_gs, last_ui_mode)

        # 3b. Séparer capture locale de sécurité et envoi de l’image au modèle.
        map_brief = (
            _build_sector_map_brief(last_gs, exploration_tracker=exploration_tracker)
            if use_live_driver
            else (exploration_tracker.format_prompt_brief(str(last_gs.get("module") or "")) if last_gs.get("module") else "")
        )
        fast_text_mode = perception.text_ready(
            last_gs, last_ui_mode, step_idx, combat_diff=combat_diff,
            uncertain=bool(action_error_count or llm_error_count or directive
                           or (verdict and verdict["result"] != "observed")
                           or (screen_diff_pct is not None and screen_diff_pct < 0.9)),
        )
        user_prompt = _build_user_prompt(
            goal=goal,
            directive=directive,
            step_idx=step_idx,
            max_steps=max_steps,
            ui_mode=last_ui_mode,
            gs=last_gs,
            combat_diff=combat_diff,
            feedback_diff=feedback_diff,
            recent_actions=action_labels,
            map_brief=map_brief,
            ui_knowledge=ui_brief,
            screen_diff_pct=screen_diff_pct,
        )
        if objective:
            user_prompt += "\nEFFETS DE CET OBJECTIF\n" + campaign.local_brief()
        else:
            user_prompt += "\nMÉMOIRE DE CAMPAGNE\n" + campaign.brief()
        review_event = campaign.data.get("review") if (
            continuous and not objective and not directive and last_ui_mode == "HUD_INGAME"
            and last_gs.get("fresh") and not last_gs.get("combat") and not last_gs.get("dlg_active")
        ) else None
        if review_event:
            fast_text_mode = False
            user_prompt += ("\nRÉÉVALUATION DU PLAN après " + review_event +
                            ". Reconsidère le sous-objectif et renseigne subgoal, hypothesis et intent avant d’agir.")
        menu_sent = bool(perception.menu_brief(last_gs, last_ui_mode))
        if not menu_sent and use_live_driver and last_ui_mode in ("MODAL_GUI", "CHARGEN"):
            user_prompt += "\n" + perception.ocr_hint(img)
        if fast_text_mode:
            user_prompt += "\nObservation texte. Demande need_vision si nécessaire."
        automatic = None
        if objective and not directive and not action_error_count and not campaign.data.get("pending"):
            automatic = objectives.pilot_action(objective, last_gs, last_ui_mode, poi,
                                                campaign.data.get("gestures", []))
        t_call = time.monotonic()
        try:
            if use_live_driver and not fast_text_mode and img is None:
                raise ValueError("Vision requise mais capture absente")
            decision = automatic or _call_backend_json(
                backend,
                system_prompt,
                user_prompt,
                image=None if fast_text_mode else img,
            )
            if not fast_text_mode and decision.get("need_vision") and not STOP_REQUEST_PATH.is_file():
                raise ValueError("Vision déjà sollicitée ou indisponible")
            wants_image = fast_text_mode and perception.needs_image(decision)
            wants_manual = decision.get("need_manual") is True and MANUAL_PATH.is_file()
            if (wants_image or wants_manual) and not STOP_REQUEST_PATH.is_file():
                if wants_image and img is None:
                    raise ValueError("Vision demandée mais capture absente")
                _emit_event({"hop": next_seq, "step": step_idx, "type": "context_requested",
                             "vision": wants_image, "manual": wants_manual, "profile": getattr(backend, "last_profile", {})})
                if wants_manual:
                    user_prompt += "\n" + MANUAL_PATH.read_text(encoding="utf-8")
                fast_text_mode = False
                decision = _call_backend_json(backend, system_prompt, user_prompt + "\nContexte complété. Décide.", img)
                if decision.get("need_vision") or decision.get("need_manual"):
                    raise ValueError("Demande de contexte répétée")
            # Une reponse JSON valide du modele remet UNIQUEMENT llm_error_count a 0, JAMAIS action_error_count !
            llm_error_count = 0
        except Exception as exc:
            llm_error_count += 1
            _emit_event(
                {
                    "hop": next_seq,
                    "type": "backend_error",
                    "step": step_idx,
                    "ui_mode": last_ui_mode,
                    "error": str(exc),
                    "llm_error_count": llm_error_count,
                    "action_error_count": action_error_count,
                },
            )
            if llm_error_count >= MAX_CONSECUTIVE_ERRORS:
                if has_resolveur_directive:
                    _report_directive_outcome(False, note=f"Erreurs backend consécutives : {exc}")
                inc_id, parent_inc = _new_incident_id(input_report, session_id, next_seq)
                if use_live_driver:
                    last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
                return HandoffReport(
                    session_id=session_id,
                    seq=next_seq,
                    from_nest="Joueur",
                    to_nest="Resolveur",
                    incident_id=inc_id,
                    status="ESCALATE",
                    reason=f"Erreurs backend consécutives : {exc}",
                    screenshot_path=last_shot_path,
                    game_state=last_gs,
                    data={
                        **({"parent_incident_id": parent_inc} if parent_inc else {}),
                        "llm_error_count": llm_error_count,
                        "action_error_count": action_error_count,
                    },
                    summary_md=f"Escalade suite à {llm_error_count} erreurs consécutives d'appel Mistral : {exc}",
                )
            continue

        raw_actions = decision.get("actions") or []
        if not isinstance(raw_actions, list):
            raw_actions = []

        _emit_event(
            {
                "hop": next_seq,
                "type": "decision",
                "step": step_idx,
                "ui_mode": last_ui_mode,
                "vision": not automatic and not fast_text_mode and img is not None,
                "objective_id": (objective or {}).get("id"),
                "pilot": automatic.get("gesture") if automatic else None,
                "menu_screen": (last_gs.get("menu") or {}).get("screen_id") if menu_sent else None,
                "menu_tick": last_gs.get("menu_tick") if menu_sent else None,
                "profile": {} if automatic else getattr(backend, "last_profile", {}),
                "intent": decision.get("intent"),
                "expected_result": decision.get("expected_result"),
                "backend_s": round(time.monotonic() - t_call, 1),
                "thought": decision.get("thought"),
                "actions": raw_actions,
                "game_state": {
                    k: last_gs.get(k)
                    for k in ("fresh", "ingame", "leader_valid", "module", "paused", "pause_mask",
                              "unpaused_samples", "combat", "dlg_active")
                },
            },
        )

        # 3c. P1 #6 : Revalidation de l'état moteur frais au retour de l'appel long au modèle
        if STOP_REQUEST_PATH.is_file():
            return _stopped_report(step_idx)

        post_gs = last_gs
        post_ui_mode = last_ui_mode
        post_img = img
        post_obs_from_adapter: dict[str, Any] | None = None

        if driver_adapter is not None:
            fresh_checked = False
            for getter_name in ("get_state", "read_state"):
                getter = getattr(driver_adapter, getter_name, None)
                if callable(getter):
                    raw_post = getter() or {}
                    if isinstance(raw_post, dict) and ("game_state" in raw_post or "gs" in raw_post or "ui_mode" in raw_post):
                        post_gs = dict(raw_post.get("game_state") or raw_post.get("gs") or post_gs)
                        post_ui_mode = str(raw_post.get("ui_mode") or ("DIALOGUE_OR_CUTSCENE" if post_gs.get("dlg_active") else post_ui_mode))
                    elif isinstance(raw_post, dict) and raw_post:
                        post_gs = dict(raw_post)
                        if post_gs.get("dlg_active") and post_ui_mode == "HUD_INGAME":
                            post_ui_mode = "DIALOGUE_OR_CUTSCENE"
                    fresh_checked = True
                    break
            if not fresh_checked and hasattr(driver_adapter, "observe"):
                post_obs_from_adapter = driver_adapter.observe() or {}
                post_gs = dict(post_obs_from_adapter.get("game_state") or post_obs_from_adapter.get("gs") or post_gs)
                post_ui_mode = str(post_obs_from_adapter.get("ui_mode") or post_ui_mode)
                if post_obs_from_adapter.get("image") is not None:
                    post_img = post_obs_from_adapter.get("image")
        elif use_live_driver:
            try:
                post_gs = driver_mod.read_game_state()
                post_img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                if post_img is None:
                    raise RuntimeError("Capture indisponible après la décision")
                post_ui_mode = driver_mod.detect_ui_mode(post_gs, post_img)
                if callable(locate_popup_fn):
                    post_gs["_popup_ok"] = locate_popup_fn(post_img) is not None
            except Exception as exc:
                if (STOP_REQUEST_PATH.is_file() or type(exc).__name__ == "StoppedByUser"
                        or getattr(getattr(exc, "response", None), "status_code", None) == 423):
                    return _stopped_report(step_idx)
                obs_failed_steps += 1
                err_str = str(exc)
                http_code = getattr(getattr(exc, "response", None), "status_code", None)
                is_missing_win = (
                    http_code == 404 or "404" in err_str or "introuvable" in err_str.lower()
                ) and not post_gs.get("fresh")
                _emit_event({"hop": next_seq, "type": "stale_decision_discarded", "step": step_idx,
                             "changed": ["observation_failed"], "error": err_str})
                if is_missing_win:
                    missing_window_streak += 1
                    if missing_window_streak >= 2:
                        return HandoffReport(
                            session_id=session_id,
                            seq=next_seq,
                            from_nest="Joueur",
                            to_nest="Organisateur",
                            status="GAME_NOT_RUNNING",
                            reason="Fenêtre KotOR 2 introuvable (jeu fermé ou crashé).",
                            summary_md=f"Arrêt propre : fenêtre KotOR 2 introuvable à {missing_window_streak} observations consécutives ({err_str}).",
                            game_state=post_gs,
                        )
                continue

        if STOP_REQUEST_PATH.is_file():
            last_gs = post_gs
            return _stopped_report(step_idx)

        post_llm_invariants = _decision_invariants(post_gs, post_ui_mode)
        changed_invariants = [
            k
            for k in pre_llm_invariants
            if pre_llm_invariants.get(k) != post_llm_invariants.get(k)
        ]
        if perception.menu_changed(last_gs, post_gs, img, (lambda: post_img) if use_live_driver else None):
            changed_invariants.append("menu")
        if (use_live_driver and last_ui_mode == post_ui_mode == "TERMINAL"
                and not perception.same_terminal_image(img, post_img)):
            changed_invariants.append("terminal")
        if automatic:
            # La position et la cible peuvent avoir changé entre les deux relevés.
            checked = objectives.pilot_action(objective, post_gs, post_ui_mode, poi,
                                              campaign.data.get("gestures", []))
            if checked != automatic:
                changed_invariants.append("pilot")
        if changed_invariants:
            _emit_event(
                {
                    "hop": next_seq,
                    "type": "stale_decision_discarded",
                    "step": step_idx,
                    "changed": changed_invariants,
                    "before": pre_llm_invariants,
                    "after": post_llm_invariants,
                    "discarded_actions": raw_actions,
                },
            )
            last_gs = post_gs
            last_ui_mode = post_ui_mode
            img = post_img
            post_fb = str((post_obs_from_adapter or {}).get("feedback_log_diff") or "")
            _confirm_pending_interaction(last_gs, last_ui_mode, post_fb)
            _evaluate_directive_progression(last_gs, last_ui_mode, post_fb)

            if step_idx < eff_max_steps:
                if post_obs_from_adapter is not None:
                    prefetched_obs = post_obs_from_adapter
                continue

            # Dernier pas du tour : si un dialogue, changement de zone ou crise s'est ouvert, rendre la main au routeur
            post_stuck = detector.evaluate(
                gs=last_gs,
                screen_diff_pct=None,
                action_history=action_history,
                feedback_lines=post_fb,
                combat_lines=str((post_obs_from_adapter or {}).get("combat_log_diff") or ""),
                ui_mode=last_ui_mode,
                error_count=action_error_count,
                expected_module=expected_module,
                grace_active=False,
                screen_known=None,
                action_error_count=action_error_count,
                llm_error_count=llm_error_count,
            )
            if post_stuck is not None:
                return _build_stuck_escalation(post_stuck, step_idx, img_for_check=img)
            break

        # N'écrire une intention qu'après revalidation de l'observation.
        if review_event and any(isinstance(decision.get(k), str) and decision[k].strip()
                                for k in ("subgoal", "intent")):
            campaign.data.pop("review", None)
            _emit_event({"hop": next_seq, "type": "plan_review", "step": step_idx, "reason": review_event})
        campaign.plan({"intent": decision.get("intent")} if objective else decision)
        effect = decision.get("expected_result")
        effect = effect if effect in EFFECTS else ""
        # Une intention par lot. La référence est l'état revalidé avant la première action.
        batch_gs, batch_ui = dict(post_gs), post_ui_mode
        action_gs = post_gs
        duration = _resume_duration(raw_actions, post_gs, post_ui_mode)
        if duration is not None:
            raw_actions = [{"action": "step", "args": {"duration": duration}}]
            _emit_event({"hop": next_seq, "type": "resume_as_step", "step": step_idx, "duration": duration})
            if effect == "ui_changed":
                effect = ""
        if (len(raw_actions) == 1 and isinstance(raw_actions[0], dict) and raw_actions[0].get("action") == "step"
                and _manual_pause(post_gs, post_ui_mode) and effect in ("", "world_resumed")):
            # S'il reste une interaction en attente, ce pas sert d'abord à en mesurer l'effet.
            effect = "" if campaign.data.get("pending") else "world_resumed"
        elif effect == "world_resumed":
            effect = ""
        if objective and len(raw_actions) > 1:
            _emit_event({"hop": next_seq, "type": "single_action", "step": step_idx,
                         "discarded": len(raw_actions) - 1})
            raw_actions = raw_actions[:1]
            effect = ""
        batch_size = len(raw_actions)
        batch_labels: list[str] = []
        batch_feedback: list[str] = []
        batch_status = "executed"
        world_ran = False
        time_only = True
        if len(raw_actions) > 6:
            _emit_event({"hop": next_seq, "type": "batch_limit", "step": step_idx, "requested": len(raw_actions)})

        # 4. Traiter les actions retournées
        step_had_action_error = False
        step_had_action_success = False

        def record_batch() -> None:
            if not batch_labels:
                return
            status = batch_status
            if effect and status == "executed" and len(batch_labels) != batch_size:
                # Un lot incomplet n'est jamais un échec causal.
                status = "interrupted"
            campaign.attempt(" → ".join(batch_labels), effect, batch_gs, batch_ui, status,
                             "\n".join(batch_feedback), world_ran=world_ran, time_only=time_only)

        for act_index, act_item in enumerate(raw_actions[:6]):
            if STOP_REQUEST_PATH.is_file():
                return _stopped_report(step_idx)
            if not isinstance(act_item, dict):
                continue
            act_name = str(act_item.get("action") or "").strip().lower()
            act_args = act_item.get("args") if isinstance(act_item.get("args"), dict) else {}
            if (act_name == "navigate" and poi and not {"x", "y"}.intersection(act_args)
                    and str(act_args.get("target", "")).casefold() == poi.get("kind")):
                # A generic retry must keep the specific instance selected for this objective.
                act_args = dict(act_args, target=poi["poi_key"])
            _emit_event(
                {"hop": next_seq, "type": "action", "step": step_idx, "ui_mode": last_ui_mode, "action": act_name, "args": act_args},
            )

            if objective and act_name in ("interruption", "done") and not batch_labels:
                note = str(act_args.get("summary") or act_args.get("reason") or decision.get("thought") or "")
                if use_live_driver:
                    last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
                return HandoffReport(
                    session_id=session_id, seq=next_seq, from_nest="Joueur", to_nest="Resolveur",
                    status="OBJECTIVE_REACHED" if act_name == "done" and note else "INTERRUPTION",
                    reason=note[:320] or "Observation à vérifier", summary_md=note[:400],
                    game_state=post_gs, screenshot_path=last_shot_path,
                    data={"verified": False, "ui_mode": post_ui_mode})
            if act_name in ("escalate", "blocked"):
                record_batch()
                reason = str(
                    act_args.get("reason")
                    or decision.get("thought")
                    or f"Action {act_name} demandée par Joueur."
                )
                suggested = str(act_args.get("suggested_nest") or "Resolveur")
                if has_resolveur_directive and (directive_action_errors > 0 or step_idx > 1):
                    _report_directive_outcome(False, note=reason)
                inc_id, parent_inc = _new_incident_id(input_report, session_id, next_seq)
                if use_live_driver:
                    last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
                elif driver_adapter is not None and hasattr(driver_adapter, "pause_safe"):
                    try:
                        driver_adapter.pause_safe()
                    except Exception:
                        pass
                voluntary_to_nest = "Resolveur"
                if suggested == "Sondeur" and last_ui_mode != "HUD_INGAME":
                    sondeur_count = max(unknown_screen_escalations, _count_session_sondeur_turns(session_id))
                    unknown_screen_escalations = sondeur_count + 1
                    if sondeur_count < MAX_SONDEUR_ESCALATIONS_PER_TURN:
                        voluntary_to_nest = "Sondeur"
                return HandoffReport(
                    session_id=session_id,
                    seq=next_seq,
                    from_nest="Joueur",
                    to_nest=voluntary_to_nest,
                    incident_id=inc_id,
                    status="ESCALATE",
                    reason=reason,
                    question=reason if voluntary_to_nest == "Sondeur" else "",
                    screenshot_path=last_shot_path,
                    game_state=last_gs,
                    data={
                        **({"parent_incident_id": parent_inc} if parent_inc else {}),
                        "ui_mode": last_ui_mode,
                        "screen_known": bool(_ui_knowledge_brief(img, ui_knowledge_inst)) if img is not None else None,
                        "suggested_nest": suggested,
                        "campaign_brief": campaign.brief(),
                    },
                    summary_md=(
                        f"Escalade volontaire (`{act_name}`, suggestion={suggested}) : {reason}\n"
                        f"Pensée : {decision.get('thought', '')}"
                    ),
                )

            if act_name == "done":
                if batch_labels and (effect or objective):
                    # Vérifier le résultat au tour suivant avant de conclure.
                    batch_size = act_index
                    break
                record_batch()
                # #10 : ne crediter une tactique que si au moins une action/progression a eu lieu
                if (
                    (directive_actions_succeeded > 0 or step_had_action_success or bool(directive_progression_note))
                    and not step_had_action_error
                    and not (verdict and verdict["result"] != "observed")
                    and action_error_count == 0
                    and directive_action_errors == 0
                ):
                    _report_directive_outcome(True, note=directive_progression_note or "objectif atteint")
                summary = str(act_args.get("summary") or decision.get("thought") or "Objectif atteint.")
                return HandoffReport(
                    session_id=session_id,
                    seq=next_seq,
                    from_nest="Joueur",
                    to_nest="Organisateur",
                    status="DONE",
                    summary_md=summary,
                    game_state=last_gs,
                )

            if act_name not in ("wait", "step"):
                time_only = False
                # Une reprise avant la dernière commande (ex. navigate puis r)
                # ne prouve pas qu'elle a pu agir. Garder les faits du début du lot.
                world_ran = False
                batch_gs["paused"] = action_gs.get("paused")
                batch_gs["unpaused_samples"] = action_gs.get("unpaused_samples")
            if act_name == "dialogue":
                dlg_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
                dlg_ctrl = dlg_mod.DialogueController(
                    backend,
                    max_turns=int(act_args.get("max_turns", 12)),
                    dry_run=dry_run,
                    driver_adapter=driver_adapter,
                    save_name=str(act_args.get("save_name") or "latest"),
                    objective=goal if objective else "",
                    module_hint=str(last_gs.get("module") or ""),
                )
                dlg_res = dlg_ctrl.run()
                action_history.append({"action": act_name, "args": act_args})
                action_labels.append(f"dialogue({dlg_res.get('status', '')})")
                if dlg_res.get("status") == "STOPPED_BY_USER":
                    return _stopped_report(step_idx)
                batch_labels.append("dialogue")
                batch_status = "executed" if dlg_res.get("ok") else "error"
                if dlg_res.get("ok"):
                    step_had_action_success = True
                else:
                    step_had_action_error = True
                break

            if act_name == "levelup":
                lu_ctrl = LevelUpController(
                    backend,
                    archetype=act_args.get("archetype") or None,
                    current_level=int(act_args["current_level"]) if act_args.get("current_level") else None,
                    max_steps=int(act_args.get("max_steps", 32)),
                    dry_run=dry_run,
                    driver_adapter=driver_adapter,
                )
                lu_res = lu_ctrl.run()
                _emit_event({"type": "levelup", "step": step_idx, "status": lu_res.get("status"),
                             "level": (lu_res.get("plan") or {}).get("current_level"),
                             "level_submitted": lu_res.get("level_submitted"),
                             "choices": lu_res.get("choices"), "menu_checks": lu_res.get("menu_checks")})
                action_history.append({"action": act_name, "args": act_args})
                action_labels.append(f"levelup({lu_res.get('status', '')})")
                if lu_res.get("status") == "STOPPED_BY_USER":
                    return _stopped_report(step_idx)
                batch_labels.append("levelup")
                batch_status = "executed" if lu_res.get("ok") else "error"
                if lu_res.get("ok"):
                    step_had_action_success = True
                else:
                    step_had_action_error = True
                break

            is_load_first_save = act_name == "macro" and str(act_args.get("name", "")).strip().lower() == "load_first_save"

            cur_mod_now = str(last_gs.get("module") or "").strip().lower()
            excl_keys = exploration_tracker.get_excluded_poi_keys(cur_mod_now) if cur_mod_now else set()

            if act_name == "navigate":
                arrived_poi = None

            t_act = time.monotonic()
            exec_res: Any = None
            exec_exc: BaseException | None = None
            if (act_name == "press" and str(act_args.get("key")).strip().lower() == "space"
                    and batch_ui in ("HUD_INGAME", "TERMINAL")):
                exec_res = {"ok": False, "error": "UNSAFE_SPACE: utiliser step seul sur HUD en pause joueur"}
            elif act_name == "step" and (batch_ui == "TERMINAL" or action_gs.get("_popup_ok")):
                exec_res = {"ok": False, "error": "HUD_OBSCURED"}
            elif act_name == "procedure":
                try:
                    pilot = getattr(driver_adapter, "probe_driver", None)
                    if use_live_driver:
                        probe = load_nest_module("Sondeur", "content/probe_agent.py")
                        pilot = probe.LiveProbeDriver(driver_mod, remote_url)
                    exec_res = procedures.replay(ui_knowledge_inst, act_args.get("id"), last_ui_mode, pilot)
                except Exception as exc:
                    exec_exc = exc
            elif driver_adapter is not None and hasattr(driver_adapter, "execute"):
                try:
                    exec_res = driver_adapter.execute(act_name, act_args)
                except Exception as exc:
                    exec_exc = exc
            elif use_live_driver:
                try:
                    exec_res = _execute_live_action(
                        driver_mod,
                        act_name,
                        act_args,
                        remote_url,
                        exclude_keys=excl_keys,
                    )
                except Exception as exc:
                    exec_exc = exc
            else:
                exec_res = {"ok": True, "dry_run": True}

            if isinstance(exec_res, dict):
                c_act = str(exec_res.get("combat_log_diff") or "").strip()
                f_act = str(exec_res.get("feedback_log_diff") or "").strip()
                if c_act:
                    pending_combat_chunks.append(c_act)
                if f_act:
                    pending_feedback_chunks.append(f_act)
                    batch_feedback.append(f_act)
                world_ran = world_ran or exec_res.get("world_ran") is True

            outcome = _classify_action_outcome(act_name, act_args, exec_res, exc=exec_exc)
            nav_failure = None
            if act_name == "navigate" and isinstance(exec_res, dict) and exec_res.get("trace"):
                samples = exec_res["trace"]
                nav = {k: exec_res.get(k) for k in ("planner", "stop_reason", "poi_key",
                       "wall_bounces", "replans", "waypoint_reached_idx", "clearance_m", "end_pos")}
                nav["target"] = exec_res.get("poi_key") or act_args.get("target") or (
                    [act_args.get("x"), act_args.get("y")])
                _emit_event(dict(hop=next_seq, type="navigation_trace", step=step_idx,
                                 routes=exec_res.get("routes"), samples=samples, **nav))
                if (outcome["kind"] == "error" and objective and
                        outcome["stop_reason"] in {"TIMEOUT", "ROUTE_BLOCKED", "ROUTE_DRIFT", "NO_HEADING", "CAMERA_LOST"}):
                    positions = [[row["x"], row["y"]] for row in samples
                                 if row.get("x") is not None and row.get("y") is not None]
                    stride = max(1, (len(positions) + 10) // 12)
                    nav_failure = dict(nav, camera_measured=any(row.get("camera_yaw_deg") is not None for row in samples),
                                       positions_xy=positions[:-1:stride] + positions[-1:],
                                       detail=outcome["reason"][:150])
                    if exec_res.get("game_state"):
                        last_gs = exec_res["game_state"]
            target_desc = outcome["target"]
            elapsed_act_s = round(time.monotonic() - t_act, 2)

            if is_load_first_save and outcome["kind"] == "ok":
                campaign.reset_after_load()
                auto_saver.mark_save_loaded("macro:load_first_save")
                if objective:
                    loaded = (exec_res or {}).get("game_state") or {}
                    return HandoffReport(session_id=session_id, seq=next_seq, from_nest="Joueur", to_nest="Resolveur",
                                         status="INTERRUPTION", reason="Sauvegarde rechargée, reprendre le plan.",
                                         game_state=loaded, data={"reset_plan": True})
                if isinstance(exec_res, dict) and isinstance(exec_res.get("game_state"), dict):
                    loaded_mod = str(exec_res["game_state"].get("module") or "").strip().lower()
                    if loaded_mod:
                        auto_saver.last_module = loaded_mod
                batch_labels.clear()
                step_had_action_success = True
                action_labels.append("load_first_save")
                _emit_event({"hop": next_seq, "type": "action_done", "step": step_idx, "action": act_name,
                             "target": target_desc, "stop_reason": outcome["stop_reason"], "action_s": elapsed_act_s})
                break

            if outcome["kind"] == "stopped":
                return _stopped_report(step_idx, outcome["reason"])

            if act_name == "step" and outcome["kind"] == "error" and isinstance(exec_exc, RuntimeError):
                # Un dialogue ou une transition peut retirer le HUD avant que
                # smart_step confirme la pause. Ne jamais renvoyer Espace.
                try:
                    after_step = _peek_fresh_post_action_state()
                except Exception as exc:
                    issue = _classify_action_outcome(act_name, act_args, exec_res, exc=exc)
                    if issue["kind"] == "stopped":
                        return _stopped_report(step_idx, issue["reason"])
                    after_step = None
                if after_step is not None:
                    new_gs, new_ui, _ = after_step
                    new_dialogue = new_gs.get("dlg_active") and not action_gs.get("dlg_active")
                    new_area = (new_gs.get("module") and action_gs.get("module")
                                and new_gs["module"] != action_gs["module"])
                    if new_ui == "TERMINAL" and batch_ui == "HUD_INGAME":
                        # L'écran de la console peut figer le tick avant la confirmation du pilote.
                        last_gs, last_ui_mode = new_gs, new_ui
                        _emit_event({"hop": next_seq, "type": "action_interrupted", "step": step_idx,
                                     "action": "step", "stop_reason": "TERMINAL", "reason": str(exec_exc)})
                        if batch_labels:
                            batch_size = len(batch_labels)
                            effect = "ui_changed"
                        break
                    if new_gs.get("fresh") and (new_dialogue or new_area):
                        last_gs, last_ui_mode = new_gs, new_ui
                        _emit_event({"hop": next_seq, "type": "action_interrupted", "step": step_idx,
                                     "action": "step", "stop_reason": "DIALOGUE" if new_dialogue else "MODULE_CHANGED",
                                     "reason": str(exec_exc), "action_s": elapsed_act_s})
                        # Vérifier les commandes déjà envoyées au prochain relevé.
                        batch_size = len(batch_labels)
                        break

            batch_labels.append(f"{act_name}({target_desc})")
            batch_status = "executed" if outcome["kind"] == "ok" else outcome["kind"]
            if outcome["kind"] == "interrupted":
                nav_notes = _format_navigate_notes(exec_res) if (act_name == "navigate" and isinstance(exec_res, dict)) else ""
                label_int = (
                    f"{act_name}(target={target_desc} | status=INTERRUPTED | stop_reason={outcome['stop_reason']}{nav_notes})"
                )
                action_history.append(
                    {
                        "action": act_name,
                        "args": act_args,
                        "target": target_desc,
                        "status": "INTERRUPTED",
                        "stop_reason": outcome["stop_reason"],
                        "reason": outcome["reason"],
                    }
                )
                action_labels.append(label_int)
                _emit_event(
                    {
                        "hop": next_seq,
                        "type": "action_interrupted",
                        "step": step_idx,
                        "action": act_name,
                        "target": target_desc,
                        "stop_reason": outcome["stop_reason"],
                        "reason": outcome["reason"],
                        "action_s": elapsed_act_s,
                    },
                )
                # Couper immediatement les actions suivantes du lot (aucun press('r') apres interruption COMBAT/DIALOGUE)
                break

            if outcome["kind"] == "error":
                step_had_action_error = True
                nav_notes = _format_navigate_notes(exec_res) if (act_name == "navigate" and isinstance(exec_res, dict)) else ""
                label_err = (
                    f"{act_name}(target={target_desc} | status=FAILED | stop_reason={outcome['stop_reason']} | reason={outcome['reason']}{nav_notes})"
                )
                action_history.append(
                    {
                        "action": act_name,
                        "args": act_args,
                        "target": target_desc,
                        "status": "FAILED",
                        "stop_reason": outcome["stop_reason"],
                        "reason": outcome["reason"],
                    }
                )
                action_labels.append(label_err)
                _emit_event(
                    {
                        "hop": next_seq,
                        "type": "action_error",
                        "step": step_idx,
                        "action": act_name,
                        "target": target_desc,
                        "stop_reason": outcome["stop_reason"],
                        "error": outcome["reason"],
                        "action_s": elapsed_act_s,
                    },
                )
                # Couper immediatement toutes les actions dependantes suivantes du lot (aucun press('r') ni wait) !
                break

            # Action reussie (kind == "ok")
            step_had_action_success = True
            nav_notes = _format_navigate_notes(exec_res) if (act_name == "navigate" and isinstance(exec_res, dict)) else ""
            base_lbl = f"{act_name}({target_desc}{nav_notes})"
            action_history.append({"action": act_name, "args": act_args, "target": target_desc, "status": "OK"})
            action_labels.append(base_lbl)
            _emit_event(
                {
                    "hop": next_seq,
                    "type": "action_done",
                    "step": step_idx,
                    "action": act_name,
                    "target": target_desc,
                    "stop_reason": outcome["stop_reason"],
                    "action_s": elapsed_act_s,
                },
            )

            if automatic:
                campaign.data.setdefault("gestures", []).append(automatic["gesture"])
            if act_name == "procedure" or batch_ui == "TERMINAL":
                break

            has_next = act_index + 1 < min(batch_size, 6)
            interacting = arrived_poi is not None and (
                (act_name == "press" and str(act_args.get("key") or "").strip().lower() in ("r", "enter"))
                or act_name == "click"
            )
            peeked = None
            if interacting or has_next:
                try:
                    peeked = _peek_fresh_post_action_state()
                except Exception as exc:
                    issue = _classify_action_outcome(act_name, act_args, exec_res, exc=exc)
                    if issue["kind"] == "stopped":
                        return _stopped_report(step_idx, issue["reason"])
                    _emit_event({"hop": next_seq, "type": "batch_interrupted", "step": step_idx,
                                 "reason": "observation_failed", "error": str(exc)})
                    batch_status = "interrupted"
                    break

            # P1 #4 : gestion arrivee vs interaction tentee vs resultat confirme
            if act_name == "navigate":
                g_info: dict[str, Any] = {}
                if isinstance(exec_res, dict) and isinstance(exec_res.get("goal"), dict):
                    g_info = dict(exec_res["goal"])
                elif target_desc:
                    # Extraire kind:tag si possible en mode adaptateur minimal
                    if ":" in target_desc:
                        k_guess, t_guess = target_desc.split(":", 1)
                        g_info = {"kind": k_guess.strip().lower(), "tag": t_guess.strip()}
                if isinstance(exec_res, dict) and exec_res.get("poi_key") and not g_info.get("poi_key"):
                    g_info["poi_key"] = exec_res["poi_key"]

                fb_nav_raw = str(exec_res.get("feedback_log_diff") or "") if isinstance(exec_res, dict) else ""
                nav_lock_state = classify_lock_feedback(fb_nav_raw)
                if nav_lock_state == "locked" and cur_mod_now and (g_info.get("poi_key") or g_info.get("tag")):
                    exploration_tracker.mark_locked(cur_mod_now, poi=g_info)
                elif nav_lock_state == "unlocked" and cur_mod_now and (g_info.get("poi_key") or g_info.get("tag")):
                    exploration_tracker.unmark_locked(cur_mod_now, poi=g_info)
                    arrived_poi = g_info
                elif g_info.get("kind") or g_info.get("poi_key") or g_info.get("tag"):
                    # Simple arrivee : ne JAMAIS appeler mark_looted ni mark_spoken ici !
                    arrived_poi = g_info
            elif interacting:
                # Interaction explicite tentee sur le POI atteint : a confirmer sur l'etat relu !
                pending_interaction_poi = dict(arrived_poi)
                pending_interaction_module = cur_mod_now
                pending_interaction_gui_panels = int(last_gs.get("gui_panels") or 0)
                fb_act = str(exec_res.get("feedback_log_diff") or "") if isinstance(exec_res, dict) else ""
                if peeked is not None:
                    gs_after_int, mode_after_int, fb_after_int = peeked
                    _confirm_pending_interaction(
                        gs_after_int,
                        mode_after_int,
                        "\n".join(x for x in (fb_act, fb_after_int) if x),
                    )
                    last_gs = gs_after_int
                    last_ui_mode = mode_after_int

            # Après une touche, une boîte ou un combat peut remplacer le HUD.
            # Un changement de cible seul est attendu pour les lots e → r.
            if has_next and peeked is not None:
                action_gs, cur_ui, _ = peeked
                if cur_ui == "TERMINAL" and batch_ui == "HUD_INGAME":
                    # La console est déjà ouverte. Annuler la suite du lot, notamment Espace.
                    last_gs, last_ui_mode = action_gs, cur_ui
                    batch_size = len(batch_labels)
                    effect = "ui_changed"
                    _emit_event({"hop": next_seq, "type": "batch_interrupted", "step": step_idx,
                                 "reason": "TERMINAL"})
                    break
                if (cur_ui != batch_ui or action_gs.get("module") != batch_gs.get("module")
                        or ((action_gs.get("menu") or {}).get("screen_id")
                            != (batch_gs.get("menu") or {}).get("screen_id"))
                        or bool(action_gs.get("combat")) != bool(batch_gs.get("combat"))
                        or _is_dialogue_active(action_gs, cur_ui) != _is_dialogue_active(batch_gs, batch_ui)
                        or (batch_ui == "HUD_INGAME" and (
                            (batch_gs.get("fresh") and not action_gs.get("fresh"))
                            or action_gs.get("_popup_ok") != batch_gs.get("_popup_ok")
                            or action_gs.get("pause_mask") != batch_gs.get("pause_mask")))):
                    last_gs, last_ui_mode = action_gs, cur_ui
                    _emit_event({"hop": next_seq, "type": "batch_interrupted", "step": step_idx,
                                 "reason": "context_changed"})
                    batch_status = "interrupted"
                    break

        record_batch()
        # Mise a jour stricte de action_error_count a la fin du pas (P1 #3)
        if step_had_action_error:
            action_error_count += 1
            if has_resolveur_directive:
                directive_action_errors += 1
        elif step_had_action_success:
            action_error_count = 0
            if has_resolveur_directive:
                directive_actions_succeeded += 1

        if nav_failure and not STOP_REQUEST_PATH.is_file() and objectives.controlled(last_gs):
            if use_live_driver:
                last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
            if (use_live_driver and last_gs.get("telemetry_version") == "5" and nav_failure["camera_measured"]
                    and nav_failure["stop_reason"] in ("TIMEOUT", "ROUTE_DRIFT")):
                from driver.camera import Camera
                camera = Camera(driver_mod, remote_url)
                out = SESSIONS_DIR / str(session_id) / "shots" / f"panorama_{next_seq:04d}.png"
                try:
                    nav_failure["panorama_deg"] = camera.panorama(out)
                    last_shot_path = str(out)
                    _emit_event(dict(type="panorama", hop=next_seq, path=str(out), trace=camera.log))
                except Exception as exc:
                    _emit_event(dict(type="panorama_error", hop=next_seq, error=str(exc), trace=camera.log))
                    if STOP_REQUEST_PATH.is_file() or type(exc).__name__ == "StoppedByUser":
                        return _stopped_report(step_idx)
                last_gs = driver_mod.read_game_state()
                if STOP_REQUEST_PATH.is_file() or driver_mod.is_stop_requested():
                    return _stopped_report(step_idx)
            reason = f"Déplacement vers {nav_failure['target']} interrompu ({nav_failure['stop_reason']})"
            return HandoffReport(session_id=session_id, seq=next_seq, from_nest="Joueur", to_nest="Resolveur",
                                 status="OBJECTIVE_BLOCKED", reason=reason, summary_md=reason,
                                 game_state=last_gs, screenshot_path=last_shot_path,
                                 data=dict(ui_mode="HUD_INGAME", navigation=nav_failure,
                                           suggested_nest="Navigation", campaign_brief=campaign.brief()))

        # Escalade immediate CONSECUTIVE_ERRORS des que 2 pas consecutifs echouent (meme si max_steps == 2)
        if action_error_count >= MAX_CONSECUTIVE_ERRORS:
            err_stuck = detector.evaluate(
                gs=last_gs,
                screen_diff_pct=None,
                action_history=action_history,
                feedback_lines="",
                combat_lines="",
                ui_mode=last_ui_mode,
                error_count=action_error_count,
                expected_module=expected_module,
                grace_active=grace_steps_remaining > 0,
                screen_known=screen_known,
                action_error_count=action_error_count,
                llm_error_count=llm_error_count,
            )
            if err_stuck is not None:
                return _build_stuck_escalation(
                    err_stuck,
                    step_idx,
                    img_for_check=img,
                    screen_known_val=screen_known,
                )

        # Fin du pas : decrementer la fenetre de grace et le TTL de directive Resolveur
        if grace_steps_remaining > 0:
            grace_steps_remaining -= 1
        if directive_ttl_remaining > 0:
            directive_ttl_remaining -= 1
            if directive_ttl_remaining == 0:
                # P1 #3 : l'expiration du TTL ne prouve JAMAIS la reussite d'une tactique !
                directive = ""
                has_specialist_directive = False
                if directive_progression_note and action_error_count == 0 and directive_action_errors == 0:
                    _report_directive_outcome(True, note=directive_progression_note)
                elif action_error_count > 0 or directive_action_errors > 0 or detector._visual_stagnation_streak >= 2:
                    _report_directive_outcome(False, note="echec d'action ou stagnation a l'expiration du TTL")

    # Verification finale post-boucle si une progression ou un echec sous directive est acquis
    if has_resolveur_directive and not outcome_reported:
        if directive_progression_note and action_error_count == 0 and directive_action_errors == 0:
            _report_directive_outcome(True, note=directive_progression_note)
        elif action_error_count > 0 or directive_action_errors > 0:
            _report_directive_outcome(False, note="echec d'action sous directive")

    # En mode campagne continue sans anomalie : passage de tranche direct Joueur -> Joueur
    if continuous and action_error_count == 0 and llm_error_count == 0 and obs_failed_steps < eff_max_steps:
        return HandoffReport(
            session_id=session_id,
            seq=next_seq,
            from_nest="Joueur",
            to_nest="Joueur",
            status="CONTINUE",
            reason=f"Tranche de {max_steps} pas terminée sans anomalie (mode continu).",
            directive=directive if directive_ttl_remaining > 0 else "",
            directive_ttl_steps=max(1, directive_ttl_remaining) if directive_ttl_remaining > 0 else 0,
            game_state=last_gs,
            summary_md=f"Poursuite continue ({max_steps} pas exécutés). Dernières actions : {', '.join(action_labels[-5:])}",
        )

    # max_steps atteint sans escalade ni done : escalade douce vers Resolveur
    inc_id, parent_inc = _new_incident_id(input_report, session_id, next_seq)
    if use_live_driver and not last_shot_path:
        last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
    return HandoffReport(
        session_id=session_id,
        seq=next_seq,
        from_nest="Joueur",
        to_nest="Resolveur",
        incident_id=inc_id,
        status="ESCALATE",
        reason=f"Budget max_steps ({max_steps}) atteint sans résolution.",
        screenshot_path=last_shot_path,
        game_state=last_gs,
        data={"parent_incident_id": parent_inc} if parent_inc else {},
        summary_md=f"Fin de tranche ({max_steps} pas exécutés). Dernières actions : {', '.join(action_labels[-5:])}",
    )
