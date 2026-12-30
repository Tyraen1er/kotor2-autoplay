"""Controleur autonome de dialogues KotOR 2 (nid Dialogues-Quetes).

Observe l'ecran de dialogue en HD 1024x768 (zones `dialogue_npc` et
`dialogue_replies`), consulte les quetes actives de la sauvegarde courante et
pilote les reponses/avancements via un backend Mistral JSON jusqu'a la sortie
du mode `DIALOGUE_OR_CUTSCENE`.
"""

from __future__ import annotations

import inspect
import json
import logging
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

import core.paths as _core_paths  # noqa: E402
from core.basalt_manager import encode_pil_image_b64  # noqa: E402
from core import perception  # noqa: E402
from core.paths import STOP_REQUEST_PATH  # noqa: E402

_INITIAL_STOP_REQUEST_PATH: Path = Path(STOP_REQUEST_PATH)
_LOGGER = logging.getLogger("Dialogues-Quetes.dialogue_controller")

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
1. Si des choix numerotes (1..N, au plus 9) sont visibles, utilise action="reply" et un entier choice compris STRICTEMENT entre 1 et le nombre de choix disponibles pour faire progresser l'histoire et les quetes actives.
2. S'il n'y a pas encore de choix numerote (ligne PNJ ou cinematique), utilise action="advance" (presse espace / clique centre).
3. Si une animation ou transition est en cours, utilise action="wait" (pause 1.0s).
4. N'utilise action="done" que si le dialogue est clairement termine.
5. Reste coherent, concis et privilégie les choix qui debloquent les quetes actives.
6. Si un choix est marque [déjà essayé], evite de le reprendre sauf s'il est indispensable pour quitter le menu.
7. Si un dialogue propose de jouer/continuer ou de passer/ignorer le prologue ou le didacticiel, choisis TOUJOURS de JOUER/CONTINUER le prologue (ne jamais passer le prologue).
"""

_CHOICE_ACTIONS: tuple[str, ...] = ("reply", "choose", "select", "choice", "dialogue_choice")
_STOP_TOKENS: tuple[str, ...] = (
    "http 423",
    "423 client error",
    "423 locked",
    "status 423",
    "status_code=423",
    "status_code: 423",
    "code 423",
    "stopped_by_user",
    "stoppedbyuser",
    "emergency_stop",
    "stop.request",
)


class _DialogueStopSignal(Exception):
    """Signal interne d'interruption immediate sur arret utilisateur (F12 / Pause / 423)."""

    def __init__(self, reason: str = "STOPPED_BY_USER") -> None:
        super().__init__(reason)
        self.reason = str(reason or "STOPPED_BY_USER")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _active_stop_request_path() -> Path:
    cur = Path(STOP_REQUEST_PATH)
    if cur != _INITIAL_STOP_REQUEST_PATH:
        return cur
    core_cur = Path(getattr(_core_paths, "STOP_REQUEST_PATH", _INITIAL_STOP_REQUEST_PATH))
    if core_cur != _INITIAL_STOP_REQUEST_PATH:
        return core_cur
    return cur


def _is_stop_requested() -> bool:
    """Verifie si un arret utilisateur (`STOP_REQUEST_PATH` ou etat serveur :8081) est actif."""
    stop_path = _active_stop_request_path()
    if stop_path.is_file():
        return True
    if stop_path == _INITIAL_STOP_REQUEST_PATH:
        srv = sys.modules.get("driver.kotor2_driver_server") or sys.modules.get("kotor2_driver_server")
        if srv is not None and hasattr(srv, "is_stop_requested"):
            try:
                if srv.is_stop_requested():
                    return True
            except Exception:
                pass
    return False


