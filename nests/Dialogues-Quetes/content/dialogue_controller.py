"""Controleur autonome de dialogues KotOR 2 (nid Dialogues-Quetes).

Observe l'ecran de dialogue en HD 1024x768 (zones `dialogue_npc` et
`dialogue_replies`), consulte les quetes actives de la sauvegarde courante et
pilote les reponses/avancements via un backend Mistral JSON jusqu'a la sortie
du mode `DIALOGUE_OR_CUTSCENE`.
"""

from __future__ import annotations

import base64
import inspect
import io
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

from core.paths import STOP_REQUEST_PATH  # noqa: E402

DIALOGUE_NPC_BOX_1024: tuple[int, int, int, int] = (0, 0, 1024, 340)
DIALOGUE_REPLIES_BOX_1024: tuple[int, int, int, int] = (0, 500, 1024, 768)

DIALOGUE_SYSTEM_PROMPT = """Tu es le specialiste Dialogues-Quetes pour KotOR 2 (fenetre 1024x768).
Tu recois le resume des quetes actives, le contexte moteur courant et la capture HD du dialogue (replique PNJ en haut, choix du joueur en bas).
Retourne UNIQUEMENT un objet JSON strict :
{
  "thought": "raisonnement court en francais",
  "action": "reply|advance|wait|done",
  "choice": 1
}
Regles :
1. Si des choix numerotes (1..9) sont visibles, utilise action="reply" et choice=1..9 pour faire progresser l'histoire et les quetes actives.
2. S'il n'y a pas encore de choix numerote (ligne PNJ ou cinematique), utilise action="advance" (presse espace / clique centre).
3. Si une animation ou transition est en cours, utilise action="wait" (pause 1.0s).
4. N'utilise action="done" que si le dialogue est clairement termine.
5. Reste coherent, concis et privilégie les choix qui debloquent les quetes actives.
6. Si un choix est marque [déjà essayé], evite de le reprendre sauf s'il est indispensable pour quitter le menu.
7. Si un dialogue propose de jouer/continuer ou de passer/ignorer le prologue ou le didacticiel, choisis TOUJOURS de JOUER/CONTINUER le prologue (ne jamais passer le prologue).
"""


def _normalize_dialogue_text(text: Any) -> str:
    return " ".join(str(text or "").strip().lower().split())[:240]


def _load_active_quests_safe(save_name: str, module_hint: str = "") -> list[dict[str, Any]]:
    try:
        from core.specialist_runner import load_nest_module

        dlg_tools = load_nest_module("Dialogues-Quetes", "content/tools.py")
        res = dlg_tools.inspect_active_quests(save_name=save_name, module_hint=module_hint)
    except Exception:
        return []
    if not isinstance(res, dict) or not res.get("ok"):
        return []
    quests = res.get("quests")
    return list(quests) if isinstance(quests, list) else []


