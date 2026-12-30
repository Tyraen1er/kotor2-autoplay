"""Controleur autonome de montee de niveau KotOR 2 (UI 1024x768).

Charge le plan depuis Regles-Jeu::plan_levelup_choices et pilote les ecrans
(attribut si niveau % 4 == 0, competences, dons, pouvoirs, confirmation) via
clicks, do_scroll, press et wait jusqu'au retour HUD_INGAME ou done.
"""

from __future__ import annotations

import inspect
import json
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

from core.basalt_manager import PLAYER_MAX_TOKENS, encode_pil_image_b64  # noqa: E402
from core import perception
from core.character_progress import CharacterProgress, MEMORY_PROMPT, active_path, load_progress
from core.paths import STOP_REQUEST_PATH  # noqa: E402
from core.specialist_runner import load_nest_module  # noqa: E402
from core.ui_knowledge import UIKnowledge  # noqa: E402

ACTION_REPEAT_BEFORE_PROBE = 3
MAX_SONDEUR_RUNS = 2
MAX_STEPS_PER_STAGE = 12

LEVELUP_SYSTEM_PROMPT = """Tu es le controleur de montee de niveau KotOR 2 (fenetre 1024x768).
Tu recois le plan de build (attribut prioritaire si niveau multiple de 4, competences, dons, pouvoirs) et l'etat/capture HD courant.
Si un bloc "ECRAN CONNU" est fourni, il provient de verifications empiriques sur CE jeu : suis ses touches et regles en priorite.
Retourne UNIQUEMENT un objet JSON strict :
{
  "step": "levelup_open|attributes|skills|feats|powers|confirm|hud_ingame",
  "thought": "raisonnement court",
  "actions": [
    {"action": "click", "args": {"x": 512, "y": 384}},
    {"action": "scroll", "args": {"clicks": -3, "x": 300, "y": 320}},
    {"action": "press", "args": {"key": "enter", "repeat": 1}},
    {"action": "scan_feats", "args": {"count": 12, "direction": "down"}},
    {"action": "macro", "args": {"name": "select_feat"}},
    {"action": "macro", "args": {"name": "recommended_feat"}},
    {"action": "probe", "args": {"objective": "comment interagir avec cet ecran de montee de niveau", "first_key": "tab"}},
    {"action": "wait", "args": {"seconds": 1.0}},
    {"action": "done", "args": {"summary": "Montee de niveau terminee"}}
  ]
}
Regles :
1. Propose 1 a 3 actions precises par tour.
2. Pour `press`, tu peux passer `"repeat": 1..12` afin de repeter une touche en un seul appel.
3. Sur l'ecran des DONS : utilise `scan_feats` pour lire 12 dons d'un coup, puis `up`/`down` (ligne) et `left`/`right` (rangs II/III d'un meme don). `enter` clique `OK` et n'ajoute PAS le don : pour ajouter le don affiche a droite, utilise {"action": "macro", "args": {"name": "select_feat"}} (ou `recommended_feat` en secours), puis `enter` quand `DONS RESTANTS = 0`. Utilise `scroll` pour les listes longues de pouvoirs.
4. Si un ecran ne reagit pas comme attendu, appelle {"action": "probe", "args": {"objective": "...", "first_key": "..."}} pour laisser le Sondeur tester les touches.
5. Des que ui_mode == HUD_INGAME apres validation, retourne immediatement {"action": "done", ...}.
""" + MEMORY_PROMPT


def get_levelup_plan(
    archetype: str = "sentinel_balanced",
    current_level: int = 2,
    ruleset: str = "auto",
) -> dict[str, Any]:
    rules_mod = load_nest_module("Regles-Jeu", "content/tools.py")
    return rules_mod.plan_levelup_choices(
        archetype=archetype,
        current_level=current_level,
        ruleset=ruleset,
    )


