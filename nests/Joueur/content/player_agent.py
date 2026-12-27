"""Agent Joueur autonome pour KotOR 2 (boucle max_steps + StuckDetector + escalade Resolveur)."""

from __future__ import annotations

import inspect
import json
import shutil
import sys
import time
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
from core.handoff import HandoffReport, list_incident_reports  # noqa: E402
from core.paths import RUNTIME_DIR, SESSIONS_DIR, STOP_REQUEST_PATH  # noqa: E402
from core.specialist_runner import load_nest_module  # noqa: E402
from core.tactics_memory import TacticsMemory  # noqa: E402
from core.ui_knowledge import UIKnowledge  # noqa: E402
from exploration_tracker import ExplorationTracker  # noqa: E402
from levelup_controller import LevelUpController  # noqa: E402
from npc_tracker import NpcInteractionTracker  # noqa: E402
from stuck_detector import StuckDetector  # noqa: E402

PROMPT_PATH = NEST_DIR / "documentation" / "prompt_mistral.md"
MANUAL_PATH = NEST_DIR / "documentation" / "manuel_jeu_llm.md"
MAX_DIRECTIVE_LINES = 12
VISION_MAX_WIDTH = 768  # a 512 px, Mistral rate 5 chiffres sur 6 et deforme des mots (test de lecture du 26/12/2026)
PLAYER_JOURNAL_NAME = "player_actions.jsonl"
MAX_SONDEUR_ESCALATIONS_PER_TURN = 2
_SECTOR_MAP_CACHE: dict[str, tuple[int, Any]] = {}
_UI_KNOWLEDGE = UIKnowledge()


def _count_session_sondeur_turns(session_id: str) -> int:
    """Compte les escalades deja traitees par le Sondeur dans la session (persistant entre tours/processus)."""
    if not session_id:
        return 0
    try:
        return len(list_incident_reports(session_id, "", from_nests={"Sondeur"}))
    except Exception:
        return 0


def _ui_knowledge_brief(img: Any) -> str:
    """Ce que le Sondeur a deja conclu sur l'ecran affiche (vide si ecran inconnu ou sans capture)."""
    if img is None:
        return ""
    try:
        entry, _dist = _UI_KNOWLEDGE.match(img)
    except Exception:
        return ""
    return UIKnowledge.format_for_prompt(entry)


def log_player_event(session_id: str, payload: dict[str, Any]) -> None:
    """Trace un evenement du Joueur dans logs/sessions/<session_id>/player_actions.jsonl (best-effort)."""
    try:
        out_dir = SESSIONS_DIR / str(session_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **payload}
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
    if MANUAL_PATH.is_file():
        parts.append("--- MANUEL DE RÉFÉRENCE KOTOR 2 ---\n" + MANUAL_PATH.read_text(encoding="utf-8").strip())
    return "\n\n".join(parts)


def _get_cached_area_map(module_name: str) -> Any | None:
    """Charge ou extrait la carte sectorisee fusionnee avec la derniere sauvegarde, mise en cache par (module, mtime_ns)."""
    cur_mod = (module_name or "").strip().lower()
    if not cur_mod or cur_mod == "dry_run":
        return None
    try:
        import sector_map as sm_mod

        map_file = sm_mod.DEFAULT_MAP_JSON
        if map_file.is_file():
            mtime_ns = map_file.stat().st_mtime_ns
            cached = _SECTOR_MAP_CACHE.get(cur_mod)
            if cached is not None and cached[0] == mtime_ns:
                return cached[1]
            loaded = sm_mod.AreaSectorMap.load(map_file)
            if loaded.module.lower() == cur_mod:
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
        f"paused={gs.get('paused')}",
        f"combat={gs.get('combat')}",
        f"hud_visible={gs.get('hud_visible')}",
        f"pos=({gs.get('x')}, {gs.get('y')})",
    ]
    if gs.get("hp") is not None:
        parts.append(f"PV={gs.get('hp')}/{gs.get('max_hp')}")
    if gs.get("target_valid"):
        parts.append(f"cible={gs.get('target_name')}({gs.get('target_hp')}/{gs.get('target_max_hp')})")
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
    if ui_knowledge.strip():
        blocks.append("ECRAN CONNU (effets de touches deja mesures sur cet ecran, applique-les) :\n" + ui_knowledge.strip())
    if map_brief.strip():
        blocks.append(map_brief.strip())
    if directive:
        blocks.append("DIRECTIVE RESOLVEUR (prioritaire, <=12 lignes) :\n" + directive)
    if recent_actions:
        blocks.append("ACTIONS RÉCENTES : " + " -> ".join(recent_actions[-5:]))
    if combat_diff.strip():
        blocks.append("COMBAT_LOG :\n" + combat_diff.strip()[-600:])
    if feedback_diff.strip():
        blocks.append("FEEDBACK_LOG :\n" + feedback_diff.strip()[-600:])
    blocks.append("Retourne uniquement le JSON strict attendu.")
    return "\n\n".join(blocks)