def _get_stop_reason() -> str:
    stop_path = _active_stop_request_path()
    try:
        if stop_path.is_file():
            lines = stop_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if lines and lines[0].strip():
                return lines[0].strip()
    except OSError:
        pass
    if stop_path == _INITIAL_STOP_REQUEST_PATH:
        srv = sys.modules.get("driver.kotor2_driver_server") or sys.modules.get("kotor2_driver_server")
        if srv is not None and hasattr(srv, "_get_stop_snapshot"):
            try:
                reason = str(srv._get_stop_snapshot().get("reason") or "").strip()
                if reason:
                    return reason
            except Exception:
                pass
    return "STOPPED_BY_USER"


def _interruptible_sleep(seconds: float, step: float = 0.05) -> bool:
    """Attend `seconds` par tranches courtes en verifiant `_is_stop_requested()`. Retourne False si interrompu."""
    if _is_stop_requested():
        return False
    remaining = max(0.0, float(seconds))
    slice_s = max(0.01, float(step))
    while remaining > 0.0:
        chunk = min(slice_s, remaining)
        time.sleep(chunk)
        remaining -= chunk
        if _is_stop_requested():
            return False
    return True


def _is_stop_message(msg: str) -> bool:
    low = (msg or "").lower()
    return any(tok in low for tok in _STOP_TOKENS)


def _is_stop_exception(exc: BaseException) -> bool:
    if isinstance(exc, _DialogueStopSignal) or type(exc).__name__ == "StoppedByUser":
        return True
    for attr in ("status_code", "code"):
        if getattr(exc, attr, None) == 423:
            return True
    resp = getattr(exc, "response", None)
    if resp is not None and getattr(resp, "status_code", None) == 423:
        return True
    return _is_stop_message(f"{type(exc).__name__}: {exc}")


def _extract_stop_from_result(res: Any) -> str | None:
    if not isinstance(res, dict):
        return None
    if (
        res.get("stopped") is True
        or res.get("status_code") == 423
        or str(res.get("status") or "").strip().upper() == "STOPPED_BY_USER"
    ):
        return str(
            res.get("stop_reason")
            or res.get("reason")
            or res.get("error")
            or _get_stop_reason()
        )
    err_str = str(res.get("error") or res.get("stop_reason") or "")
    if err_str and _is_stop_message(err_str):
        return err_str
    return None


def _raise_if_stopped(res: Any = None) -> None:
    reason = _extract_stop_from_result(res)
    if reason is not None:
        raise _DialogueStopSignal(reason)
    if _is_stop_requested():
        raise _DialogueStopSignal(_get_stop_reason())