def _crop_dialogue_regions(full_img: Any) -> tuple[Any, Any]:
    """Decoupe dialogue_npc et dialogue_replies en memoire depuis une image 1024x768."""
    if full_img is None:
        return None, None
    try:
        w, h = full_img.size
        sx = w / 1024.0
        sy = h / 768.0

        def _box(coords: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
            l, t, r, b = coords
            return (
                int(round(l * sx)),
                int(round(t * sy)),
                int(round(r * sx)),
                int(round(b * sy)),
            )

        npc_crop = full_img.crop(_box(DIALOGUE_NPC_BOX_1024))
        replies_crop = full_img.crop(_box(DIALOGUE_REPLIES_BOX_1024))
        return npc_crop, replies_crop
    except Exception:
        return None, None


def _encode_image_b64(full_img: Any, npc_crop: Any = None, replies_crop: Any = None) -> tuple[str | None, str | None]:
    target = full_img
    if npc_crop is not None and replies_crop is not None:
        try:
            from PIL import Image

            cw = max(npc_crop.width, replies_crop.width)
            ch = npc_crop.height + replies_crop.height
            stitched = Image.new("RGB", (cw, ch), (0, 0, 0))
            stitched.paste(npc_crop.convert("RGB"), (0, 0))
            stitched.paste(replies_crop.convert("RGB"), (0, npc_crop.height))
            target = stitched
        except Exception:
            target = full_img
    if target is None:
        return None, None
    try:
        buf = io.BytesIO()
        target.convert("RGB").save(buf, format="JPEG", quality=88, optimize=True)
        return "image/jpeg", base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        try:
            buf = io.BytesIO()
            target.save(buf, format="PNG")
            return "image/png", base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            return None, None


def _format_quests_summary(quests: list[dict[str, Any]], max_items: int = 8) -> str:
    if not quests:
        return "(aucune quete active lue)"
    active = [q for q in quests if not q.get("Completed")]
    pool = active if active else quests
    lines: list[str] = []
    for q in pool[:max_items]:
        name = str(q.get("Name") or q.get("Tag") or "Quete")
        state = q.get("State", 0)
        text = str(q.get("Text") or "").replace("\n", " ").strip()
        if len(text) > 160:
            text = text[:157] + "..."
        lines.append(f"- {name} [etape {state}]: {text}")
    return "\n".join(lines)


_TERMINAL_OR_PUZZLE_KEYWORDS: tuple[str, ...] = (
    "terminal",
    "console",
    "mot de passe",
    "code d'accès",
    "code d'acces",
    "séquence",
    "sequence",
    "équation",
    "equation",
    "[informatique",
    "[pirater",
    "programme de sécurité",
    "programme de securite",
    "surcharge",
)


def is_terminal_or_puzzle_state(gs: dict[str, Any] | None) -> bool:
    """Detecte un terminal informatique (computer_p) ou une enigme a code via telemetry_dev v3."""
    if not gs or not gs.get("dlg_active"):
        return False
    speaker = str(gs.get("dlg_speaker") or "").strip()
    text_low = str(gs.get("dlg_text") or "").lower()
    replies_low = " ".join(str(r) for r in (gs.get("dlg_replies") or [])).lower()
    combined = f"{text_low} {replies_low}"
    if any(kw in combined for kw in _TERMINAL_OR_PUZZLE_KEYWORDS):
        return True
    # Sur computer_p, Patch-Binaire emet dlg_speaker="" avec des options de terminal numerotees
    if not speaker and (gs.get("dlg_reply_count") or 0) >= 2 and any(
        k in combined for k in ("système", "systeme", "caméra", "camera", "verrou", "porte", "journal", "déconnexion", "deconnexion")
    ):
        return True
    return False


class DialogueController:
    """Pilote une sequence de dialogue jusqu'a la sortie du mode DIALOGUE_OR_CUTSCENE."""

    def __init__(
        self,
        backend: Any,
        *,
        max_turns: int = 15,
        dry_run: bool = False,
        driver_adapter: Any = None,
        save_name: str = "latest",
        module_hint: str = "",
        escalate_terminals: bool = False,
    ) -> None:
        self.backend = backend
        self.max_turns = max(1, int(max_turns))
        self.dry_run = bool(dry_run)
        self.driver_adapter = driver_adapter
        self.save_name = str(save_name or "latest")
        self.module_hint = str(module_hint or "")
        self.escalate_terminals = bool(escalate_terminals)
        self.active_quests: list[dict[str, Any]] = _load_active_quests_safe(self.save_name, module_hint=self.module_hint)

    def _call_backend(self, user_text: str, image_b64: str | None, image_mime: str | None = None) -> dict[str, Any]:
        sig = inspect.signature(self.backend.chat_json)
        params = sig.parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {
            "system_prompt": DIALOGUE_SYSTEM_PROMPT,
            "user_text": user_text,
            "image_b64": image_b64,
            "agent_name": "Dialogues-Quetes",
        }
        if image_mime and ("image_mime" in params or accepts_kw):
            kwargs["image_mime"] = image_mime
        res = self.backend.chat_json(**kwargs)
        return res if isinstance(res, dict) else json.loads(str(res))

    def _observe(
        self,
        *,
        use_live: bool,
        driver_mod: Any,
        remote_url: str | None,
        allow_fast_skip: bool = True,
    ) -> tuple[dict[str, Any], str, Any, Any, Any]:
        gs: dict[str, Any] = {}
        ui_mode = "DIALOGUE_OR_CUTSCENE"
        full_img: Any = None

        if self.driver_adapter is not None and hasattr(self.driver_adapter, "observe"):
            obs = self.driver_adapter.observe() or {}
            gs = dict(obs.get("game_state") or {})
            ui_mode = str(obs.get("ui_mode") or "DIALOGUE_OR_CUTSCENE")
            full_img = obs.get("image")
        elif use_live:
            gs = driver_mod.read_game_state()
            has_v3_text_or_replies = bool(gs.get("dlg_text") or gs.get("dlg_replies"))
            can_fast_skip_voice = bool(
                allow_fast_skip and gs.get("dlg_reply_count") == 0 and not (gs.get("dlg_replies") or [])
            )
            has_v3_dlg = bool(
                gs.get("fresh")
                and gs.get("dlg_active") is True
                and (has_v3_text_or_replies or can_fast_skip_voice)
            )
            if has_v3_dlg:
                # telemetry_dev v3 fournit texte/options ou avancement vocal 0-LLM -> zero capture/Vision requise
                full_img = None
                ui_mode = "DIALOGUE_OR_CUTSCENE"
            else:
                try:
                    full_img = driver_mod.capture_crop_hd(
                        region="full_1024",
                        focus=False,
                        remote_url=remote_url,
                    )
                except Exception:
                    full_img = None
                ui_mode = str(driver_mod.detect_ui_mode(gs, full_img))
        else:
            gs = {"ingame": True, "leader_valid": True}
            ui_mode = "DIALOGUE_OR_CUTSCENE"

        npc_crop, replies_crop = _crop_dialogue_regions(full_img)
        return gs, ui_mode, full_img, npc_crop, replies_crop

    def _execute_action(
        self,
        action: str,
        choice: int | None,
        *,
        use_live: bool,
        driver_mod: Any,
        remote_url: str | None,
    ) -> None:
        if action == "wait":
            if self.driver_adapter is not None and hasattr(self.driver_adapter, "execute"):
                self.driver_adapter.execute("wait", {"seconds": 1.0})
            elif use_live:
                time.sleep(1.0)
            return

        if action == "reply" and choice is not None and 1 <= choice <= 9:
            key = str(choice)
            if self.driver_adapter is not None and hasattr(self.driver_adapter, "execute"):
                self.driver_adapter.execute("press", {"key": key})
            elif use_live:
                driver_mod.do_press(key, remote_url=remote_url)
            return

        if action == "advance":
            if self.driver_adapter is not None and hasattr(self.driver_adapter, "execute"):
                self.driver_adapter.execute("press", {"key": "space"})
            elif use_live:
                try:
                    driver_mod.do_press("space", remote_url=remote_url)
                except Exception:
                    driver_mod.do_click(512, 384, double=False, remote_url=remote_url)

    def run(self) -> dict[str, Any]:
        use_live = (not self.dry_run) and (self.driver_adapter is None)
        driver_mod: Any = None
        remote_url: str | None = None
        if use_live:
            import kotor2_driver as driver_mod  # type: ignore[no-redef]

            remote_url = driver_mod.resolve_remote_url("auto")

        choices_made: list[dict[str, Any]] = []
        quests_summary = _format_quests_summary(self.active_quests)
        last_ui_mode = "DIALOGUE_OR_CUTSCENE"
        fast_advance_streak = 0
        last_fast_text = ""
        tried_by_prompt: dict[str, set[str]] = {}
        backend_errors = 0

        for turn in range(1, self.max_turns + 1):
            if STOP_REQUEST_PATH.is_file():
                # Arret propre F12 / Pause : on quitte sans nouvelle injection.
                return {
                    "ok": False,
                    "status": "STOPPED_BY_USER",
                    "turns": turn - 1,
                    "choices_made": choices_made,
                    "ended_ui_mode": last_ui_mode,
                }
            gs, ui_mode, full_img, npc_crop, replies_crop = self._observe(
                use_live=use_live,
                driver_mod=driver_mod,
                remote_url=remote_url,
                allow_fast_skip=fast_advance_streak < 5,
            )
            last_ui_mode = ui_mode

            if ui_mode != "DIALOGUE_OR_CUTSCENE":
                return {
                    "ok": True,
                    "status": "DIALOGUE_ENDED",
                    "turns": turn - 1,
                    "choices_made": choices_made,
                    "ended_ui_mode": ui_mode,
                }

            # Escalade immediate vers Resolveur / Enigmes si un terminal informatique ou puzzle est detecte
            if self.escalate_terminals and is_terminal_or_puzzle_state(gs):
                return {
                    "ok": False,
                    "status": "TERMINAL_OR_PUZZLE_DETECTED",
                    "turns": turn - 1,
                    "choices_made": choices_made,
                    "ended_ui_mode": ui_mode,
                    "game_state": gs,
                }

            # Court-circuit 0-LLM telemetry_dev v3 : replique vocale PNJ sans choix visible (dlg_reply_count == 0)
            v3_rc = gs.get("dlg_reply_count")
            if gs.get("dlg_active") is True and v3_rc == 0 and not (gs.get("dlg_replies") or []):
                cur_txt = str(gs.get("dlg_text") or "")
                if cur_txt == last_fast_text:
                    fast_advance_streak += 1
                else:
                    last_fast_text = cur_txt
                    fast_advance_streak = 1

                if fast_advance_streak <= 5:
                    choices_made.append(
                        {
                            "turn": turn,
                            "action": "advance",
                            "choice": None,
                            "fast_v3": True,
                            "thought": "Avancement vocal automatique 0-LLM (dlg_reply_count=0)",
                        }
                    )
                    self._execute_action(
                        "advance",
                        None,
                        use_live=use_live,
                        driver_mod=driver_mod,
                        remote_url=remote_url,
                    )
                    if use_live:
                        time.sleep(0.35)
                    continue

            fast_advance_streak = 0

            recent_hist = (
                ", ".join(
                    f"t{c['turn']}:{c['action']}"
                    + (f"({c['choice']})" if c.get("choice") is not None else "")
                    for c in choices_made[-6:]
                )
                if choices_made
                else "(debut du dialogue)"
            )
            v3_lines: list[str] = []
            prompt_key = ""
            replies_list: list[Any] = []
            if gs.get("dlg_active"):
                spk = gs.get("dlg_speaker") or "PNJ/Terminal"
                dlg_text = gs.get("dlg_text") or ""
                prompt_key = _normalize_dialogue_text(f"{spk}::{dlg_text}")
                v3_lines.append(f"REPLIQUE MOTEUR ({spk}) : {dlg_text or '(attente / suite)'}")
                replies_list = list(gs.get("dlg_replies") or [])
                if replies_list:
                    tried_set = tried_by_prompt.get(prompt_key, set()) if prompt_key else set()
                    any_tried = False
                    v3_lines.append("CHOIX DISPONIBLES (touches 1..9) :")
                    for idx_r, r_txt in enumerate(replies_list, start=1):
                        norm_r = _normalize_dialogue_text(r_txt)
                        already = bool(norm_r and norm_r in tried_set)
                        if already:
                            any_tried = True
                            v3_lines.append(f"  {idx_r}. {r_txt} [déjà essayé]")
                        else:
                            v3_lines.append(f"  {idx_r}. {r_txt}")
                    if any_tried:
                        v3_lines.append("  (Privilégie les choix non encore essayés pour éviter une boucle.)")
                else:
                    v3_lines.append("CHOIX DISPONIBLES : aucun choix numerote (utiliser action='advance').")

            prompt_blocks = [
                f"TOUR DIALOGUE : {turn}/{self.max_turns} | UI_MODE={ui_mode}",
                f"ETAT MOTEUR : {json.dumps(gs, ensure_ascii=False)}",
            ]
            if v3_lines:
                prompt_blocks.append("\n".join(v3_lines))
            prompt_blocks.extend(
                [
                    f"QUETES ACTIVES ({self.save_name}) :\n{quests_summary}",
                    f"HISTORIQUE RECENT : {recent_hist}",
                    "Retourne uniquement le JSON strict attendu.",
                ]
            )
            user_text = "\n\n".join(prompt_blocks)
            image_mime, image_b64 = _encode_image_b64(full_img, npc_crop, replies_crop)
            try:
                decision = self._call_backend(user_text, image_b64=image_b64, image_mime=image_mime)
                backend_errors = 0
            except Exception as exc:
                backend_errors += 1
                if backend_errors >= 2:
                    return {
                        "ok": False,
                        "status": "BACKEND_ERROR",
                        "error": str(exc),
                        "turns": turn,
                        "choices_made": choices_made,
                        "ended_ui_mode": ui_mode,
                    }
                continue

            thought = str(decision.get("thought") or "").strip()
            action = str(decision.get("action") or "advance").strip().lower()
            raw_choice = decision.get("choice")
            choice: int | None = None
            if raw_choice is not None:
                try:
                    parsed = int(raw_choice)
                    if 1 <= parsed <= 9:
                        choice = parsed
                except (TypeError, ValueError):
                    choice = None

            if action == "reply" and choice is None:
                action = "advance"
            if action not in ("reply", "advance", "wait", "done"):
                action = "advance"

            choices_made.append(
                {
                    "turn": turn,
                    "action": action,
                    "choice": choice if action == "reply" else None,
                    "thought": thought,
                }
            )
            if action == "reply" and choice is not None and prompt_key and 1 <= choice <= len(replies_list):
                chosen_norm = _normalize_dialogue_text(replies_list[choice - 1])
                if chosen_norm:
                    tried_by_prompt.setdefault(prompt_key, set()).add(chosen_norm)

            if action == "done":
                return {
                    "ok": True,
                    "status": "DONE",
                    "turns": turn,
                    "choices_made": choices_made,
                    "ended_ui_mode": ui_mode,
                    "summary": thought,
                }

            self._execute_action(
                action,
                choice,
                use_live=use_live,
                driver_mod=driver_mod,
                remote_url=remote_url,
            )

        return {
            "ok": True,
            "status": "MAX_TURNS_REACHED",
            "turns": self.max_turns,
            "choices_made": choices_made,
            "ended_ui_mode": last_ui_mode,
        }