def _safe_pause_and_capture(
    driver_mod: Any,
    remote_url: str | None,
    session_id: str,
    seq: int,
) -> str:
    screenshot_path = ""
    try:
        gs = driver_mod.read_game_state()
        if gs.get("fresh") and gs.get("ingame") and gs.get("paused") is False:
            if not (int(gs.get("pause_mask") or 0) & ~2):
                driver_mod.do_press("space", hold=0.08, remote_url=remote_url)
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


def _execute_live_action(driver_mod: Any, action: str, args: dict[str, Any], remote_url: str | None) -> dict[str, Any]:
    act = action.strip().lower()
    if act == "press":
        driver_mod.do_press(
            str(args.get("key", "e")),
            hold=float(args.get("hold", 0.08)),
            repeat=int(args.get("repeat", 1)),
            delay=float(args.get("delay", 0.12)),
            remote_url=remote_url,
        )
        return {"ok": True}
    if act == "click":
        return driver_mod.do_click(
            float(args.get("x", 512)),
            float(args.get("y", 384)),
            button=str(args.get("button", "left")),
            double=bool(args.get("double", False)),
            remote_url=remote_url,
        )
    if act == "step":
        return driver_mod.smart_step(
            duration=float(args.get("duration", 2.5)),
            remote_url=remote_url,
        )
    if act == "wait":
        import time

        time.sleep(min(10.0, max(0.1, float(args.get("seconds", 1.5)))))
        return {"ok": True}
    if act == "navigate":
        return driver_mod.navigate_to(
            target=args.get("target"),
            x=args.get("x"),
            y=args.get("y"),
            max_seconds=float(args.get("max_seconds", 18.0)),
            remote_url=remote_url,
        )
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
        return driver_mod.do_scroll(
            int(args.get("clicks", -3)),
            x=args.get("x"),
            y=args.get("y"),
            remote_url=remote_url,
        )
    if act == "type_text":
        return driver_mod.do_type_text(
            str(args.get("text", "")),
            delay=float(args.get("delay", 0.05)),
            clear_first=bool(args.get("clear_first", False)),
            remote_url=remote_url,
        )
    if act == "macro":
        return driver_mod.run_ui_macro(
            str(args.get("name", "")),
            args=args,
            remote_url=remote_url,
        )
    raise ValueError(f"Action inconnue : {action!r}")