def _extract_known_replies(gs: dict[str, Any] | None) -> tuple[int, list[Any]]:
    """Extrait `(known_count, replies_list)` depuis l'etat moteur / telemetrie (`gs` ou `gs['state']`)."""
    if not isinstance(gs, dict):
        return 0, []

    candidates: list[dict[str, Any]] = [gs]
    nested = gs.get("state")
    if isinstance(nested, dict):
        candidates.append(nested)

    for state_dict in candidates:
        if state_dict.get("dlg_active") is False:
            continue

        raw_list = state_dict.get("dlg_replies")
        if not isinstance(raw_list, (list, tuple)) or len(raw_list) == 0:
            alt_list = state_dict.get("replies")
            if isinstance(alt_list, (list, tuple)):
                raw_list = alt_list
            elif not isinstance(raw_list, (list, tuple)):
                raw_list = []
        replies_list = list(raw_list)

        raw_count = state_dict.get("dlg_reply_count")
        if raw_count is None:
            raw_count = state_dict.get("reply_count")
        parsed_count = 0
        if raw_count is not None and not isinstance(raw_count, bool):
            try:
                parsed_count = max(0, int(raw_count))
            except (TypeError, ValueError):
                parsed_count = 0

        known_count = len(replies_list) if len(replies_list) > 0 else parsed_count
        if known_count > 0 or replies_list:
            return known_count, replies_list

    return 0, []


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
    return encode_pil_image_b64(target)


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
    """Detecte un terminal informatique (computer_p) ou une enigme a code via telemetry_dev v3/v4."""
    if not gs or not gs.get("dlg_active"):
        return False
    if gs.get("dlg_kind") == "terminal":
        return True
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
        objective: str = "",
        log_path: str | Path | None = None,
    ) -> None:
        self.backend = backend
        self.max_turns = max(1, int(max_turns))
        self.dry_run = bool(dry_run)
        self.driver_adapter = driver_adapter
        self.save_name = str(save_name or "latest")
        self.module_hint = str(module_hint or "")
        self.escalate_terminals = bool(escalate_terminals)
        self.objective = objective
        self.log_path: Path | None = Path(log_path) if log_path is not None else None
        self.events: list[dict[str, Any]] = []
        self.active_quests: list[dict[str, Any]] = _load_active_quests_safe(self.save_name, module_hint=self.module_hint)

    def _log_event(self, event: str, **payload: Any) -> None:
        """Journalise un evenement horodate en ISO-8601 avec fuseau local (memoire + JSONL optionnel)."""
        rec: dict[str, Any] = {
            "ts": _now_iso(),
            "event": event,
            **payload,
        }
        self.events.append(rec)
        if event == "choice_out_of_bounds":
            _LOGGER.warning(
                "choice_out_of_bounds: choice=%r known_count=%r allowed=1..%s (turn=%s)",
                payload.get("choice"),
                payload.get("known_count"),
                payload.get("allowed_max"),
                payload.get("turn"),
            )
        if self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            except OSError:
                pass

    def _stopped_result(
        self,
        *,
        turns: int,
        choices_made: list[dict[str, Any]],
        ended_ui_mode: str,
        stop_reason: str | None = None,
    ) -> dict[str, Any]:
        reason = str(stop_reason or _get_stop_reason() or "STOPPED_BY_USER")
        self._log_event(
            "stopped_by_user",
            turns=turns,
            ended_ui_mode=ended_ui_mode,
            stop_reason=reason,
        )
        return {
            "ok": False,
            "stopped": True,
            "status": "STOPPED_BY_USER",
            "stop_reason": reason,
            "turns": turns,
            "choices_made": choices_made,
            "ended_ui_mode": ended_ui_mode,
        }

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
            try:
                obs = self.driver_adapter.observe() or {}
            except Exception as exc:
                if _is_stop_exception(exc) or _is_stop_requested():
                    raise _DialogueStopSignal(str(exc) or _get_stop_reason()) from exc
                raise
            _raise_if_stopped(obs)
            gs = dict(obs.get("game_state") or obs.get("state") or {})
            _raise_if_stopped(gs)
            ui_mode = str(obs.get("ui_mode") or "DIALOGUE_OR_CUTSCENE")
            full_img = obs.get("image")
        elif use_live:
            try:
                gs = driver_mod.read_game_state()
            except Exception as exc:
                if _is_stop_exception(exc) or _is_stop_requested():
                    raise _DialogueStopSignal(str(exc) or _get_stop_reason()) from exc
                raise
            _raise_if_stopped(gs)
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
                except Exception as exc:
                    if _is_stop_exception(exc) or _is_stop_requested():
                        raise _DialogueStopSignal(str(exc) or _get_stop_reason()) from exc
                    full_img = None
                ui_mode = str(driver_mod.detect_ui_mode(gs, full_img))
        else:
            gs = {"ingame": True, "leader_valid": True}
            ui_mode = "DIALOGUE_OR_CUTSCENE"

        npc_crop, replies_crop = _crop_dialogue_regions(full_img)
        return gs, ui_mode, full_img, npc_crop, replies_crop

    def _send_adapter_key(self, key: str, *, choice: int | None = None) -> Any:
        """Envoie un appui clavier a `driver_adapter` apres verification immediate d'arret."""
        _raise_if_stopped()
        adapter = self.driver_adapter
        if adapter is None:
            return None
        if hasattr(adapter, "execute"):
            return adapter.execute("press", {"key": key})
        if choice is not None and hasattr(adapter, "press_dialogue_choice"):
            return adapter.press_dialogue_choice(choice)
        if hasattr(adapter, "press_key"):
            return adapter.press_key(key)
        if hasattr(adapter, "press"):
            return adapter.press(key)
        if hasattr(adapter, "do_press"):
            return adapter.do_press(key)
        raise AttributeError("driver_adapter ne fournit aucune methode d'envoi clavier supportee.")

    def _execute_action(
        self,
        action: str,
        choice: int | None,
        *,
        use_live: bool,
        driver_mod: Any,
        remote_url: str | None,
        max_choice: int = 9,
        wait_seconds: float = 1.0,
    ) -> None:
        _raise_if_stopped()

        if action == "wait":
            dur = max(0.0, float(wait_seconds))
            if self.driver_adapter is not None:
                if hasattr(self.driver_adapter, "execute"):
                    try:
                        res = self.driver_adapter.execute("wait", {"seconds": dur})
                    except Exception as exc:
                        if _is_stop_exception(exc) or _is_stop_requested():
                            raise _DialogueStopSignal(str(exc) or _get_stop_reason()) from exc
                        raise
                    _raise_if_stopped(res)
                elif hasattr(self.driver_adapter, "wait"):
                    try:
                        res = self.driver_adapter.wait(dur)
                    except Exception as exc:
                        if _is_stop_exception(exc) or _is_stop_requested():
                            raise _DialogueStopSignal(str(exc) or _get_stop_reason()) from exc
                        raise
                    _raise_if_stopped(res)
                else:
                    if not _interruptible_sleep(dur, step=0.05):
                        raise _DialogueStopSignal(_get_stop_reason())
            elif use_live or not self.dry_run:
                if not _interruptible_sleep(dur, step=0.05):
                    raise _DialogueStopSignal(_get_stop_reason())
            _raise_if_stopped()
            return

        if action == "reply":
            upper = min(max(1, int(max_choice)), 9)
            if choice is None or isinstance(choice, bool) or not (1 <= int(choice) <= upper):
                return
            key = str(int(choice))
            _raise_if_stopped()
            if self.driver_adapter is not None:
                try:
                    res = self._send_adapter_key(key, choice=int(choice))
                except Exception as exc:
                    if _is_stop_exception(exc) or _is_stop_requested():
                        raise _DialogueStopSignal(str(exc) or _get_stop_reason()) from exc
                    raise
                _raise_if_stopped(res)
            elif use_live:
                try:
                    res = driver_mod.do_press(key, remote_url=remote_url)
                except Exception as exc:
                    if _is_stop_exception(exc) or _is_stop_requested():
                        raise _DialogueStopSignal(str(exc) or _get_stop_reason()) from exc
                    raise
                _raise_if_stopped(res)
            return

        if action == "advance":
            _raise_if_stopped()
            if self.driver_adapter is not None:
                try:
                    res = self._send_adapter_key("space")
                except Exception as exc:
                    if _is_stop_exception(exc) or _is_stop_requested():
                        raise _DialogueStopSignal(str(exc) or _get_stop_reason()) from exc
                    raise
                _raise_if_stopped(res)
            elif use_live:
                try:
                    res = driver_mod.do_press("space", remote_url=remote_url)
                except Exception as exc:
                    if _is_stop_exception(exc) or _is_stop_requested():
                        raise _DialogueStopSignal(str(exc) or _get_stop_reason()) from exc
                    _raise_if_stopped()
                    try:
                        res = driver_mod.do_click(512, 384, double=False, remote_url=remote_url)
                    except Exception as click_exc:
                        if _is_stop_exception(click_exc) or _is_stop_requested():
                            raise _DialogueStopSignal(str(click_exc) or _get_stop_reason()) from click_exc
                        raise
                _raise_if_stopped(res)

    @staticmethod
    def _format_history_entry(entry: dict[str, Any]) -> str:
        t = entry.get("turn")
        if entry.get("error") == "choice_out_of_bounds":
            return (
                f"t{t}:ERREUR_choice_out_of_bounds("
                f"choice={entry.get('rejected_choice')},"
                f"known_count={entry.get('known_count')},"
                f"autorise=1..{entry.get('allowed_max')})"
            )
        act = entry.get("action")
        ch = entry.get("choice")
        return f"t{t}:{act}" + (f"({ch})" if ch is not None else "")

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
            if _is_stop_requested():
                return self._stopped_result(
                    turns=turn - 1,
                    choices_made=choices_made,
                    ended_ui_mode=last_ui_mode,
                )

            try:
                gs, ui_mode, full_img, npc_crop, replies_crop = self._observe(
                    use_live=use_live,
                    driver_mod=driver_mod,
                    remote_url=remote_url,
                    allow_fast_skip=fast_advance_streak < 5,
                )
            except _DialogueStopSignal as stop_sig:
                return self._stopped_result(
                    turns=turn - 1,
                    choices_made=choices_made,
                    ended_ui_mode=last_ui_mode,
                    stop_reason=stop_sig.reason,
                )

            last_ui_mode = ui_mode
            if _is_stop_requested():
                return self._stopped_result(
                    turns=turn - 1,
                    choices_made=choices_made,
                    ended_ui_mode=last_ui_mode,
                )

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

            known_count, replies_list = _extract_known_replies(gs)
            max_valid_choice = min(known_count, 9) if known_count > 0 else 9

            # Court-circuit 0-LLM telemetry_dev v3 : replique vocale PNJ sans choix visible (dlg_reply_count == 0)
            v3_rc = gs.get("dlg_reply_count")
            if gs.get("dlg_active") is True and v3_rc == 0 and known_count == 0:
                cur_txt = str(gs.get("dlg_text") or "")
                if cur_txt == last_fast_text:
                    fast_advance_streak += 1
                else:
                    last_fast_text = cur_txt
                    fast_advance_streak = 1

                if fast_advance_streak <= 5:
                    try:
                        self._execute_action(
                            "advance",
                            None,
                            use_live=use_live,
                            driver_mod=driver_mod,
                            remote_url=remote_url,
                        )
                    except _DialogueStopSignal as stop_sig:
                        return self._stopped_result(
                            turns=turn - 1,
                            choices_made=choices_made,
                            ended_ui_mode=last_ui_mode,
                            stop_reason=stop_sig.reason,
                        )
                    choices_made.append(
                        {
                            "turn": turn,
                            "action": "advance",
                            "choice": None,
                            "fast_v3": True,
                            "thought": "Avancement vocal automatique 0-LLM (dlg_reply_count=0)",
                        }
                    )
                    if use_live and not _interruptible_sleep(0.35, step=0.05):
                        return self._stopped_result(
                            turns=turn,
                            choices_made=choices_made,
                            ended_ui_mode=last_ui_mode,
                        )
                    continue

            fast_advance_streak = 0

            recent_hist = (
                ", ".join(self._format_history_entry(c) for c in choices_made[-6:])
                if choices_made
                else "(debut du dialogue)"
            )
            v3_lines: list[str] = []
            prompt_key = ""
            if gs.get("dlg_active") or known_count > 0 or gs.get("dlg_text"):
                spk = gs.get("dlg_speaker") or "PNJ/Terminal"
                dlg_text = gs.get("dlg_text") or ""
                prompt_key = _normalize_dialogue_text(f"{spk}::{dlg_text}")
                v3_lines.append(f"REPLIQUE MOTEUR ({spk}) : {dlg_text or '(attente / suite)'}")
                if replies_list:
                    tried_set = tried_by_prompt.get(prompt_key, set()) if prompt_key else set()
                    any_tried = False
                    v3_lines.append(f"CHOIX DISPONIBLES (touches 1..{max_valid_choice}) :")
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
                elif known_count > 0:
                    v3_lines.append(f"CHOIX DISPONIBLES : {known_count} reponses numerotees (touches 1..{max_valid_choice}).")
                else:
                    v3_lines.append("CHOIX DISPONIBLES : aucun choix numerote (utiliser action='advance').")

            prompt_blocks = [
                f"TOUR DIALOGUE : {turn}/{self.max_turns} | UI_MODE={ui_mode}",
                f"ETAT MOTEUR : {json.dumps(perception.prompt_state(gs), ensure_ascii=False)}",
            ]
            menu = perception.menu_brief(gs, ui_mode)
            if menu:
                prompt_blocks.append(menu)
            if v3_lines:
                prompt_blocks.append("\n".join(v3_lines))
            prompt_blocks.extend(
                [
                    f"OBJECTIF UNIQUE : {self.objective}" if self.objective else f"QUETES ACTIVES ({self.save_name}) :\n{quests_summary}",
                    f"HISTORIQUE RECENT : {recent_hist}",
                    "Retourne uniquement le JSON strict attendu.",
                ]
            )
            user_text = "\n\n".join(prompt_blocks)
            image_mime, image_b64 = _encode_image_b64(full_img, npc_crop, replies_crop)

            if _is_stop_requested():
                return self._stopped_result(
                    turns=turn - 1,
                    choices_made=choices_made,
                    ended_ui_mode=ui_mode,
                )

            try:
                decision = self._call_backend(user_text, image_b64=image_b64, image_mime=image_mime)
                backend_errors = 0
            except Exception as exc:
                if _is_stop_exception(exc) or _is_stop_requested():
                    return self._stopped_result(
                        turns=turn - 1,
                        choices_made=choices_made,
                        ended_ui_mode=ui_mode,
                        stop_reason=str(exc) if _is_stop_exception(exc) else None,
                    )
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

            # Verification immediate apres l'appel long Mistral Vision : aucune touche/clic ne doit partir si F12/Pause a ete presse
            if _is_stop_requested():
                return self._stopped_result(
                    turns=turn - 1,
                    choices_made=choices_made,
                    ended_ui_mode=ui_mode,
                )

            thought = str(decision.get("thought") or "").strip()
            raw_action = str(decision.get("action") or "").strip().lower()
            raw_choice = decision.get("choice")

            if raw_action in _CHOICE_ACTIONS or (not raw_action and raw_choice is not None):
                action = "reply"
            elif not raw_action:
                action = "advance"
            elif raw_action in ("advance", "wait", "done"):
                action = raw_action
            elif raw_choice is not None:
                action = "reply"
            else:
                action = "advance"

            wait_seconds = 1.0
            if action == "wait":
                raw_wait = decision.get("seconds")
                if raw_wait is not None and not isinstance(raw_wait, bool):
                    try:
                        wait_seconds = min(5.0, max(0.05, float(raw_wait)))
                    except (TypeError, ValueError):
                        wait_seconds = 1.0

            choice: int | None = None
            if action == "reply":
                parsed_choice: int | None = None
                if (isinstance(raw_choice, (int, str)) and not isinstance(raw_choice, bool)
                        or isinstance(raw_choice, float) and raw_choice.is_integer()):
                    try:
                        parsed_choice = int(raw_choice)
                    except (TypeError, ValueError):
                        parsed_choice = None

                if parsed_choice is None or not (1 <= parsed_choice <= max_valid_choice):
                    rejected_val = parsed_choice if parsed_choice is not None else raw_choice
                    self._log_event(
                        "choice_out_of_bounds",
                        turn=turn,
                        choice=rejected_val,
                        known_count=known_count,
                        allowed_max=max_valid_choice,
                        ui_mode=ui_mode,
                    )
                    choices_made.append(
                        {
                            "turn": turn,
                            "action": "choice_out_of_bounds",
                            "choice": None,
                            "rejected_choice": rejected_val,
                            "known_count": known_count,
                            "allowed_max": max_valid_choice,
                            "error": "choice_out_of_bounds",
                            "thought": (
                                f"{thought} [choice_out_of_bounds: choice={rejected_val!r}, "
                                f"known_count={known_count}, allowed=1..{max_valid_choice}]"
                            ).strip(),
                        }
                    )
                    if use_live and not _interruptible_sleep(0.15, step=0.05):
                        return self._stopped_result(
                            turns=turn - 1,
                            choices_made=choices_made,
                            ended_ui_mode=ui_mode,
                        )
                    if _is_stop_requested():
                        return self._stopped_result(
                            turns=turn - 1,
                            choices_made=choices_made,
                            ended_ui_mode=ui_mode,
                        )
                    continue

                choice = parsed_choice

            if action == "done":
                if _is_stop_requested():
                    return self._stopped_result(
                        turns=turn - 1,
                        choices_made=choices_made,
                        ended_ui_mode=ui_mode,
                    )
                choices_made.append(
                    {
                        "turn": turn,
                        "action": "done",
                        "choice": None,
                        "thought": thought,
                    }
                )
                return {
                    "ok": True,
                    "status": "DONE",
                    "turns": turn,
                    "choices_made": choices_made,
                    "ended_ui_mode": ui_mode,
                    "summary": thought,
                }

            # Re-observation post-inference : ne jamais envoyer un chiffre sur le HUD si le dialogue s'est ferme
            # ou si la liste des choix a change pendant l'appel Mistral.
            post_gs: dict[str, Any] | None = None
            if use_live and driver_mod is not None:
                try:
                    post_gs = driver_mod.read_game_state()
                except Exception:
                    post_gs = None
            elif self.driver_adapter is not None:
                for _peek_fn in ("peek_state", "read_game_state"):
                    if hasattr(self.driver_adapter, _peek_fn):
                        try:
                            raw_p = getattr(self.driver_adapter, _peek_fn)() or {}
                            post_gs = dict(raw_p.get("game_state") or raw_p.get("gs") or raw_p)
                            break
                        except Exception:
                            pass
            if isinstance(post_gs, dict) and post_gs:
                if post_gs.get("dlg_active") is False and post_gs.get("hud_visible") is True:
                    self._log_event("stale_dialogue_ended", turn=turn, action=action, choice=choice)
                    return {
                        "ok": True,
                        "status": "DIALOGUE_ENDED",
                        "turns": turn - 1,
                        "choices_made": choices_made,
                        "ended_ui_mode": "HUD_INGAME",
                    }
                if perception.menu_changed(gs, post_gs):
                    self._log_event("stale_menu_changed", turn=turn)
                    continue
                post_count, post_replies = _extract_known_replies(post_gs)
                if action == "reply" and post_count > 0 and (
                    post_count != known_count or (replies_list and post_replies and post_replies != replies_list)
                ):
                    self._log_event("stale_dialogue_changed", turn=turn, choice=choice, prev_count=known_count, post_count=post_count)
                    continue

            try:
                self._execute_action(
                    action,
                    choice,
                    use_live=use_live,
                    driver_mod=driver_mod,
                    remote_url=remote_url,
                    max_choice=max_valid_choice,
                    wait_seconds=wait_seconds,
                )
            except _DialogueStopSignal as stop_sig:
                return self._stopped_result(
                    turns=turn - 1,
                    choices_made=choices_made,
                    ended_ui_mode=ui_mode,
                    stop_reason=stop_sig.reason,
                )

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

        if _is_stop_requested():
            return self._stopped_result(
                turns=self.max_turns,
                choices_made=choices_made,
                ended_ui_mode=last_ui_mode,
            )

        return {
            "ok": True,
            "status": "MAX_TURNS_REACHED",
            "turns": self.max_turns,
            "choices_made": choices_made,
            "ended_ui_mode": last_ui_mode,
        }
