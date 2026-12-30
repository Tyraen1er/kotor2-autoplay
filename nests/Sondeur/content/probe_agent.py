"""Agent Sondeur (KotOR 2) : centre de reflexion qui elucide les commandes d'un ecran inconnu.

Principe : Mistral propose UNE touche a tester ; le pilote capture l'ecran avant et apres l'appui et
mesure objectivement la zone changee ; Mistral compare et conclut l'effet de la touche. Chaque
conclusion est enregistree dans la memoire d'interface (core/ui_knowledge.py), relue par le Joueur et
la creation de personnage quand le meme ecran reapparait.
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

from core.basalt_manager import encode_pil_image_b64  # noqa: E402
from core.handoff import HandoffReport  # noqa: E402
from core.paths import SESSIONS_DIR, STOP_REQUEST_PATH  # noqa: E402
from core import expertise, perception, procedures
from core.ui_knowledge import UIKnowledge, screen_signature, signature_distance  # noqa: E402

PROMPT_PATH = NEST_DIR / "documentation" / "probe_prompt.md"
JOURNAL_NAME = "sondeur.jsonl"
IMAGE_MAX_WIDTH = 1024
MAX_DIRECTIVE_LINES = 12
# Touches que le Sondeur a le droit de tester : jamais `esc` (risque de quitter l'ecran a comprendre).
ALLOWED_KEYS = ("up", "down", "left", "right", "enter", "tab", *(str(d) for d in range(1, 10)))
MAX_BACKEND_ERRORS = 2

# Mots-clés identifiant un ecran critique : jamais de `enter` exploratoire dessus (risque d'ecraser
# ou de supprimer une sauvegarde, de charger une autre partie ou de quitter le jeu).
SENSITIVE_MENU_KEYWORDS = (
    "sauvegard",
    "supprim",
    "chargement",
    "charger une partie",
    "quitter",
    "quitte la partie",
    "save game",
    "load game",
    "delete",
)


def _screen_is_sensitive(*texts: Any) -> bool:
    """Vrai si l'un des textes (objectif, pensee du modele, note d'ecran...) nomme un menu sensible."""
    blob = " ".join(str(t or "").lower() for t in texts)
    return any(kw in blob for kw in SENSITIVE_MENU_KEYWORDS)


def load_system_prompt() -> str:
    if PROMPT_PATH.is_file():
        return PROMPT_PATH.read_text(encoding="utf-8").strip()
    return (
        "Tu es le Sondeur de KotOR 2 : vous testez une touche a la fois sur un ecran inconnu et "
        'vous concluez son effet. Repondez uniquement en JSON {"thought","learned","next_key","done"}.'
    )


class LiveProbeDriver:
    """Sondes sur le vrai jeu, via le module pilote (ou le serveur :8081 quand il tourne)."""

    # Un echec de capture en mode reel est bloquant : aucune sonde clavier ne doit partir a l'aveugle.
    allow_headless = False

    def __init__(self, driver_mod: Any, remote_url: str | None) -> None:
        self.driver_mod = driver_mod
        self.remote_url = remote_url

    def capture(self) -> Any:
        return self.driver_mod.do_capture(grid=False, focus=False, remote_url=self.remote_url)

    def menu_state(self) -> dict:
        reader = getattr(self.driver_mod, "read_menu_state", None)
        return reader() if callable(reader) else {}

    def mode(self, img: Any) -> str:
        gs = self.driver_mod.read_game_state()
        if gs.get("combat") or gs.get("dlg_active") or img is None:
            return "INTERRUPTED"
        return self.driver_mod.detect_ui_mode(gs, img)

    def probe(self, key: str) -> dict[str, Any]:
        return self.driver_mod.probe_key(key, remote_url=self.remote_url)


class DryProbeDriver:
    """Aucune entree envoyee : pour les tests et le mode dry-run."""

    # Mode simulation : une capture sans image n'est pas une erreur bloquante.
    allow_headless = True

    def __init__(self, image: Any = None) -> None:
        self.image = image
        self.probed: list[str] = []

    def capture(self) -> Any:
        return self.image

    def probe(self, key: str) -> dict[str, Any]:
        self.probed.append(key)
        return {"ok": False, "dry_run": True, "key": key, "change": {"changed_cells": 0, "diff_pct": 0.0, "bbox": None}}


def _log_event(session_id: str, payload: dict[str, Any]) -> None:
    if not session_id:
        return
    try:
        out_dir = SESSIONS_DIR / str(session_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **payload}
        with (out_dir / JOURNAL_NAME).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass


def _call_backend(backend: Any, system_prompt: str, user_text: str, image: Any) -> dict[str, Any]:
    sig = inspect.signature(backend.chat_json)
    params = sig.parameters
    accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    mime, image_b64 = encode_pil_image_b64(image, max_width=IMAGE_MAX_WIDTH)
    kwargs: dict[str, Any] = {
        "system_prompt": system_prompt,
        "user_text": user_text,
        "image_b64": image_b64,
        "agent_name": "Sondeur",
    }
    if mime and ("image_mime" in params or accepts_kw):
        kwargs["image_mime"] = mime
    res = backend.chat_json(**kwargs)
    return res if isinstance(res, dict) else json.loads(str(res))


def _normalize_learned(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if isinstance(item, dict) and str(item.get("key") or "").strip() and str(item.get("effect") or "").strip():
            out.append({"key": str(item["key"]).strip().lower(), "effect": str(item["effect"]).strip()})
        elif isinstance(item, str) and "->" in item:
            key, effect = item.split("->", 1)
            if key.strip() and effect.strip():
                out.append({"key": key.strip().lower(), "effect": effect.strip()})
    return out


def _truncate_lines(text: str, max_lines: int = MAX_DIRECTIVE_LINES) -> str:
    lines = [ln.rstrip() for ln in str(text or "").splitlines() if ln.strip()]
    return "\n".join(lines[:max_lines])


def explore_screen(
    backend: Any,
    *,
    objective: str,
    probe_driver: Any,
    knowledge: UIKnowledge | None = None,
    max_probes: int = 8,
    first_key: str = "",
    session_id: str = "",
) -> dict[str, Any]:
    """Explore l'ecran courant au clavier jusqu'a ce que Mistral estime l'avoir compris (ou budget epuise).

    `probe_driver` doit exposer `capture()` (image de l'ecran courant, ou None) et `probe(key)` (resultat
    de driver.probe_key : mesure `change` et image `comparison_image`).
    Retourne {"status", "probes", "learned", "knowledge_text", "summary", "history"}.
    """
    knowledge = knowledge or UIKnowledge()
    system_prompt = load_system_prompt() + expertise.guide("Sondeur")
    result: dict[str, Any] = {
        "status": "BUDGET",
        "probes": 0,
        "learned": [],
        "knowledge_text": "",
        "summary": "",
        "history": [],
    }
    _log_event(session_id, {"event": "start", "objective": objective, "max_probes": max_probes})

    # Mode reel (LiveProbeDriver ou adaptateur sans `allow_headless`) : sans capture fiable, aucune
    # sonde clavier ne doit partir a l'aveugle. Mode simulation (DryProbeDriver, mocks) : on continue
    # sans image, comme avant.
    headless_ok = bool(getattr(probe_driver, "allow_headless", False))
    capture_error = ""
    try:
        img = probe_driver.capture()
    except Exception as exc:
        capture_error = str(exc)
        _log_event(session_id, {"event": "capture_error", "error": str(exc)})
        img = None
    if img is None and not headless_ok:
        # Echec de capture en mode reel : on suspend toute sonde clavier (jamais d'enter a l'aveugle).
        result["status"] = "NO_SCREEN"
        if capture_error:
            result["error"] = capture_error
        _log_event(session_id, {"event": "end", "status": "NO_SCREEN", "probes": 0, "reason": "capture indisponible en mode reel"})
        return result
    entry: dict[str, Any] | None = None
    known_text = ""
    if img is not None:
        try:
            entry, created = knowledge.ensure_screen(img)
        except Exception:
            entry, created = None, False
        known_text = UIKnowledge.format_for_prompt(entry) if entry else ""
        _log_event(session_id, {"event": "screen", "screen_id": (entry or {}).get("id"), "new": created})
    else:
        result["status"] = "NO_SCREEN"

    history: list[str] = []
    learned_all: list[dict[str, str]] = []
    trace: list[dict] = []
    last_image = img
    backend_errors = 0
    action_errors = 0
    status = "BUDGET"
    thought = ""
    start_attempt = 1

    # Attribution des essais a leur ecran de depart : `probed_on[screen_id]` = touches reellement
    # sondees pendant que cet ecran etait affiche. Une conclusion `learned` ne peut etre ecrite que
    # sur un ecran ou la touche a effectivement ete testee — jamais sur l'ecran d'arrivee d'une bascule.
    screen_visits: list[str] = [entry["id"]] if entry is not None else []
    probed_on: dict[str, set[str]] = {}

    def _target_screen_for(key: str) -> str:
        """Ecran sur lequel une conclusion portant sur `key` peut etre enregistree."""
        if entry is not None and key in probed_on.get(entry["id"], set()):
            return entry["id"]
        for sid in reversed(screen_visits):
            if sid != (entry["id"] if entry is not None else None) and key in probed_on.get(sid, set()):
                return sid
        return ""

    def _read_menu() -> dict:
        if isinstance(probe_driver, LiveProbeDriver):
            return probe_driver.menu_state()
        return {}

    def _apply_probe(key_to_test: str, attempt_num: int) -> bool:
        """Execute une sonde, met a jour l'historique et re-synchronise `entry` si l'ecran a bascule."""
        nonlocal entry, known_text, last_image, img, action_errors, status, history, screen_visits
        if STOP_REQUEST_PATH.is_file():
            status = "STOPPED"
            return False
        try:
            if key_to_test == "enter" and isinstance(probe_driver, LiveProbeDriver):
                fresh = probe_driver.capture()
                panel = _read_menu().get("menu") or {}
                if (fresh is None or panel.get("screen_id") in ("saveload_p", "message_box")
                        or _screen_is_sensitive(perception.ocr_hint(fresh))):
                    history.append("Validation refusée sur menu sensible ou sans capture.")
                    _log_event(session_id, {"event": "key_refused", "key": "enter", "reason": "visual_guard"})
                    trace.clear()
                    return True
            res = probe_driver.probe(key_to_test)
            if (STOP_REQUEST_PATH.is_file() or res.get("stopped") or res.get("status_code") == 423
                    or res.get("stop_reason") == "STOPPED_BY_USER"):
                status = "STOPPED"
                return False
            if res.get("ok") is False and not res.get("dry_run"):
                raise RuntimeError(res.get("error") or "Échec de la sonde")
        except Exception as exc:
            trace.clear()
            action_errors += 1
            history.append(f"essai {attempt_num} : {key_to_test} -> ERREUR : {exc}")
            _log_event(session_id, {"event": "probe_error", "attempt": attempt_num, "key": key_to_test, "error": str(exc)})
            if (STOP_REQUEST_PATH.is_file() or "STOPPED_BY_USER" in str(exc)
                    or type(exc).__name__ == "StoppedByUser"
                    or getattr(getattr(exc, "response", None), "status_code", None) == 423):
                status = "STOPPED"
                return False
            if action_errors >= 2:
                status = "ACTION_ERROR"
                return False
            return True
        change = res.get("change") or {}
        result["probes"] += 1
        # L'essai a eu lieu sur l'ecran courant (avant toute detection de bascule) : la touche lui
        # appartient, quel que soit l'ecran obtenu apres l'appui.
        if entry is not None:
            probed_on.setdefault(entry["id"], set()).add(key_to_test)
            try:
                knowledge.learn(entry["id"], probe_count=1)
            except Exception:
                pass
        if change.get("changed_cells"):
            x0, y0, x1, y1 = change.get("bbox") or (0, 0, 0, 0)
            line = (
                f"essai {attempt_num} : {key_to_test} -> {change.get('changed_cells')} zones touchees, "
                f"{change.get('diff_pct')} % de l'ecran change, zone globale ({x0},{y0})-({x1},{y1})"
            )
        else:
            line = f"essai {attempt_num} : {key_to_test} -> aucun changement visible"
        history.append(line)
        _log_event(session_id, {"event": "probe", "attempt": attempt_num, "key": key_to_test, "change": change})
        last_image = res.get("comparison_image") or last_image

        if not change.get("changed_cells") or key_to_test not in procedures.KEYS:
            trace.clear()
        # Detection objective d'un changement d'ecran (ex. sous-ecran ouvert apres `enter`)
        if entry is not None and entry.get("sig") and change.get("changed_cells"):
            try:
                after_img = res.get("after_image") or probe_driver.capture()
                if after_img is None:
                    trace.clear()
                else:
                    after_sig = screen_signature(after_img)
                    if key_to_test in procedures.KEYS:
                        trace.append(dict(screen=entry["id"], key=key_to_test,
                                          before=screen_signature(img), after=after_sig))
                    img = after_img
                    # Hysteresis : evite les faux changements d'ecran lors d'une simple rotation d'apercu 3D.
                    switch_threshold = max(knowledge.threshold * 2.5, 11.0)
                    if signature_distance(entry.get("sig"), after_sig) > switch_threshold:
                        trace.clear()
                        prev_id = entry["id"]
                        knowledge.learn(prev_id, key=key_to_test, effect=f"fait basculer vers un autre ecran ({prev_id} -> nouvel ecran)")
                        new_entry, new_created = knowledge.ensure_screen(after_img)
                        # Le nouvel ecran n'a encore fait l'objet d'AUCUN essai : on reinitialise
                        # l'historique local pour que Mistral ne melange pas les touches de l'ancien
                        # ecran avec celles du nouveau, et les conclusions ulterieures ne portant que
                        # sur des touches sondees avant la bascule resteront attribuees a l'ancien.
                        entry = new_entry
                        known_text = UIKnowledge.format_for_prompt(entry)
                        if entry["id"] not in screen_visits:
                            screen_visits.append(entry["id"])
                        probed_on.setdefault(entry["id"], set()).clear()
                        history = [f"(changement d'ecran detecte : {prev_id} -> {entry['id']})"]
                        history.append(f"(nouvel ecran {entry['id']} : aucun essai n'a encore ete fait dessus ; les essais precedents concernaient {prev_id})")
                        last_image = after_img
                        _log_event(
                            session_id,
                            {"event": "screen_changed", "from_screen": prev_id, "to_screen": entry["id"], "new": new_created, "key": key_to_test},
                        )
            except Exception:
                trace.clear()
        return True

    # Si `first_key` est fourni par l'appelant (ex. action `probe` de chargen), sonder tout de suite sans gaspiller un appel Vision !
    fk = str(first_key or "").strip().lower()
    if fk == "enter" and _screen_is_sensitive(
        objective, known_text, (entry or {}).get("label") or "", *((entry or {}).get("notes") or [])
    ):
        fk = ""
        history.append("touche 'enter' refusee (ecran sensible : sauvegarde/chargement/suppression/quitter, aucune validation exploratoire)")
        _log_event(session_id, {"event": "key_refused", "attempt": 1, "key": "enter", "reason": "sensitive_screen"})
    if fk and fk in ALLOWED_KEYS and int(max_probes) >= 1 and not STOP_REQUEST_PATH.is_file():
        ok_first = _apply_probe(fk, 1)
        if not ok_first:
            result["status"] = status
            result["history"] = history
            result["learned"] = learned_all
            _log_event(session_id, {"event": "end", **{k: result.get(k) for k in ("status", "probes")}})
            return result
        start_attempt = 2

    for attempt in range(start_attempt, max(0, int(max_probes)) + 1):
        if STOP_REQUEST_PATH.is_file():
            status = "STOPPED"
            break
        blocks = [f"OBJECTIF : {objective}", f"TOUR {attempt}/{max_probes}"]
        state = _read_menu()
        menu = perception.menu_brief(state)
        if menu:
            blocks.append(menu)
        if img is None:
            blocks.append("ECRAN ACTUEL : aucune capture disponible (mode sans ecran).")
        elif known_text:
            blocks.append(f"ECRAN ACTUEL : deja rencontre, voici ce qui est connu de lui :\n{known_text}")
        else:
            blocks.append("ECRAN ACTUEL : ecran jamais explore.")
        if history:
            blocks.append("ESSAIS DEJA FAITS SUR CET ECRAN :\n" + "\n".join(history))
        else:
            blocks.append("Aucun essai n'a encore ete fait sur cet ecran.")
        if (attempt > 1 or start_attempt > 1) and last_image is not img:
            blocks.append("L'image montre la zone qui a change lors du dernier essai, a gauche AVANT, a droite APRES.")
        blocks.append("Reponds uniquement avec le JSON attendu.")
        try:
            decision = _call_backend(backend, system_prompt, "\n\n".join(blocks), last_image)
            backend_errors = 0
        except Exception as exc:
            backend_errors += 1
            _log_event(session_id, {"event": "backend_error", "attempt": attempt, "error": str(exc)})
            if backend_errors >= MAX_BACKEND_ERRORS:
                status = "BACKEND_ERROR"
                result["error"] = str(exc)
                break
            continue

        if STOP_REQUEST_PATH.is_file():
            status = "STOPPED"
            break
        if expertise.declined(decision):
            result["refusal"] = decision
            status = "OUT_OF_SCOPE"
            break
        if perception.menu_changed(state, _read_menu(), img, probe_driver.capture):
            trace.clear()
            _log_event(session_id, {"event": "stale_decision_discarded", "attempt": attempt})
            status = "SCREEN_CHANGED"
            thought = "Menu modifié pendant la réflexion, réobserver avant toute action."
            entry = None
            break
        thought = str(decision.get("thought") or "").strip()
        for item in _normalize_learned(decision.get("learned")):
            # Attribution : la conclusion ne peut porter que sur un ecran ou la touche a reellement
            # ete sondee. Une touche testee avant une bascule (ecran A) est enregistree sur A ;
            # une touche jamais sondee n'est pas enregistree du tout (supposition, pas une mesure).
            target_screen = _target_screen_for(item["key"])
            if target_screen:
                learned_all.append(item)
                try:
                    knowledge.learn(target_screen, key=item["key"], effect=item["effect"])
                except Exception:
                    pass
                _log_event(session_id, {"event": "learned", **item, "screen": target_screen})

        if (entry and decision.get("done") and decision.get("procedure")
                and not _screen_is_sensitive(objective, thought, known_text)):
            try:
                saved = procedures.learn(knowledge, entry["id"], decision["procedure"], trace)
                _log_event(session_id, {"event": "procedure", "saved": saved})
            except OSError as exc:
                _log_event(session_id, {"event": "procedure_error", "error": str(exc)})
        next_key = str(decision.get("next_key") or "").strip().lower()
        if decision.get("done") or not next_key:
            status = "RESOLVED"
            _log_event(session_id, {"event": "resolved", "attempt": attempt, "thought": thought})
            break

        if next_key not in ALLOWED_KEYS:
            history.append(f"essai {attempt} : touche '{next_key}' refusee (seuls fleches, enter, tab et 1..9 sont autorises)")
            _log_event(session_id, {"event": "key_refused", "attempt": attempt, "key": next_key})
            continue
        # Ecran critique (sauvegarde / chargement / suppression / quitter) : jamais d'enter
        # exploratoire, pour ne pas ecraser ni supprimer une sauvegarde en sondant.
        entry_notes = ((entry or {}).get("notes") or []) if entry is not None else []
        entry_label = (entry or {}).get("label") or "" if entry is not None else ""
        if next_key == "enter" and (
            (state.get("menu") or {}).get("screen_id") in ("saveload_p", "message_box")
            or _screen_is_sensitive(objective, thought, known_text, entry_label, *entry_notes)
        ):
            history.append(
                f"essai {attempt} : touche 'enter' refusee (ecran sensible : sauvegarde/chargement/suppression/quitter, "
                "aucune validation exploratoire autorisee)"
            )
            _log_event(session_id, {"event": "key_refused", "attempt": attempt, "key": "enter", "reason": "sensitive_screen"})
            continue
        if history and sum(1 for h in history if h.startswith(f"essai ") and f" {next_key} ->" in h) >= 2:
            history.append(f"essai {attempt} : touche '{next_key}' deja testee 2 fois sur cet ecran, choisis-en une autre")
            continue

        if not _apply_probe(next_key, attempt):
            break

    result["status"] = status
    result["history"] = history
    result["learned"] = learned_all
    final_entry = knowledge.get(entry["id"]) if entry is not None else None
    result["knowledge_text"] = UIKnowledge.format_for_prompt(final_entry) if final_entry else "\n".join(
        f"touche {i['key']} -> {i['effect']}" for i in learned_all
    )
    if status == "SCREEN_CHANGED":
        result["knowledge_text"] = ""
    result["summary"] = thought
    _log_event(session_id, {"event": "end", **{k: result.get(k) for k in ("status", "probes")}})
    return result


def run_sondeur_turn(
    backend: Any,
    input_report: HandoffReport | None = None,
    session_id: str = "default",
    next_seq: int = 1,
    dry_run: bool = False,
    max_probes: int = 8,
    driver_adapter: Any = None,
    goal: str = "",
    knowledge: UIKnowledge | None = None,
) -> HandoffReport:
    """Tour du Sondeur dans le relais : renvoie la connaissance acquise en directive a l'appelant."""
    if input_report and input_report.data.get("ui_mode") in ("TERMINAL", "HUD_INGAME"):
        terminal = input_report.data["ui_mode"] == "TERMINAL"
        return expertise.refusal("Sondeur", {"reason": "Interface déjà identifiée, aucune sonde clavier.",
                                           "suggested_nest": "Enigmes" if terminal else ""},
                                 input_report, session_id, next_seq)
    if driver_adapter is not None:
        probe_driver = driver_adapter
    elif not dry_run:
        import kotor2_driver as driver_mod  # type: ignore[no-redef]

        probe_driver = LiveProbeDriver(driver_mod, driver_mod.resolve_remote_url("auto"))
    else:
        probe_driver = DryProbeDriver()

    objective = str(
        (input_report.question if input_report else "")
        or (input_report.reason if input_report else "")
        or (input_report.directive if input_report else "")
        or goal
        or "Comprendre l'ecran affiche et comment agir dessus au clavier."
    ).strip()
    res = explore_screen(
        backend,
        objective=objective,
        probe_driver=probe_driver,
        knowledge=knowledge,
        max_probes=max_probes,
        session_id=session_id,
    )
    if res.get("status") == "OUT_OF_SCOPE":
        return expertise.refusal("Sondeur", res["refusal"], input_report or HandoffReport(question=objective),
                                 session_id, next_seq)
    directive = _truncate_lines(res.get("knowledge_text") or "")
    if res.get("summary"):
        directive = _truncate_lines(f"{directive}\nMarche a suivre : {res['summary']}")
    caller = input_report.from_nest if input_report else ""
    explore_status = str(res.get("status") or "ERROR")
    if explore_status == "STOPPED":
        to_nest = "Organisateur"
        status = "STOPPED_BY_USER"
    elif explore_status in ("BACKEND_ERROR", "ACTION_ERROR"):
        to_nest = "Resolveur" if caller == "Joueur" else "Organisateur"
        status = "ESCALATE" if to_nest == "Resolveur" else explore_status
    else:
        to_nest = caller if caller in ("Joueur", "Resolveur", "Organisateur") else "Joueur"
        status = "RESUME" if explore_status in ("RESOLVED", "BUDGET", "SCREEN_CHANGED") else explore_status
    return HandoffReport(
        session_id=session_id,
        seq=next_seq,
        from_nest="Sondeur",
        to_nest=to_nest,
        incident_id=input_report.incident_id if input_report else "",
        status=status,
        reason=f"Ecran explore en {res.get('probes', 0)} essai(s) : {res.get('status')}",
        directive=directive,
        directive_ttl_steps=4,
        summary_md=f"Objectif : {objective}\n\n{directive or '(aucune conclusion)'}",
        data={
            "probes": res.get("probes", 0),
            "learned": res.get("learned", []),
            "history": res.get("history", []),
            "explore_status": res.get("status"),
        },
    )
