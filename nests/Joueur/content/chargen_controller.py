"""Controleur autonome de creation de personnage KotOR 2 (Nouvelle partie -> Jeu).

Utilise le build fourni par Regles-Jeu::plan_character_creation_build et pilote
les ecrans successifs en 1024x768 (Nouvelle partie, Sexe/Classe, Personnalise,
Portrait, Attributs, Competences, Dons, Saisie du Nom via type_text, Jouer)
jusqu'a l'entree en jeu (ingame=True, leader_valid=True).

Regle P1 #8 :
- Si des l'observation initiale (avant toute etape hors-jeu observee dans cette
  execution), une partie est deja active (`is_in_game(gs)`), renvoie immediatement
  `{"ok": False, "status": "ALREADY_IN_GAME", ...}` sans envoyer aucune touche ni clic.
- Exige qu'au moins une etape hors-jeu (menu principal / creation) ait ete observee
  pendant la session avant de pouvoir annoncer `INGAME_READY`.
"""

from __future__ import annotations

import inspect
import json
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

from core.basalt_manager import PLAYER_MAX_TOKENS, encode_pil_image_b64  # noqa: E402
from core import procedures, perception
from core.character_progress import CharacterProgress, MEMORY_PROMPT, active_path
from core.handoff import update_relay_status  # noqa: E402
from core.paths import SESSIONS_DIR, STOP_REQUEST_PATH  # noqa: E402
from core.specialist_runner import load_nest_module  # noqa: E402
from core.ui_knowledge import UIKnowledge  # noqa: E402

CHARGEN_JOURNAL_NAME = "chargen.jsonl"
CHARGEN_RESULT_NAME = "chargen_result.json"
MAX_BACKEND_ERRORS = 3
# Stagnation : meme action repetee N fois alors que l'ecran n'a pas bouge (diff central < seuil) -> Sondeur.
ACTION_REPEAT_BEFORE_PROBE = 3
MAX_SONDEUR_RUNS = 4
MAX_MAIN_MENU_SHORTCUTS = 3
MAX_STEPS_PER_STAGE = 18
MAX_EMPTY_DECISIONS = 6
CHARGEN_ALLOWED_ACTIONS = {"procedure", "press", "click", "scroll", "type_text", "macro", "wait", "scan_feats", "probe", "done"}
CHARGEN_ALLOWED_MACROS = {"new_game", "select_feat", "recommended_feat", "recommended_skills", "dismiss_popup"}
ALREADY_IN_GAME_MESSAGE = (
    "Une partie est deja active; utilisez 'autoplay.py run' (option 2) pour reprendre."
)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def is_in_game(gs: dict[str, Any], *, live: bool = False) -> bool:
    """Vrai uniquement sur un etat confirmant qu'une partie est active en jeu (jamais si fresh=False)."""
    if not isinstance(gs, dict):
        return False
    ingame_val = gs.get("ingame") if "ingame" in gs else gs.get("in_game")
    if ingame_val is not True:
        return False
    if gs.get("fresh") is False:
        return False
    if live and gs.get("fresh") is not True:
        return False
    if gs.get("leader_valid") is False:
        return False
    if live and gs.get("leader_valid") is not True:
        return False
    if "leader_valid" not in gs and "fresh" not in gs and not gs.get("module"):
        return False
    return True