def _call_backend_json(
    backend: Any,
    system_prompt: str,
    user_prompt: str,
    image: Any = None,
) -> dict[str, Any]:
    if not hasattr(backend, "chat_json"):
        raise TypeError("Le backend doit exposer une méthode chat_json(...).")
    mime, image_b64 = encode_pil_image_b64(image, max_width=VISION_MAX_WIDTH, fmt="JPEG", quality=85)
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
) -> HandoffReport:
    """Exécute un tour du Joueur jusqu'à DONE, ESCALATE (StuckDetector ou Mistral), ou max_steps."""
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
    tactics_mem = TacticsMemory()
    outcome_reported = False

    def _report_directive_outcome(succeeded: bool, note: str = "") -> None:
        nonlocal outcome_reported
        if outcome_reported or not incoming_inc_id or incoming_from != "Resolveur":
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
    auto_saver = AutoSaveManager(session_id=session_id, create_named_save=not dry_run, max_periodic_saves=20)
    npc_tracker = NpcInteractionTracker(session_id=session_id)
    exploration_tracker = ExplorationTracker(session_id=session_id)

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
    pending_combat_chunks: list[str] = []
    pending_feedback_chunks: list[str] = []
    error_count = 0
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

    def _stopped_report(step_idx: int) -> HandoffReport:
        log_player_event(session_id, {"hop": next_seq, "type": "stop", "step": step_idx})
        return HandoffReport(
            session_id=session_id,
            seq=next_seq,
            from_nest="Joueur",
            to_nest="Organisateur",
            status="DONE",
            reason="Arrêt propre demandé (stop.request).",
            summary_md="Session arrêtée proprement à la demande de l'utilisateur (`logs/runtime/stop.request`).",
            game_state=last_gs,
        )

    for step_idx in range(1, max(1, int(max_steps)) + 1):
        if STOP_REQUEST_PATH.is_file():
            return _stopped_report(step_idx)

        # 1. Observer l'état courant
        img: Any = None
        screen_diff_pct: float | None = None
        combat_diff = ""
        feedback_diff = ""

        if driver_adapter is not None and hasattr(driver_adapter, "observe"):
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
            try:
                img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                if prev_img is not None:
                    screen_diff_pct = driver_mod.compute_screen_diff_pct(prev_img, img, center_only=True)
                prev_img = img
            except Exception:
                img = None
            last_ui_mode = driver_mod.detect_ui_mode(last_gs, img)
        else:
            last_gs = {"available": True, "fresh": True, "module": "dry_run", "paused": True, "combat": False}
            last_ui_mode = "HUD_INGAME"

        if expected_module is None and last_gs.get("module"):
            expected_module = str(last_gs["module"])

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
        if auto_save_res and auto_save_res.get("ok"):
            action_labels.append(f"auto_save({auto_save_res.get('reason', '')})")

        # 1c. Detection PNJ non hostile proche non encore interroge (en mode exploration hors combat et sans directive)
        if (
            use_live_driver
            and not directive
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
                    nearby_npc = npc_tracker.find_nearby_unspoken_npc(
                        amap.pois,
                        cur_mod,
                        float(last_gs["x"]),
                        float(last_gs["y"]),
                        max_dist=6.0,
                        party_names=party_names,
                        require_conversation=True,
                    )
                    if nearby_npc:
                        npc_id = str(nearby_npc.get("tag") or nearby_npc.get("resref") or nearby_npc.get("name") or "")
                        driver_mod.navigate_to(
                            x=nearby_npc["x"],
                            y=nearby_npc["y"],
                            stop_dist=2.2,
                            max_seconds=8.0,
                            remote_url=remote_url,
                        )
                        # Dans KotOR 2 : `e` cible, `r` ouvre le dialogue / l'interaction.
                        driver_mod.do_press("e", hold=0.08, remote_url=remote_url)
                        time.sleep(0.15)
                        driver_mod.do_press("r", hold=0.08, remote_url=remote_url)
                        time.sleep(0.6)
                        npc_tracker.mark_spoken(cur_mod, npc_id)
                        action_labels.append(f"talk_npc({npc_id})")
                        # Rafraichir l'etat/ecran pour que DialogueController (1d) prenne immediatement le relais
                        last_gs = driver_mod.read_game_state()
                        try:
                            img = driver_mod.do_capture(grid=False, focus=False, remote_url=remote_url)
                            prev_img = img
                        except Exception:
                            img = None
                        last_ui_mode = driver_mod.detect_ui_mode(last_gs, img)
            except Exception:
                pass

        # 1d. Pilotage direct des dialogues (DialogueController 0-LLM sur repliques vocales), chargen et montees de niveau en live
        if (
            use_live_driver
            and last_ui_mode == "CHARGEN"
            and not directive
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

        if use_live_driver and last_ui_mode == "DIALOGUE_OR_CUTSCENE" and not directive and not dialogue_attempted:
            try:
                dlg_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
                dlg_ctrl = dlg_mod.DialogueController(
                    backend,
                    max_turns=12,
                    dry_run=False,
                    save_name="latest",
                    module_hint=str(last_gs.get("module") or ""),
                    escalate_terminals=True,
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
                        reason="Terminal informatique ou énigme détecté via telemetry_dev v3 (computer_p).",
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
                if dlg_res.get("status") in ("DIALOGUE_ENDED", "DONE") and last_ui_mode != "DIALOGUE_OR_CUTSCENE":
                    continue
                dialogue_attempted = True
            except Exception:
                dialogue_attempted = True

        fb_low = feedback_diff.lower()
        # Memoriser automatiquement toute porte/coffre verrouille signale dans feedback_log (meme hors `navigate`)
        if (
            use_live_driver
            and "verrouill" in fb_low
            and last_gs.get("module")
            and last_gs.get("x") is not None
            and last_gs.get("y") is not None
        ):
            try:
                import math

                cur_m = str(last_gs.get("module") or "").strip().lower()
                amap_lk = _get_cached_area_map(cur_m)
                if amap_lk is not None:
                    px, py = float(last_gs["x"]), float(last_gs["y"])
                    nearest_lk = None
                    nearest_d = 4.5
                    for p in amap_lk.pois:
                        if not isinstance(p, dict) or p.get("kind") not in ("door", "container"):
                            continue
                        d = math.hypot(float(p.get("x", 0.0)) - px, float(p.get("y", 0.0)) - py)
                        if d < nearest_d:
                            nearest_d = d
                            nearest_lk = p
                    if nearest_lk and (nearest_lk.get("tag") or nearest_lk.get("name")):
                        exploration_tracker.mark_locked(cur_m, str(nearest_lk.get("tag") or nearest_lk.get("name")))
            except Exception:
                pass

        if any(k in fb_low for k in ("niveau sup", "nouveau niveau", "level up", "montée de niveau", "montee de niveau")):
            pending_levelup = True

        if (
            use_live_driver
            and not last_gs.get("combat")
            and not directive
            and not levelup_attempted
            and (
                (last_ui_mode == "MODAL_GUI" and any(k in fb_low for k in ("niveau", "level")))
                or (pending_levelup and last_ui_mode in ("HUD_INGAME", "MODAL_GUI"))
            )
        ):
            levelup_attempted = True
            pending_levelup = False
            try:
                if last_ui_mode == "HUD_INGAME":
                    # Ouvrir la fiche personnage (c) pour acceder au bouton Montee de niveau
                    driver_mod.do_press("c", hold=0.08, remote_url=remote_url)
                    time.sleep(0.6)
                lu_res = LevelUpController(backend, max_steps=16, dry_run=False).run()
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
            except Exception:
                pass

        # 2. Vérifier StuckDetector avant d'appeler le modèle (avec fenêtre de grâce si directive Resolveur active)
        if STOP_REQUEST_PATH.is_file():
            return _stopped_report(step_idx)
        grace_active = grace_steps_remaining > 0
        # Memoire d'interface : l'ecran affiche a-t-il deja ete elucide par le Sondeur ? (hors vue 3D HUD_INGAME)
        ui_brief = _ui_knowledge_brief(img) if last_ui_mode != "HUD_INGAME" else ""
        screen_known = bool(ui_brief) if (img is not None and last_ui_mode != "HUD_INGAME") else None
        stuck = detector.evaluate(
            gs=last_gs,
            screen_diff_pct=screen_diff_pct,
            action_history=action_history,
            feedback_lines=feedback_diff,
            combat_lines=combat_diff,
            ui_mode=last_ui_mode,
            error_count=error_count,
            expected_module=expected_module,
            grace_active=grace_active,
            screen_known=screen_known,
        )
        if stuck is not None:
            inc_id, parent_inc = _new_incident_id(input_report, session_id, next_seq)
            # Feedback negatif : ne pas blamer une directive neuve au pas 1 avant sa 1re action (sauf PARTY_WIPED).
            if (directive and step_idx > 1) or stuck["trigger"] == "PARTY_WIPED":
                _report_directive_outcome(False, note=stuck["reason"])
            if stuck["trigger"] == "VISUAL_STAGNATION" and img is not None:
                try:
                    matched_entry, _d = _UI_KNOWLEDGE.match(img)
                    if matched_entry is not None:
                        _UI_KNOWLEDGE.record_failure(matched_entry["id"], reason=stuck["reason"])
                except Exception:
                    pass

            # Ecran inconnu : le Sondeur l'elucide, au plus MAX_SONDEUR_ESCALATIONS_PER_TURN fois dans la session ; ensuite le Resolveur tranche.
            to_nest = "Resolveur"
            question = ""
            if stuck["trigger"] == "UNKNOWN_SCREEN":
                sondeur_count = max(unknown_screen_escalations, _count_session_sondeur_turns(session_id))
                unknown_screen_escalations = sondeur_count + 1
                if sondeur_count < MAX_SONDEUR_ESCALATIONS_PER_TURN:
                    to_nest = "Sondeur"
                    question = stuck["reason"]
            log_player_event(
                session_id,
                {
                    "hop": next_seq,
                    "type": "stuck",
                    "step": step_idx,
                    "trigger": stuck["trigger"],
                    "to_nest": to_nest,
                    "ui_mode": last_ui_mode,
                    "screen_known": screen_known,
                },
            )
            reloaded_after_wipe = False
            if stuck["trigger"] == "PARTY_WIPED":
                auto_saver.mark_save_loaded("party_wiped_reload")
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
                    **({"reloaded_after_wipe": True} if reloaded_after_wipe else {}),
                    "ui_mode": last_ui_mode,
                    "screen_known": screen_known,
                },
                summary_md=(
                    f"Déclencheur `{stuck['trigger']}` (sévérité={stuck['severity']}, "
                    f"suggestion={stuck['suggested_nest']}) : {stuck['reason']}{wipe_note}"
                ),
            )

        # 3. Interroger Mistral (bascule rapide TEXT en combat actif, sinon VISION 512px)
        map_brief = _build_sector_map_brief(last_gs, exploration_tracker=exploration_tracker) if use_live_driver else ""
        fast_text_mode = (
            step_idx > 1
            and step_idx % 3 != 0
            and last_ui_mode == "HUD_INGAME"
            and bool(last_gs.get("combat"))
            and bool(combat_diff.strip())
            and (screen_diff_pct is None or screen_diff_pct >= 0.9)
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
        t_call = time.monotonic()
        try:
            decision = _call_backend_json(
                backend,
                system_prompt,
                user_prompt,
                image=None if fast_text_mode else img,
            )
            error_count = 0
        except Exception as exc:
            log_player_event(
                session_id,
                {"hop": next_seq, "type": "backend_error", "step": step_idx, "ui_mode": last_ui_mode, "error": str(exc)},
            )
            error_count += 1
            if error_count >= 2:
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
                    data={"parent_incident_id": parent_inc} if parent_inc else {},
                    summary_md=f"Escalade suite à {error_count} erreurs consécutives d'appel Mistral : {exc}",
                )
            continue

        raw_actions = decision.get("actions") or []
        if not isinstance(raw_actions, list):
            raw_actions = []

        log_player_event(
            session_id,
            {
                "hop": next_seq,
                "type": "decision",
                "step": step_idx,
                "ui_mode": last_ui_mode,
                "vision": not fast_text_mode,
                "backend_s": round(time.monotonic() - t_call, 1),
                "thought": decision.get("thought"),
                "actions": raw_actions,
                "game_state": {
                    k: last_gs.get(k)
                    for k in ("fresh", "ingame", "leader_valid", "module", "paused", "combat", "dlg_active")
                },
            },
        )

        # 4. Traiter les actions retournées
        for act_item in raw_actions:
            if STOP_REQUEST_PATH.is_file():
                # Arret F12 / Pause survenu pendant l'appel Mistral : aucune action n'est executee.
                return _stopped_report(step_idx)
            if not isinstance(act_item, dict):
                continue
            act_name = str(act_item.get("action") or "").strip().lower()
            act_args = act_item.get("args") if isinstance(act_item.get("args"), dict) else {}
            log_player_event(
                session_id,
                {"hop": next_seq, "type": "action", "step": step_idx, "ui_mode": last_ui_mode, "action": act_name, "args": act_args},
            )

            if act_name in ("escalate", "blocked"):
                reason = str(
                    act_args.get("reason")
                    or decision.get("thought")
                    or f"Action {act_name} demandée par Joueur."
                )
                suggested = str(act_args.get("suggested_nest") or "Resolveur")
                inc_id, parent_inc = _new_incident_id(input_report, session_id, next_seq)
                if use_live_driver:
                    last_shot_path = _safe_pause_and_capture(driver_mod, remote_url, session_id, next_seq)
                elif driver_adapter is not None and hasattr(driver_adapter, "pause_safe"):
                    try:
                        driver_adapter.pause_safe()
                    except Exception:
                        pass
                voluntary_to_nest = "Resolveur"
                if suggested == "Sondeur":
                    sondeur_count = max(unknown_screen_escalations, _count_session_sondeur_turns(session_id))
                    unknown_screen_escalations = sondeur_count + 1
                    if sondeur_count < MAX_SONDEUR_ESCALATIONS_PER_TURN:
                        voluntary_to_nest = "Sondeur"
                return HandoffReport(
                    session_id=session_id,
                    seq=next_seq,
                    from_nest="Joueur",
                    # Menu ou ecran inconnu : le Sondeur elucide ses commandes au clavier (plafonne par session).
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
                        "screen_known": bool(_ui_knowledge_brief(img)) if img is not None else None,
                    },
                    summary_md=(
                        f"Escalade volontaire (`{act_name}`, suggestion={suggested}) : {reason}\n"
                        f"Pensée : {decision.get('thought', '')}"
                    ),
                )

            if act_name == "done":
                _report_directive_outcome(True, note="objectif atteint")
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

            if act_name == "dialogue":
                dlg_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
                dlg_ctrl = dlg_mod.DialogueController(
                    backend,
                    max_turns=int(act_args.get("max_turns", 12)),
                    dry_run=dry_run,
                    driver_adapter=driver_adapter,
                    save_name=str(act_args.get("save_name") or "latest"),
                    module_hint=str(last_gs.get("module") or ""),
                )
                dlg_res = dlg_ctrl.run()
                action_history.append({"action": act_name, "args": act_args})
                action_labels.append(f"dialogue({dlg_res.get('status', '')})")
                if dlg_res.get("status") == "STOPPED_BY_USER":
                    return _stopped_report(step_idx)
                continue

            if act_name == "levelup":
                lu_ctrl = LevelUpController(
                    backend,
                    archetype=str(act_args.get("archetype") or "sentinel_balanced"),
                    current_level=int(act_args.get("current_level", 2)),
                    max_steps=int(act_args.get("max_steps", 16)),
                    dry_run=dry_run,
                    driver_adapter=driver_adapter,
                )
                lu_res = lu_ctrl.run()
                action_history.append({"action": act_name, "args": act_args})
                action_labels.append(f"levelup({lu_res.get('status', '')})")
                if lu_res.get("status") == "STOPPED_BY_USER":
                    return _stopped_report(step_idx)
                continue

            # Action de jeu normale
            action_history.append({"action": act_name, "args": act_args})
            action_labels.append(f"{act_name}({act_args.get('key') or act_args.get('target') or act_args.get('name') or ''})")

            # Si chargement d'une sauvegarde, supprimer le declenchement d'auto-save au changement de module
            if act_name == "macro" and str(act_args.get("name", "")).strip().lower() == "load_first_save":
                auto_saver.mark_save_loaded("macro:load_first_save")

            t_act = time.monotonic()
            if driver_adapter is not None and hasattr(driver_adapter, "execute"):
                try:
                    driver_adapter.execute(act_name, act_args)
                    error_count = 0
                except Exception as exc:
                    error_count += 1
                    log_player_event(
                        session_id,
                        {"hop": next_seq, "type": "action_error", "step": step_idx, "action": act_name, "error": str(exc)},
                    )
            elif use_live_driver:
                try:
                    exec_res = _execute_live_action(driver_mod, act_name, act_args, remote_url)
                    error_count = 0
                    if isinstance(exec_res, dict):
                        c_act = str(exec_res.get("combat_log_diff") or "").strip()
                        f_act = str(exec_res.get("feedback_log_diff") or "").strip()
                        if c_act:
                            pending_combat_chunks.append(c_act)
                        if f_act:
                            pending_feedback_chunks.append(f_act)
                    log_player_event(
                        session_id,
                        {"hop": next_seq, "type": "action_done", "step": step_idx, "action": act_name, "action_s": round(time.monotonic() - t_act, 2)},
                    )
                    if act_name == "navigate" and isinstance(exec_res, dict):
                        g_info = exec_res.get("goal") or {}
                        g_tag = str(g_info.get("tag") or "")
                        cur_m = str(last_gs.get("module") or "")
                        fb_nav = str(exec_res.get("feedback_log_diff") or "").lower()
                        if g_tag and "verrouill" in fb_nav:
                            exploration_tracker.mark_locked(cur_m, g_tag)
                        elif g_tag and exec_res.get("stop_reason") == "ARRIVED" and g_info.get("kind") in ("container", "workbench"):
                            exploration_tracker.mark_looted(cur_m, g_tag)
                except Exception as exc:
                    error_count += 1
                    log_player_event(
                        session_id,
                        {"hop": next_seq, "type": "action_error", "step": step_idx, "action": act_name, "error": str(exc)},
                    )

        # Fin du pas : decrementer la fenetre de grace et le TTL de directive Resolveur
        if grace_steps_remaining > 0:
            grace_steps_remaining -= 1
        if directive_ttl_remaining > 0:
            directive_ttl_remaining -= 1
            if directive_ttl_remaining == 0:
                _report_directive_outcome(True, note="directive appliquee sans re-escalade")
                directive = ""

    # En mode campagne continue sans anomalie : passage de tranche direct Joueur -> Joueur (sous-processus neuf, 0 reveil Resolveur inutile)
    if continuous and error_count == 0:
        _report_directive_outcome(True, note="tranche continue terminee sans anomalie")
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