class LevelUpController:
    """Pilote la montee de niveau KotOR 2 via l'UI 1024x768."""

    def __init__(
        self,
        backend: Any,
        archetype: str | None = None,
        current_level: int | None = None,
        max_steps: int = 32,
        dry_run: bool = False,
        driver_adapter: Any = None,
        max_probes: int = 8,
        ui_knowledge: UIKnowledge | None = None,
        progress_path: Path | None = None,
    ) -> None:
        self.backend = backend
        if progress_path is None and not dry_run and driver_adapter is None:
            progress_path = active_path()
        memory = load_progress(progress_path)
        profile = memory.get("profile", {})
        if archetype and archetype != profile.get("archetype"):
            memory = {}
        self.plan = get_levelup_plan(
            archetype=archetype or profile.get("archetype") or "sentinel_balanced",
            current_level=current_level or max(2, memory.get("last_level", 1) + 1),
        )
        self.progress_path = progress_path
        self.max_steps = int(max_steps)
        self.dry_run = bool(dry_run)
        self.driver_adapter = driver_adapter
        self.max_probes = max(2, int(max_probes))
        self.ui_knowledge = ui_knowledge

    def _call_backend(self, user_prompt: str, image: Any = None) -> dict[str, Any]:
        mime, image_b64 = encode_pil_image_b64(image)
        sig = inspect.signature(self.backend.chat_json)
        params = sig.parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {
            "system_prompt": LEVELUP_SYSTEM_PROMPT,
            "user_text": user_prompt,
            "image_b64": image_b64,
            "agent_name": "Joueur",
        }
        if "max_tokens" in params or accepts_kw:
            kwargs["max_tokens"] = PLAYER_MAX_TOKENS
        if mime and ("image_mime" in params or accepts_kw):
            kwargs["image_mime"] = mime
        res = self.backend.chat_json(**kwargs)
        return res if isinstance(res, dict) else json.loads(str(res))

    def run(self) -> dict[str, Any]:
        self.progress = CharacterProgress(self.plan, self.progress_path)
        self.progress.resume()
        self.checks: list[dict] = []
        result = self._run()
        result["choices"] = self.progress.record
        result["menu_checks"] = self.checks
        if result.get("status") == "HUD_INGAME":
            result["level_submitted"] = self.progress.finish()
        return result

    def _run(self) -> dict[str, Any]:
        progress = self.progress
        use_live = (not self.dry_run) and (self.driver_adapter is None)
        driver_mod: Any = None
        remote_url: str | None = None
        if use_live:
            import kotor2_driver as driver_mod  # type: ignore[no-redef]

            remote_url = driver_mod.resolve_remote_url("auto")

        ui_knowledge = self.ui_knowledge or getattr(self.driver_adapter, "ui_knowledge", None) or UIKnowledge()
        history: list[str] = []
        last_gs: dict[str, Any] = {}
        sondeur_notes: list[str] = []
        sondeur_runs = 0
        prev_img: Any = None
        last_action_sig = ""
        action_repeat_count = 0
        still_screen_streak = 0
        backend_errors = 0
        pending_contact_sheet: Any = None
        pending_scan_note: str = ""
        previous_menu = None
        rejected = 0

        def _run_sondeur(objective: str, first_key: str = "", step_idx: int = 0) -> None:
            nonlocal sondeur_runs, prev_img
            if STOP_REQUEST_PATH.is_file() or sondeur_runs >= MAX_SONDEUR_RUNS:
                return
            sondeur_runs += 1
            progress.probed = True
            sondeur_mod = load_nest_module("Sondeur", "content/probe_agent.py")
            probe_driver = getattr(self.driver_adapter, "probe_driver", None) if self.driver_adapter is not None else None
            if probe_driver is None and use_live:
                probe_driver = sondeur_mod.LiveProbeDriver(driver_mod, remote_url)
            if probe_driver is None:
                probe_driver = sondeur_mod.DryProbeDriver()
            try:
                res = sondeur_mod.explore_screen(
                    self.backend,
                    objective=objective,
                    probe_driver=probe_driver,
                    knowledge=ui_knowledge,
                    max_probes=self.max_probes,
                    first_key=first_key,
                    session_id=f"levelup_{time.strftime('%Y%m%d_%H%M%S')}_step{step_idx}",
                )
            except Exception as exc:
                history.append(f"Sondeur indisponible ({exc})")
                return
            gained = str(res.get("knowledge_text") or "").strip()
            if res.get("summary"):
                gained = (gained + "\n" if gained else "") + f"Marche a suivre : {res['summary']}"
            if gained:
                sondeur_notes.append(gained)
            prev_img = None

        for step_idx in range(1, self.max_steps + 1):
            if STOP_REQUEST_PATH.is_file():
                return {
                    "ok": False,
                    "steps": step_idx - 1,
                    "status": "STOPPED_BY_USER",
                    "plan": self.plan,
                    "game_state": last_gs,
                    "history": history,
                }

            img: Any = None
            ui_mode = "MODAL_GUI"
            if self.driver_adapter is not None and hasattr(self.driver_adapter, "observe"):
                obs = self.driver_adapter.observe() or {}
                last_gs = dict(obs.get("game_state") or {})
                ui_mode = str(obs.get("ui_mode") or "MODAL_GUI")
                img = obs.get("image")
            elif use_live:
                if step_idx > 1:
                    time.sleep(0.22)
                last_gs = driver_mod.read_game_state()
                try:
                    img = driver_mod.capture_crop_hd(region="full_1024", focus=False, remote_url=remote_url)
                except Exception:
                    img = None
                ui_mode = driver_mod.detect_ui_mode(last_gs, img)
            else:
                last_gs = {"ingame": True, "leader_valid": True}
                ui_mode = "MODAL_GUI"

            if ui_mode == "HUD_INGAME" and step_idx > 1 and not last_gs.get("menu"):
                return {
                    "ok": True,
                    "steps": step_idx,
                    "status": "HUD_INGAME",
                    "plan": self.plan,
                    "game_state": last_gs,
                    "history": history,
                }

            progress.observe(last_gs)
            current_menu = last_gs.get("menu")
            changed_controls = bool(current_menu and current_menu != previous_menu)
            previous_menu = current_menu
            known_text = ""
            if img is not None:
                try:
                    entry, _dist = ui_knowledge.match(img)
                    known_text = UIKnowledge.format_for_prompt(entry)
                    if prev_img is not None and not changed_controls and perception.same_menu_image(prev_img, img):
                        still_screen_streak += 1
                    else:
                        still_screen_streak = 0
                        action_repeat_count = 0
                        if prev_img is not None:
                            sondeur_notes.clear()
                    if (
                        still_screen_streak >= ACTION_REPEAT_BEFORE_PROBE
                        and sondeur_runs < MAX_SONDEUR_RUNS and pending_contact_sheet is None
                    ):
                        if entry is not None and entry.get("id"):
                            ui_knowledge.record_failure(
                                str(entry["id"]),
                                reason=f"levelup_stagnation:{last_action_sig or 'screen_still'}",
                            )
                        _run_sondeur(
                            "Comprendre l'écran de montée et comment valider les choix.\n" + progress.brief(),
                            step_idx=step_idx,
                        )
                        still_screen_streak = 0
                        action_repeat_count = 0
                        continue
                except Exception:
                    pass
                prev_img = img

            state = perception.prompt_state(last_gs)
            prompt_parts = [
                f"PAS LEVELUP : {step_idx}/{self.max_steps} | UI_MODE={ui_mode}",
                f"PLAN MONTEE DE NIVEAU :\n{json.dumps(self.plan, ensure_ascii=False, indent=2)}",
                f"ETAT MOTEUR : {json.dumps(state, ensure_ascii=False, separators=(',', ':'))}",
                progress.brief(),
            ]
            menu = perception.menu_brief(last_gs, ui_mode) if pending_contact_sheet is None else ""
            if menu:
                prompt_parts.append(menu)
            if known_text:
                prompt_parts.append(f"ECRAN CONNU (verifie par le Sondeur) :\n{known_text}")
            if sondeur_notes:
                prompt_parts.append("RAPPORT DU SONDEUR (test empirique sur l'ecran courant) :\n" + sondeur_notes[-1])
            def recapture():
                return driver_mod.capture_crop_hd(region="full_1024", focus=False, remote_url=remote_url)

            sample = perception.motion_sample(recapture) if use_live and current_menu else None
            image_for_llm = img
            if pending_contact_sheet is not None:
                image_for_llm = pending_contact_sheet
                prompt_parts.append(
                    "PLANCHE-CONTACT DU BALAYAGE DES DONS :\n"
                    + pending_scan_note
                    + "\nLis les titres : pour revenir a la ligne `#i (up K)`, envoie `press(up, repeat=K)` suivi de `macro(select_feat)`."
                )
                pending_contact_sheet = None
                pending_scan_note = ""
            prompt_parts.extend(
                [
                    "HISTORIQUE RECENT : " + (", ".join(history[-6:]) if history else "(debut)"),
                    "Retourne uniquement le JSON strict attendu.",
                ]
            )
            user_prompt = "\n\n".join(prompt_parts)
            try:
                if use_live and image_for_llm is None:
                    raise ValueError("Capture du menu indisponible")
                decision = self._call_backend(user_prompt, image=image_for_llm)
                backend_errors = 0
            except Exception as exc:
                backend_errors += 1
                if backend_errors >= 2:
                    return {
                        "ok": False,
                        "steps": step_idx,
                        "status": "BACKEND_ERROR",
                        "error": str(exc),
                        "plan": self.plan,
                        "game_state": last_gs,
                        "history": history,
                    }
                continue
            check = "unchanged"
            peek = driver_mod.read_game_state if use_live else getattr(self.driver_adapter, "peek_state", None)
            if not callable(peek):
                peek = getattr(self.driver_adapter, "read_game_state", None)
            if callable(peek):
                try:
                    raw = peek() or {}
                    after = raw.get("game_state") or raw.get("gs") or raw
                except Exception:
                    after = None

                check = perception.menu_check(last_gs, after, img, recapture if use_live else None, sample)
                if (after and after.get("fresh") and after.get("hud_visible") and not after.get("menu")
                        and last_gs.get("hud_visible") is False):
                    check = "hud_returned"
            self.checks.append({"step": step_idx, "menu_screen": (current_menu or {}).get("screen_id"),
                                "menu_check": check})
            if check not in perception.MENU_OK:
                rejected += 1
                history.append(f"Décision écartée ({check}), réobserver.")
                if rejected == 3 and sondeur_runs < MAX_SONDEUR_RUNS:
                    _run_sondeur("Identifier le panneau actif.\n" + progress.brief(), step_idx=step_idx)
                if rejected >= 6:
                    return {"ok": False, "steps": step_idx, "status": "MENU_UNSTABLE", "plan": self.plan,
                            "game_state": last_gs, "history": history}
                continue
            rejected = 0
            actions = decision.get("actions") or []
            if not isinstance(actions, list):
                actions = []
            lu_step = progress.decide(last_gs, decision, still=still_screen_streak > 0)
            self.checks[-1].update(panel_step=lu_step, no_progress=progress.count)
            if progress.count >= MAX_STEPS_PER_STAGE:
                if not progress.probed and sondeur_runs < MAX_SONDEUR_RUNS:
                    _run_sondeur("Identifier le panneau et la prochaine étape.\n" + progress.brief(), step_idx=step_idx)
                    progress.count = MAX_STEPS_PER_STAGE - 3
                    continue
                return {
                    "ok": False,
                    "steps": step_idx,
                    "status": "STAGE_STUCK",
                    "error": f"Pas de nouvel état après {progress.count} décisions, étape estimée {lu_step!r}.",
                    "plan": self.plan,
                    "game_state": last_gs,
                    "history": history,
                }

            for act in actions[:6]:
                if STOP_REQUEST_PATH.is_file():
                    return {
                        "ok": False,
                        "steps": step_idx,
                        "status": "STOPPED_BY_USER",
                        "plan": self.plan,
                        "game_state": last_gs,
                        "history": history,
                    }
                if not isinstance(act, dict):
                    continue
                name = str(act.get("action") or "").strip().lower()
                args = act.get("args") if isinstance(act.get("args"), dict) else {}
                sig = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                if sig == last_action_sig:
                    action_repeat_count += 1
                else:
                    last_action_sig = sig
                    action_repeat_count = 1
                detail = args.get("name") or args.get("clicks") or args.get("key") or args.get("summary") or ""
                history.append(f"{name}({detail} x{args['repeat']})" if args.get("repeat") else f"{name}({detail})")

                if name == "done":
                    if use_live and (ui_mode != "HUD_INGAME" or current_menu):
                        history.append("Fin refusée, vérifier la validation et le retour au HUD.")
                        break
                    return {
                        "ok": True,
                        "steps": step_idx,
                        "status": "DONE",
                        "summary": str(args.get("summary") or decision.get("thought") or "Montee de niveau terminee."),
                        "plan": self.plan,
                        "game_state": last_gs,
                        "history": history,
                    }

                if name == "probe":
                    if sondeur_runs < MAX_SONDEUR_RUNS:
                        _run_sondeur(
                            str(args.get("objective") or args.get("goal") or "Explorer cet ecran de montee de niveau."),
                            first_key=str(args.get("first_key") or args.get("key") or ""),
                            step_idx=step_idx,
                        )
                    break

                if name == "scan_feats":
                    if self.driver_adapter is not None and hasattr(self.driver_adapter, "execute"):
                        scan_res = self.driver_adapter.execute(name, args)
                    elif use_live:
                        scan_res = driver_mod.scan_list_titles(
                            count=int(args.get("count", 12)),
                            step_key=str(args.get("direction") or args.get("key") or "down"),
                            remote_url=remote_url,
                        )
                    else:
                        scan_res = None
                    if isinstance(scan_res, dict) and scan_res.get("contact_sheet") is not None:
                        pending_contact_sheet = scan_res["contact_sheet"]
                        pending_scan_note = f"{scan_res.get('scanned', 0)} dons balayes."
                    break

                act_res: Any = None
                if self.driver_adapter is not None and hasattr(self.driver_adapter, "execute"):
                    act_res = self.driver_adapter.execute(name, args)
                elif use_live:
                    if name == "macro":
                        act_res = driver_mod.run_ui_macro(str(args.get("name", "")), args=args, remote_url=remote_url)
                    elif name == "click":
                        rx = float(args.get("x", 512))
                        ry = float(args.get("y", 384))
                        if not (0.0 <= rx < 1024.0 and 0.0 <= ry < 768.0):
                            act_res = {"ok": False, "error": "OUT_OF_REFERENCE_BOUNDS", "ref": [rx, ry]}
                        else:
                            act_res = driver_mod.do_click(
                                rx / 1024.0,
                                ry / 768.0,
                                norm=True,
                                double=bool(args.get("double", False)),
                                remote_url=remote_url,
                            )
                    elif name == "scroll":
                        sx = float(args["x"]) if "x" in args and args["x"] is not None else None
                        sy = float(args["y"]) if "y" in args and args["y"] is not None else None
                        if sx is not None and sy is not None:
                            if not (0.0 <= sx < 1024.0 and 0.0 <= sy < 768.0):
                                act_res = {"ok": False, "error": "OUT_OF_REFERENCE_BOUNDS", "ref": [sx, sy]}
                            else:
                                act_res = driver_mod.do_scroll(
                                    int(args.get("clicks", -3)),
                                    x=sx / 1024.0,
                                    y=sy / 768.0,
                                    norm=True,
                                    remote_url=remote_url,
                                )
                        else:
                            act_res = driver_mod.do_scroll(
                                int(args.get("clicks", -3)),
                                remote_url=remote_url,
                            )
                    elif name == "press":
                        key = str(args.get("key") or "").strip()
                        if not key:
                            act_res = {"ok": False, "error": "MISSING_KEY"}
                        else:
                            try:
                                repeat = max(1, min(12, int(args.get("repeat", 1) or 1)))
                            except (TypeError, ValueError):
                                repeat = 1
                            for rep_idx in range(repeat):
                                act_res = driver_mod.do_press(key, remote_url=remote_url)
                                if isinstance(act_res, dict) and (
                                    act_res.get("stopped") is True
                                    or act_res.get("status_code") == 423
                                    or act_res.get("ok") is False
                                ):
                                    break
                                if rep_idx + 1 < repeat:
                                    time.sleep(0.15)
                    elif name == "wait":
                        time.sleep(min(8.0, max(0.2, float(args.get("seconds", 1.0)))))

                if isinstance(act_res, dict) and (
                    act_res.get("stopped") is True
                    or act_res.get("status_code") == 423
                    or str(act_res.get("status") or "").upper() == "STOPPED_BY_USER"
                ):
                    return {
                        "ok": False,
                        "steps": step_idx,
                        "status": "STOPPED_BY_USER",
                        "plan": self.plan,
                        "game_state": last_gs,
                        "history": history,
                    }
                if isinstance(act_res, dict) and act_res.get("ok") is False:
                    break
                progress.sent(last_gs, decision, name, args)

        return {
            "ok": False,
            "steps": self.max_steps,
            "status": "MAX_STEPS_REACHED",
            "plan": self.plan,
            "game_state": last_gs,
            "history": history,
        }