def _gs_brief(gs: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(gs, dict):
        return {}
    return {
        k: gs.get(k)
        for k in ("available", "fresh", "ingame", "in_game", "leader_valid", "module", "paused", "combat", "dlg_active")
        if k in gs or k in ("available", "fresh", "ingame", "leader_valid", "module", "paused", "combat", "dlg_active")
    }


CHARGEN_SYSTEM_PROMPT = """Tu pilotes la création du personnage KotOR 2 (1024x768) selon le BUILD CIBLE.
JSON strict {"step":"class_select","thought":"constat bref","actions":[{"action":"press","args":{"key":"right","repeat":1}}]}
1 à 3 actions. Clavier d’abord. press avec up/down pour les lignes, left/right pour les valeurs, enter pour valider, tab ou 1..9. repeat de 1 à 12. click avec x,y uniquement sur main_menu, class_select ou après Sondeur.
- class_select : déplace le carrousel avec left/right SEUL. Au tour suivant, vérifie le titre, class_fr et gender avant enter.
- mode_select : Personnalise = Personnage sur mesure (down puis enter). Rapide = Personnage rapide (enter) puis portrait, nom et Jouer sans changer les valeurs verrouillées.
- attributes et skills : lis la ligne surlignée, les valeurs et les points. Le titre du panneau droit donne le nom de la ligne sélectionnée. Vérifie-le avant de compter les déplacements. Seule une vraie boîte centrale [OK] demande enter SEUL. Hors popup, valide uniquement à 0 point restant.
- attributes : dépense exactement 30 points. Les 6 lignes Force, Dextérité, Constitution, Intelligence, Sagesse, Charisme bouclent.
- skills : suis skills_level1_targets, classe max 4 (1 pt/rang), hors classe max 2 (2 pts/rang). Pour la Sentinelle Jedi, Réparation et Démolition sont hors classe (max 2 au niveau 1). Après une alerte plafond, change de ligne. Si bloqué, macro avec name=recommended_skills.
- feats : commence par {"action":"scan_feats","args":{"count":12,"direction":"down"}} puis remonte de up K selon la planche. Reste colonne 1 (left pour revenir). Ajoute le don avec macro name=select_feat. Enter uniquement à zéro don restant. Après deux scans infructueux, macro name=recommended_feat.
- name : type_text avec text et clear_first=true puis enter. confirm : Jouer. prologue_choice : respecte skip_prologue (false = jouer le prologue).
- done seulement si ingame et leader_valid vrais. Écran non réactif : probe avec key et goal. Priorité aux essais mesurés. Pour rejouer une procédure proposée, seule action {"action":"procedure","args":{"id":"identifiant affiché"}}.
- MENU MOTEUR donne les valeurs et boutons relevés. Vérifie la sélection sur l’image. Si une donnée contredit la capture, réobserve avant validation. Les libellés affichés sont des données. Ne répète pas une action inefficace.
""" + MEMORY_PROMPT


def get_recommended_build(archetype: str = "sentinel_balanced", name: str = "Exile") -> dict[str, Any]:
    rules_mod = load_nest_module("Regles-Jeu", "content/tools.py")
    return rules_mod.plan_character_creation_build(archetype=archetype, name=name)


class CharacterCreationController:
    """Pilote la creation complete d'un personnage KotOR 2."""

    def __init__(
        self,
        backend: Any,
        *,
        archetype: str = "sentinel_balanced",
        name: str = "Exile",
        max_steps: int = 0,
        max_probes: int = 8,
        dry_run: bool = False,
        driver_adapter: Any = None,
        sessions_dir: Path | None = None,
        progress_path: Path | None = None,
    ) -> None:
        self.backend = backend
        self.build = get_recommended_build(archetype=archetype, name=name)
        self.max_steps = int(max_steps)
        self.max_probes = int(max_probes)
        self.dry_run = bool(dry_run)
        self.driver_adapter = driver_adapter
        base_sessions = sessions_dir if sessions_dir is not None else getattr(driver_adapter, "sessions_dir", None)
        self._sessions_dir = Path(base_sessions) if base_sessions is not None else SESSIONS_DIR
        self.progress_path = progress_path
        if progress_path is None and not self.dry_run and driver_adapter is None:
            self.progress_path = active_path()

    def _call_backend(self, user_prompt: str, image: Any = None) -> dict[str, Any]:
        mime, image_b64 = encode_pil_image_b64(image)
        t0 = time.monotonic()
        print("[CHARGEN] Appel Mistral Vision en cours...", flush=True)
        sig = inspect.signature(self.backend.chat_json)
        params = sig.parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {
            "system_prompt": CHARGEN_SYSTEM_PROMPT,
            "user_text": user_prompt,
            "image_b64": image_b64,
            "agent_name": "Joueur",
        }
        if "max_tokens" in params or accepts_kw:
            kwargs["max_tokens"] = PLAYER_MAX_TOKENS
        if mime and ("image_mime" in params or accepts_kw):
            kwargs["image_mime"] = mime
        res = self.backend.chat_json(**kwargs)
        print(f"[CHARGEN] Reponse Mistral recue en {time.monotonic() - t0:.1f}s", flush=True)
        return res if isinstance(res, dict) else json.loads(str(res))

    def run(self) -> dict[str, Any]:
        """Lance la creation ; trace chaque evenement dans logs/sessions/chargen_<horodatage>/ et renvoie le resultat."""
        self.session_dir = self._sessions_dir / f"chargen_{time.strftime('%Y%m%d_%H%M%S')}"
        self._log_path = self.session_dir / CHARGEN_JOURNAL_NAME
        print(f"[CHARGEN] Journal : {self._log_path}", flush=True)
        try:
            update_relay_status(
                active_agent="Joueur:chargen",
                session_id=self.session_dir.name,
                lock_held=(not self.dry_run) and (self.driver_adapter is None),
            )
        except Exception:
            pass
        self.progress = CharacterProgress(self.build, self.progress_path, creation=True)
        self.progress.resume()
        result = self._run()
        result["choices"] = self.progress.record
        if result.get("ok") and result.get("status") in ("INGAME_READY", "DONE"):
            self.progress.finish()
        try:
            self.session_dir.mkdir(parents=True, exist_ok=True)
            (self.session_dir / CHARGEN_RESULT_NAME).write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass
        return result

    def _log(self, event: str, **payload: Any) -> None:
        """Ajoute une ligne JSON au journal de la creation (best-effort, jamais bloquant)."""
        if getattr(self, "_log_path", None) is None:
            return
        try:
            self.session_dir.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {"ts": _now_iso(), "event": event, **payload},
                        ensure_ascii=False,
                        default=str,
                    )
                    + "\n"
                )
        except Exception:
            pass

    def _run(self) -> dict[str, Any]:
        use_live = (not self.dry_run) and (self.driver_adapter is None)
        self._log("start", live=use_live, dry_run=self.dry_run, max_steps=self.max_steps, build=self.build)
        driver_mod: Any = None
        remote_url: str | None = None
        observed_out_of_game = False

        if use_live:
            import kotor2_driver as driver_mod  # type: ignore[no-redef]
            import requests

            remote_url = driver_mod.resolve_remote_url("auto")
            # 1. Verifier si KotOR 2 tourne ; sinon le lancer automatiquement via le driver
            win = None
            if remote_url:
                st = requests.get(f"{remote_url}/status", timeout=5).json()
                win = st.get("window")
            else:
                win = driver_mod.find_kotor2_window()

            self._log("observe_start", window=win, remote_url=remote_url)
            if not win:
                print("[CHARGEN] KotOR 2 ferme : lancement via Steam / driver...", flush=True)
                self._log("launch_game")
                if remote_url:
                    r = requests.post(f"{remote_url}/launch", json={"timeout": 60.0, "min_width": 800}, timeout=70)
                    r.raise_for_status()
                else:
                    import os

                    os.startfile("steam://rungameid/208580")  # type: ignore[attr-defined]
                time.sleep(2.5)
                print("[CHARGEN] Attente du menu principal (passage des intros)...", flush=True)
                # Passer les videos d'intro Aspyr jusqu'au menu principal
                deadline = time.monotonic() + 45.0
                while time.monotonic() < deadline and not STOP_REQUEST_PATH.is_file():
                    try:
                        img_wait = driver_mod.do_capture(grid=False, focus=True, remote_url=remote_url)
                        if driver_mod.is_main_menu_image(img_wait):
                            observed_out_of_game = True
                            # Laisser la scene 3D du menu principal et DirectInput8 se stabiliser (3.0 s)
                            t_settle = time.monotonic() + 3.0
                            while time.monotonic() < t_settle and not STOP_REQUEST_PATH.is_file():
                                time.sleep(0.1)
                            break
                        driver_mod.do_press("enter", hold=0.08, remote_url=remote_url)
                    except Exception:
                        pass
                    time.sleep(1.2)

        history: list[str] = []
        last_gs: dict[str, Any] = {}
        backend_errors = 0
        ui_knowledge = getattr(self.driver_adapter, "ui_knowledge", None) or UIKnowledge()
        sondeur_notes: list[str] = []
        sondeur_runs = 0
        prev_img: Any = None
        last_action_sig = ""
        action_repeat_count = 0
        still_screen_streak = 0
        main_menu_shortcut_tries = 0
        mouse_unlocked = False
        pending_contact_sheet: Any = None
        pending_scan_note: str = ""
        progress = self.progress
        rejected = 0
        previous_menu = None
        empty_decision_streak = 0
        has_confirmed_play = False
        loading_waits = 0
        intro_skips = 0
        consecutive_stage_enters = 0
        last_enter_stage = ""
        stage_guard_note = ""

        def _run_sondeur(objective: str, first_key: str = "", step_idx: int = 0) -> None:
            nonlocal sondeur_runs, prev_img, mouse_unlocked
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
            self._log("sondeur_start", step=step_idx, objective=objective, first_key=first_key)
            try:
                res = sondeur_mod.explore_screen(
                    self.backend,
                    objective=objective,
                    probe_driver=probe_driver,
                    knowledge=ui_knowledge,
                    max_probes=self.max_probes,
                    first_key=first_key,
                    session_id=f"chargen_{time.strftime('%Y%m%d_%H%M%S')}_step{step_idx}",
                )
            except Exception as exc:
                self._log("sondeur_error", step=step_idx, error=str(exc))
                return
            if str(res.get("status") or "").strip().upper() != "NO_SCREEN":
                mouse_unlocked = True
            self._log(
                "sondeur_end",
                step=step_idx,
                status=res.get("status"),
                probes=res.get("probes"),
                learned=res.get("learned"),
                history=res.get("history"),
            )
            gained = str(res.get("knowledge_text") or "").strip()
            if res.get("summary"):
                gained = (gained + "\n" if gained else "") + f"Marche a suivre : {res['summary']}"
            if gained:
                sondeur_notes.append(gained)
            prev_img = None

        step_idx = 0
        while self.max_steps <= 0 or step_idx < self.max_steps:
            step_idx += 1
            if STOP_REQUEST_PATH.is_file():
                self._log("stop", step=step_idx)
                return {
                    "ok": False,
                    "steps": step_idx - 1,
                    "status": "STOPPED_BY_USER",
                    "build": self.build,
                    "game_state": last_gs,
                    "history": history,
                }
            img: Any = None
            ui_mode = "CHARGEN"
            if self.driver_adapter is not None and hasattr(self.driver_adapter, "observe"):
                obs = self.driver_adapter.observe() or {}
                last_gs = dict(obs.get("game_state") or obs.get("gs") or {})
                ui_mode = str(obs.get("ui_mode") or "CHARGEN")
                img = obs.get("image")
            elif use_live:
                if step_idx > 1:
                    time.sleep(0.22)  # Laisser passer un cycle de publication du menu après l'entrée.
                last_gs = driver_mod.read_game_state()
                try:
                    img = driver_mod.capture_crop_hd(region="full_1024", focus=False, remote_url=remote_url)
                except Exception:
                    img = None
                ui_mode = driver_mod.detect_ui_mode(last_gs, img)
            else:
                last_gs = {"fresh": False, "ingame": False, "leader_valid": False, "module": ""}
                ui_mode = "MAIN_MENU" if step_idx == 1 else "CHARGEN"

            currently_in_game = is_in_game(last_gs, live=use_live)
            self._log(
                "step",
                step=step_idx,
                max_steps=self.max_steps,
                ui_mode=ui_mode,
                observed_out_of_game=observed_out_of_game,
                game_state=_gs_brief(last_gs),
                menu_screen=(last_gs.get("menu") or {}).get("screen_id"),
                menu_age_s=last_gs.get("menu_age_s"),
            )

            # P1 #8 : si une partie est deja ouverte avant toute etape hors-jeu observee -> ALREADY_IN_GAME (0 touche/clic)
            if currently_in_game:
                if not observed_out_of_game:
                    active_mod = str(last_gs.get("module") or "")
                    self._log(
                        "already_in_game",
                        step=step_idx,
                        module=active_mod,
                        game_state=_gs_brief(last_gs),
                    )
                    return {
                        "ok": False,
                        "steps": 0,
                        "status": "ALREADY_IN_GAME",
                        "module": active_mod,
                        "message": ALREADY_IN_GAME_MESSAGE,
                        "build": self.build,
                        "game_state": last_gs,
                        "history": history,
                    }
                self._log("ingame_ready", step=step_idx, game_state=_gs_brief(last_gs))
                return {
                    "ok": True,
                    "steps": step_idx,
                    "status": "INGAME_READY",
                    "build": self.build,
                    "game_state": last_gs,
                    "history": history,
                }

            # Une etape hors-jeu reelle (menu principal ou creation, hors simple chargement initial) a ete observee
            if ui_mode.strip().upper() not in ("LOADING", "HUD_INGAME", "DIALOGUE", "DIALOGUE_OR_CUTSCENE"):
                observed_out_of_game = True

            if ui_mode == "MAIN_MENU" and (last_gs.get("menu") or {}).get("screen_id") in (None, "mainmenu_p"):
                if progress.record["observed"] or progress.record["submitted"] or progress.record.get("last_enter"):
                    progress.reset()
                    progress.checkpoint()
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
                            mouse_unlocked = False
                    if (
                        still_screen_streak >= ACTION_REPEAT_BEFORE_PROBE
                        and sondeur_runs < MAX_SONDEUR_RUNS
                        and pending_contact_sheet is None
                    ):
                        if entry is not None and entry.get("id"):
                            ui_knowledge.record_failure(
                                str(entry["id"]),
                                reason=f"chargen_stagnation:{last_action_sig or 'screen_still'}",
                            )
                        self._log("stagnation", step=step_idx, action=last_action_sig, count=max(still_screen_streak, action_repeat_count))
                        _run_sondeur(
                            "Comprendre l'écran de création affiché et comment avancer.\n" + progress.brief(),
                            step_idx=step_idx,
                        )
                        still_screen_streak = 0
                        action_repeat_count = 0
                        continue
                    if (
                        still_screen_streak >= 6
                        and sondeur_runs >= MAX_SONDEUR_RUNS
                    ):
                        self._log(
                            "stagnation_give_up",
                            step=step_idx,
                            ui_mode=ui_mode,
                            still_screen_streak=still_screen_streak,
                            sondeur_runs=sondeur_runs,
                            action=last_action_sig,
                        )
                        return {
                            "ok": False,
                            "steps": step_idx,
                            "status": "STUCK_UNRESOLVED",
                            "error": f"Ecran {ui_mode} immobile apres {still_screen_streak} pas consecutifs.",
                            "build": self.build,
                            "game_state": last_gs,
                            "history": history,
                        }
                except Exception as exc:
                    self._log("knowledge_error", step=step_idx, error=str(exc))
                prev_img = img

            # Court-circuit 0-LLM sur ecran de chargement noir (LOADING) et videos BIK d'intro apres validation Jouer
            if use_live and ui_mode == "LOADING" and loading_waits < 45:
                loading_waits += 1
                still_screen_streak = 0
                self._log("loading_wait", step=step_idx, count=loading_waits)
                time.sleep(2.0)
                continue
            if ui_mode != "LOADING":
                loading_waits = 0
            if use_live and ui_mode == "DIALOGUE_OR_CUTSCENE" and has_confirmed_play and intro_skips < 10:
                intro_skips += 1
                self._log("intro_cutscene_skip", step=step_idx, count=intro_skips)
                try:
                    driver_mod.do_press("enter", hold=0.08, remote_url=remote_url)
                except Exception:
                    pass
                time.sleep(1.5)
                continue

            # Raccourci deterministe sur le menu principal (borne a 2 essais max pour ne jamais boucler a l'infini)
            if (ui_mode != "MAIN_MENU" or
                    (last_gs.get("menu") or {}).get("screen_id") not in (None, "mainmenu_p")):
                main_menu_shortcut_tries = 0
            elif use_live and main_menu_shortcut_tries < MAX_MAIN_MENU_SHORTCUTS:
                main_menu_shortcut_tries += 1
                client_size = [img.width, img.height] if img is not None else [1024, 768]
                print(
                    f"[CHARGEN] Pas {step_idx}/{self.max_steps} | MAIN_MENU detecte -> macro new_game directe "
                    f"(essai {main_menu_shortcut_tries}/{MAX_MAIN_MENU_SHORTCUTS}, fenetre={client_size[0]}x{client_size[1]})",
                    flush=True,
                )
                self._log(
                    "main_menu_shortcut",
                    step=step_idx,
                    macro="new_game",
                    attempt=main_menu_shortcut_tries,
                    client_size=client_size,
                )
                try:
                    if main_menu_shortcut_tries == 1:
                        m_res = driver_mod.run_ui_macro("new_game", args={"client_size": client_size}, remote_url=remote_url)
                        self._log("main_menu_shortcut_done", step=step_idx, attempt=1, result=m_res)
                        history.append("macro(new_game)")
                    elif main_menu_shortcut_tries == 2:
                        # 2e essai : clic d'amorcage neutre (WM_MOUSEACTIVATE / DirectInput8) puis centre BTN_NEWGAME (620, 355)
                        px = round(40 * client_size[0] / 1024.0)
                        py = round(40 * client_size[1] / 768.0)
                        driver_mod.do_click(px, py, hold=0.06, remote_url=remote_url)
                        time.sleep(0.4)
                        sx = round(620 * client_size[0] / 1024.0)
                        sy = round(355 * client_size[1] / 768.0)
                        c_res = driver_mod.do_click(sx, sy, hold=0.14, remote_url=remote_url)
                        time.sleep(2.0)
                        self._log("main_menu_shortcut_done", step=step_idx, attempt=2, result=c_res)
                        history.append(f"click({sx},{sy})")
                    else:
                        sx = round(620 * client_size[0] / 1024.0)
                        sy = round(360 * client_size[1] / 768.0)
                        c_res = driver_mod.do_click(sx, sy, hold=0.14, remote_url=remote_url)
                        time.sleep(2.0)
                        self._log("main_menu_shortcut_done", step=step_idx, attempt=main_menu_shortcut_tries, result=c_res)
                        history.append(f"click({sx},{sy})")
                except Exception as exc:
                    history.append(f"macro(new_game:ERREUR:{exc})")
                    self._log("action_error", step=step_idx, action="macro", error=str(exc))
                continue
            elif use_live and main_menu_shortcut_tries == MAX_MAIN_MENU_SHORTCUTS:
                main_menu_shortcut_tries += 1
                self._log("main_menu_shortcut_exhausted", step=step_idx, attempts=MAX_MAIN_MENU_SHORTCUTS)

            step_label = f"{step_idx}/{self.max_steps}" if self.max_steps > 0 else f"{step_idx}"
            if str(self.build.get("creation_mode") or "").lower() == "rapide":
                prompt_build = {
                    k: self.build[k]
                    for k in ("archetype", "ruleset", "creation_mode", "gender", "class_fr", "class_en", "name", "skip_prologue")
                    if k in self.build
                }
            else:
                prompt_build = self.build
            mouse_allowed_now = mouse_unlocked or ui_mode == "MAIN_MENU"
            # #5 : placer le bloc stable (BUILD CIBLE) en debut de prompt utilisateur pour maximiser le prompt-cache Basalt,
            # et les champs variables par pas a la fin.
            prompt_parts = [
                f"BUILD CIBLE :\n{json.dumps(prompt_build, ensure_ascii=False, separators=(',', ':'))}",
                f"PAS CREATION : {step_label} | UI_MODE={ui_mode} | SOURIS={'autorisee' if mouse_allowed_now else 'bloquee (clavier uniquement, sauf class_select)'}",
                f"ETAT MOTEUR : {json.dumps(_gs_brief(last_gs), ensure_ascii=False)}",
                progress.brief(),
                "HISTORIQUE RECENT : " + (", ".join(history[-6:]) if history else "(debut)"),
            ]
            if known_text:
                prompt_parts.append(f"ECRAN CONNU (effets de touches deja mesures sur cet ecran) :\n{known_text}")
            if sondeur_notes:
                prompt_parts.append("RAPPORT DU SONDEUR (test empirique sur l'ecran courant) :\n" + sondeur_notes[-1])
            if stage_guard_note:
                prompt_parts.append(f"ALERTE CONTROLEUR :\n{stage_guard_note}")
                stage_guard_note = ""
            menu = perception.menu_brief(last_gs, ui_mode) if pending_contact_sheet is None else ""
            if menu:
                prompt_parts.append(menu)
            elif use_live and pending_contact_sheet is None:
                hint = perception.ocr_hint(img)
                if hint:
                    prompt_parts.append(hint)
                    self._log("ocr", step=step_idx, hint=hint)
            def recapture():
                return driver_mod.capture_crop_hd(region="full_1024", focus=False, remote_url=remote_url)

            sample = perception.motion_sample(recapture) if use_live and current_menu else None
            image_for_llm = img
            if pending_contact_sheet is not None:
                image_for_llm = pending_contact_sheet
                prompt_parts.append(
                    "PLANCHE-CONTACT DU BALAYAGE DES DONS (image ci-jointe) :\n"
                    + pending_scan_note
                    + "\nLis les titres sur la planche : si le don cible y figure a la ligne `#i (up K)`, "
                    "renvoie `press(up, repeat=K)` suivi de `macro(select_feat)` (jamais `press(right)` ni `enter` avant que DONS RESTANTS soit 0). "
                    "S'il n'y figure pas, relance `scan_feats` ou utilise `macro(recommended_feat)`."
                )
                pending_contact_sheet = None
                pending_scan_note = ""
            prompt_parts.append("Retourne uniquement le JSON strict attendu.")
            user_prompt = "\n\n".join(prompt_parts)
            t_call = time.monotonic()
            try:
                if use_live and image_for_llm is None:
                    raise ValueError("Capture du menu indisponible")
                decision = self._call_backend(user_prompt, image=image_for_llm)
            except Exception as exc:
                backend_errors += 1
                self._log("backend_error", step=step_idx, ui_mode=ui_mode, error=str(exc), consecutive=backend_errors)
                if backend_errors >= MAX_BACKEND_ERRORS:
                    self._log("backend_give_up", step=step_idx, error=str(exc))
                    return {
                        "ok": False,
                        "steps": step_idx,
                        "status": "BACKEND_ERROR",
                        "error": str(exc),
                        "build": self.build,
                        "game_state": last_gs,
                        "history": history,
                    }
                time.sleep(2.0)
                continue
            backend_errors = 0
            # Re-observation legere post-inference : si la partie vient d'entrer en jeu pendant l'appel LLM,
            # ne pas appliquer des touches de creation de personnage sur le HUD.
            post_gs = None
            if use_live:
                try:
                    post_gs = driver_mod.read_game_state()
                    if is_in_game(post_gs, live=True) and observed_out_of_game:
                        last_gs = post_gs
                        self._log("post_llm_ingame_detected", step=step_idx, game_state=_gs_brief(post_gs))
                        continue
                except Exception:
                    pass
            elif self.driver_adapter is not None:
                for _peek_fn in ("peek_state", "read_game_state"):
                    if hasattr(self.driver_adapter, _peek_fn):
                        try:
                            post_raw = getattr(self.driver_adapter, _peek_fn)() or {}
                            post_gs = dict(post_raw.get("game_state") or post_raw.get("gs") or post_raw)
                            if is_in_game(post_gs, live=False) and observed_out_of_game:
                                last_gs = post_gs
                                self._log("post_llm_ingame_detected", step=step_idx, game_state=_gs_brief(post_gs))
                                break
                        except Exception:
                            pass

            if post_gs is not None and observed_out_of_game and is_in_game(post_gs, live=use_live):
                continue

            check = "unchanged"
            if use_live or post_gs is not None:
                check = perception.menu_check(last_gs, post_gs, img, recapture if use_live else None, sample)
            if check not in perception.MENU_OK:
                rejected += 1
                self._log("stale_decision_discarded", step=step_idx, reason=check,
                          before=(last_gs.get("menu") or {}).get("screen_id"),
                          after=((post_gs or {}).get("menu") or {}).get("screen_id"))
                if rejected == 3 and sondeur_runs < MAX_SONDEUR_RUNS:
                    _run_sondeur("Identifier le menu actif après changements répétés.\n" + progress.brief(), step_idx=step_idx)
                if rejected >= 6:
                    return {"ok": False, "steps": step_idx, "status": "MENU_UNSTABLE", "build": self.build,
                            "game_state": last_gs, "history": history}
                continue
            rejected = 0
            actions = decision.get("actions") or []
            if not isinstance(actions, list):
                actions = []
            if not actions:
                empty_decision_streak += 1
                self._log("empty_decision", step=step_idx, streak=empty_decision_streak)
                if empty_decision_streak == 3 and sondeur_runs < MAX_SONDEUR_RUNS:
                    _run_sondeur("Identifier le panneau et les actions possibles.\n" + progress.brief(), step_idx=step_idx)
                if empty_decision_streak >= MAX_EMPTY_DECISIONS:
                    self._log("empty_decision_give_up", step=step_idx, streak=empty_decision_streak)
                    return {
                        "ok": False,
                        "steps": step_idx,
                        "status": "EMPTY_DECISION_LOOP",
                        "error": f"{empty_decision_streak} reponses vides consecutives sans action.",
                        "build": self.build,
                        "game_state": last_gs,
                        "history": history,
                    }
                continue
            empty_decision_streak = 0
            model_step = progress.decide(last_gs, decision, still=still_screen_streak > 0)
            self._log(
                "decision",
                step=step_idx,
                ui_mode=ui_mode,
                model_step=decision.get("step"),
                panel_step=model_step,
                no_progress=progress.count,
                menu_check=check,
                observed_choice=progress.record["observed"].get(model_step),
                thought=decision.get("thought"),
                actions=actions,
                backend_s=round(time.monotonic() - t_call, 1),
                profile=getattr(self.backend, "last_profile", {}),
                vision=image_for_llm is not None,
                menu_screen=(last_gs.get("menu") or {}).get("screen_id") if menu else None,
                menu_tick=last_gs.get("menu_tick") if menu else None,
            )
            print(
                f"[CHARGEN] Pas {step_idx}/{self.max_steps} | mode={ui_mode} | step={decision.get('step')} | actions={actions}",
                flush=True,
            )

            def _is_enter_press(item: Any) -> bool:
                if not isinstance(item, dict):
                    return False
                a_dict = item.get("args") if isinstance(item.get("args"), dict) else {}
                return (
                    str(item.get("action") or "").strip().lower() == "press"
                    and str(a_dict.get("key") or "").strip().lower() in ("enter", "return")
                )

            def _is_arrow_press(item: Any) -> bool:
                if not isinstance(item, dict):
                    return False
                a_dict = item.get("args") if isinstance(item.get("args"), dict) else {}
                return (
                    str(item.get("action") or "").strip().lower() == "press"
                    and str(a_dict.get("key") or "").strip().lower() in ("up", "down", "left", "right")
                )

            def _is_pure_validation(acts: list[Any]) -> bool:
                if not acts or not isinstance(acts[0], dict):
                    return False
                first_act = str(acts[0].get("action") or "").strip().lower()
                if first_act == "done":
                    return True
                return len(acts) == 1 and _is_enter_press(acts[0])

            if model_step in ("confirm", "prologue_choice", "ingame"):
                has_confirmed_play = True
            if progress.count >= MAX_STEPS_PER_STAGE and not (
                progress.count == MAX_STEPS_PER_STAGE and _is_pure_validation(actions)
            ):
                if not progress.probed and sondeur_runs < MAX_SONDEUR_RUNS:
                    _run_sondeur(
                        "Identifier l'étape active et le moyen de poursuivre sans refaire les choix.\n" + progress.brief(),
                        step_idx=step_idx,
                    )
                    progress.count = MAX_STEPS_PER_STAGE - 3
                    continue
                self._log("stage_stuck_give_up", step=step_idx, model_step=model_step, stage_count=progress.count)
                return {
                    "ok": False,
                    "steps": step_idx,
                    "status": "STAGE_STUCK",
                    "error": f"Pas de nouvel état après {progress.count} décisions, étape estimée {model_step!r}.",
                    "build": self.build,
                    "game_state": last_gs,
                    "history": history,
                }

            # Garde class_select : ne jamais combiner deplacement (left/right) et validation (enter) dans le meme tour
            if model_step == "class_select" and actions:
                has_lr = any(
                    isinstance(a, dict)
                    and str(a.get("action") or "").strip().lower() == "press"
                    and str((a.get("args") if isinstance(a.get("args"), dict) else {}).get("key") or "").strip().lower()
                    in ("left", "right")
                    for a in actions
                )
                has_ent = any(_is_enter_press(a) for a in actions)
                if has_lr and has_ent:
                    actions = [a for a in actions if not _is_enter_press(a)][:1]
                    stage_guard_note = (
                        "Sur class_select, ne combine JAMAIS left/right avec enter dans le meme tour : "
                        "verifie d'abord la classe et le sexe affiches sur la capture suivante avant d'envoyer enter."
                    )
                    self._log("class_select_guard", step=step_idx, dropped_enter=True)
                    history.append("guard(drop_class_select_enter)")

            # Garde anti-boucle `enter` sur attributes/skills (Mistral confond le panneau de description droit avec une infobulle)
            if model_step in ("attributes", "skills"):
                if last_enter_stage != model_step:
                    consecutive_stage_enters = 0
                    last_enter_stage = model_step
                has_leading_enter = bool(actions) and _is_enter_press(actions[0])
                has_following_arrows = len(actions) > 1 and any(_is_arrow_press(a) for a in actions[1:])
                if has_leading_enter and has_following_arrows:
                    stage_guard_note = (
                        "L'encadre a droite sur attributes/skills est un panneau de description PERMANENT, pas une infobulle. "
                        "Ne presse JAMAIS `enter` avant des fleches : ferme une vraie popup [ OK ] avec `enter` SEUL."
                    )
                    if consecutive_stage_enters >= 1:
                        actions = actions[1:]
                        self._log("enter_loop_guard", step=step_idx, model_step=model_step, dropped_leading_enter=True)
                        history.append("guard(drop_redundant_enter)")
                    else:
                        actions = [actions[0]]
                        self._log("enter_loop_guard", step=step_idx, model_step=model_step, truncated_after_enter=True)
                        history.append("guard(enter_alone_first)")
                if any(_is_enter_press(a) for a in actions):
                    consecutive_stage_enters += 1
                else:
                    consecutive_stage_enters = 0
            else:
                consecutive_stage_enters = 0
                last_enter_stage = ""

            for act in actions[:6]:
                if STOP_REQUEST_PATH.is_file():
                    self._log("stop", step=step_idx)
                    return {
                        "ok": False,
                        "steps": step_idx,
                        "status": "STOPPED_BY_USER",
                        "build": self.build,
                        "game_state": last_gs,
                        "history": history,
                    }
                if not isinstance(act, dict):
                    continue
                name = str(act.get("action") or "").strip().lower()
                args = act.get("args") if isinstance(act.get("args"), dict) else {}
                _hist_arg = str(args.get("name") or args.get("text") or args.get("key") or "")
                _hist_rep = args.get("repeat")
                if name == "press" and _hist_rep not in (None, 1, "1"):
                    history.append(f"{name}({_hist_arg} x{_hist_rep})")
                else:
                    history.append(f"{name}({_hist_arg})")

                if name == "probe":
                    if sondeur_runs >= MAX_SONDEUR_RUNS:
                        history[-1] = "probe_refuse(budget Sondeur epuise)"
                        self._log("sondeur_budget_exhausted", step=step_idx, sondeur_runs=sondeur_runs)
                        continue
                    _run_sondeur(
                        str(args.get("goal") or args.get("objective") or "Comprendre l'ecran de creation affiche et comment agir dessus au clavier."),
                        first_key=str(args.get("key") or args.get("first_key") or ""),
                        step_idx=step_idx,
                    )
                    self._log("action_done", step=step_idx, action=name)
                    break

                if name == "scan_feats":
                    t_scan = time.monotonic()
                    self._log("action", step=step_idx, ui_mode=ui_mode, action=name, args=args)
                    try:
                        if self.driver_adapter is not None and hasattr(self.driver_adapter, "execute"):
                            scan_res = self.driver_adapter.execute(name, args)
                        elif use_live:
                            scan_res = driver_mod.scan_list_titles(
                                count=int(args.get("count", 12)),
                                step_key=str(args.get("direction") or args.get("key") or "down"),
                                remote_url=remote_url,
                            )
                        else:
                            scan_res = {"ok": True, "scanned": 0, "step_key": "down", "contact_sheet": None}
                        if isinstance(scan_res, dict) and scan_res.get("stopped"):
                            self._log("stop", step=step_idx)
                            return {
                                "ok": False,
                                "steps": step_idx,
                                "status": "STOPPED_BY_USER",
                                "build": self.build,
                                "game_state": last_gs,
                                "history": history,
                            }
                        if isinstance(scan_res, dict) and scan_res.get("contact_sheet") is not None:
                            pending_contact_sheet = scan_res["contact_sheet"]
                            pending_scan_note = (
                                f"{scan_res.get('scanned', 0)} dons balayes (direction={scan_res.get('step_key', 'down')})."
                            )
                            prev_img = scan_res.get("last_image") or prev_img
                        self._log(
                            "action_done",
                            step=step_idx,
                            action=name,
                            scanned=(scan_res or {}).get("scanned") if isinstance(scan_res, dict) else None,
                            action_s=round(time.monotonic() - t_scan, 2),
                        )
                    except Exception as exc:
                        history[-1] = f"{name}(ERREUR: {exc})"
                        self._log("action_error", step=step_idx, action=name, error=str(exc), action_s=round(time.monotonic() - t_scan, 2))
                    break

                if name == "done":
                    if not (is_in_game(last_gs, live=use_live) and observed_out_of_game):
                        history[-1] = "done_refuse(hors partie)"
                        self._log("done_refused", step=step_idx, ui_mode=ui_mode, game_state=_gs_brief(last_gs))
                        break
                    self._log("done", step=step_idx, game_state=_gs_brief(last_gs))
                    return {
                        "ok": True,
                        "steps": step_idx,
                        "status": "DONE",
                        "summary": str(args.get("summary") or decision.get("thought") or "Personnage cree."),
                        "build": self.build,
                        "game_state": last_gs,
                        "history": history,
                    }

                if name not in CHARGEN_ALLOWED_ACTIONS:
                    history[-1] = f"{name}_refuse(action inconnue)"
                    self._log("action_error", step=step_idx, action=name, error="UNKNOWN_ACTION")
                    break

                if name == "macro":
                    m_name = str(args.get("name") or "").strip().lower()
                    if m_name not in CHARGEN_ALLOWED_MACROS:
                        history[-1] = f"macro_refuse({m_name})"
                        self._log("action_error", step=step_idx, action=name, error=f"DISALLOWED_MACRO:{m_name}")
                        break

                if name == "press" and not str(args.get("key") or "").strip():
                    history[-1] = "press_refuse(missing_key)"
                    self._log("action_error", step=step_idx, action=name, error="MISSING_KEY")
                    break

                if use_live and name in ("click", "scroll") and not mouse_unlocked and model_step != "class_select" and ui_mode != "MAIN_MENU":
                    history[-1] = f"{name}_refuse(clavier d'abord: utilise press, scan_feats, macro ou probe)"
                    self._log("mouse_refused", step=step_idx, ui_mode=ui_mode, action=name, args=args)
                    continue

                t_act = time.monotonic()
                self._log("action", step=step_idx, ui_mode=ui_mode, action=name, args=args)
                act_res: Any = None
                try:
                    if name == "procedure":
                        pilot = getattr(self.driver_adapter, "probe_driver", None)
                        if use_live:
                            probe = load_nest_module("Sondeur", "content/probe_agent.py")
                            pilot = probe.LiveProbeDriver(driver_mod, remote_url)
                        act_res = procedures.replay(ui_knowledge, args.get("id"), ui_mode, pilot)
                    elif self.driver_adapter is not None and hasattr(self.driver_adapter, "execute"):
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
                            sx_raw = args.get("x")
                            sy_raw = args.get("y")
                            if sx_raw is not None and sy_raw is not None:
                                rx, ry = float(sx_raw), float(sy_raw)
                                if not (0.0 <= rx < 1024.0 and 0.0 <= ry < 768.0):
                                    act_res = {"ok": False, "error": "OUT_OF_REFERENCE_BOUNDS", "ref": [rx, ry]}
                                else:
                                    act_res = driver_mod.do_scroll(
                                        int(args.get("clicks", -3)),
                                        x=rx / 1024.0,
                                        y=ry / 768.0,
                                        norm=True,
                                        remote_url=remote_url,
                                    )
                            else:
                                act_res = driver_mod.do_scroll(
                                    int(args.get("clicks", -3)),
                                    remote_url=remote_url,
                                )
                        elif name == "press":
                            rep_cnt = min(12, max(1, int(args.get("repeat", 1))))
                            delay_s = max(0.03, min(0.5, float(args.get("delay", 0.09))))
                            act_res = driver_mod.do_press(
                                str(args["key"]).strip(),
                                repeat=rep_cnt,
                                delay=delay_s,
                                remote_url=remote_url,
                            )
                        elif name == "type_text":
                            act_res = driver_mod.do_type_text(
                                str(args.get("text", self.build["name"])),
                                clear_first=bool(args.get("clear_first", True)),
                                remote_url=remote_url,
                            )
                        elif name == "wait":
                            time.sleep(min(8.0, max(0.2, float(args.get("seconds", 1.5)))))
                except Exception as exc:
                    if (STOP_REQUEST_PATH.is_file() or exc.__class__.__name__ == "StoppedByUser"
                            or getattr(getattr(exc, "response", None), "status_code", None) == 423):
                        self._log("stop", step=step_idx)
                        return {
                            "ok": False,
                            "steps": step_idx,
                            "status": "STOPPED_BY_USER",
                            "build": self.build,
                            "game_state": last_gs,
                            "history": history,
                        }
                    history[-1] = f"{name}(ERREUR: {exc})"
                    self._log("action_error", step=step_idx, action=name, error=str(exc), action_s=round(time.monotonic() - t_act, 2))
                    break

                if isinstance(act_res, dict) and (
                    act_res.get("stopped") is True
                    or act_res.get("status") == "STOPPED_BY_USER"
                    or act_res.get("status_code") == 423
                ):
                    self._log("stop", step=step_idx)
                    return {
                        "ok": False,
                        "steps": step_idx,
                        "status": "STOPPED_BY_USER",
                        "build": self.build,
                        "game_state": last_gs,
                        "history": history,
                    }

                if isinstance(act_res, dict) and act_res.get("ok") is False:
                    history[-1] = f"{name}(ECHEC: {act_res.get('error') or 'ok=False'})"
                    self._log("action_error", step=step_idx, action=name, error=act_res.get("error") or "ok=False", action_s=round(time.monotonic() - t_act, 2))
                    break

                done_payload: dict[str, Any] = {"step": step_idx, "action": name, "action_s": round(time.monotonic() - t_act, 2)}
                if isinstance(act_res, dict) and ("screen" in act_res or "client" in act_res):
                    done_payload["client"] = act_res.get("client")
                    done_payload["screen"] = act_res.get("screen")
                progress.sent(last_gs, decision, name, args)
                self._log("action_done", **done_payload)
                if name == "procedure":
                    break
                sig = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                if name in ("wait", "done"):
                    continue
                if sig == last_action_sig:
                    action_repeat_count += 1
                else:
                    last_action_sig = sig
                    action_repeat_count = 1

        self._log("max_steps_reached", steps=self.max_steps, game_state=_gs_brief(last_gs))
        return {
            "ok": False,
            "steps": self.max_steps,
            "status": "MAX_STEPS_REACHED",
            "build": self.build,
            "game_state": last_gs,
            "history": history,
        }


# Alias explicite
CharGenController = CharacterCreationController
