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
from core.ui_knowledge import UIKnowledge, screen_signature, signature_distance  # noqa: E402

PROMPT_PATH = NEST_DIR / "documentation" / "probe_prompt.md"
JOURNAL_NAME = "sondeur.jsonl"
IMAGE_MAX_WIDTH = 1024
MAX_DIRECTIVE_LINES = 12
# Touches que le Sondeur a le droit de tester : jamais `esc` (risque de quitter l'ecran a comprendre).
ALLOWED_KEYS = ("up", "down", "left", "right", "enter", "tab", *(str(d) for d in range(1, 10)))
MAX_BACKEND_ERRORS = 2


def load_system_prompt() -> str:
    if PROMPT_PATH.is_file():
        return PROMPT_PATH.read_text(encoding="utf-8").strip()
    return (
        "Tu es le Sondeur de KotOR 2 : vous testez une touche a la fois sur un ecran inconnu et "
        'vous concluez son effet. Repondez uniquement en JSON {"thought","learned","next_key","done"}.'
    )


class LiveProbeDriver:
    """Sondes sur le vrai jeu, via le module pilote (ou le serveur :8081 quand il tourne)."""

    def __init__(self, driver_mod: Any, remote_url: str | None) -> None:
        self.driver_mod = driver_mod
        self.remote_url = remote_url

    def capture(self) -> Any:
        return self.driver_mod.do_capture(grid=False, focus=False, remote_url=self.remote_url)

    def probe(self, key: str) -> dict[str, Any]:
        return self.driver_mod.probe_key(key, remote_url=self.remote_url)


class DryProbeDriver:
    """Aucune entree envoyee : pour les tests et le mode dry-run."""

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
    mime, image_b64 = encode_pil_image_b64(image, max_width=IMAGE_MAX_WIDTH, fmt="PNG" if image is not None and image.width <= 700 else "JPEG", quality=90)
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
    system_prompt = load_system_prompt()
    result: dict[str, Any] = {
        "status": "BUDGET",
        "probes": 0,
        "learned": [],
        "knowledge_text": "",
        "summary": "",
        "history": [],
    }
    _log_event(session_id, {"event": "start", "objective": objective, "max_probes": max_probes})

    try:
        img = probe_driver.capture()
    except Exception as exc:
        _log_event(session_id, {"event": "capture_error", "error": str(exc)})
        img = None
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
    last_image = img
    backend_errors = 0
    action_errors = 0
    status = "BUDGET"
    thought = ""
    start_attempt = 1

    def _apply_probe(key_to_test: str, attempt_num: int) -> bool:
        """Execute une sonde, met a jour l'historique et re-synchronise `entry` si l'ecran a bascule."""
        nonlocal entry, known_text, last_image, action_errors, status
        try:
            res = probe_driver.probe(key_to_test)
        except Exception as exc:
            action_errors += 1
            history.append(f"essai {attempt_num} : {key_to_test} -> ERREUR : {exc}")
            _log_event(session_id, {"event": "probe_error", "attempt": attempt_num, "key": key_to_test, "error": str(exc)})
            if "STOPPED_BY_USER" in str(exc):
                status = "STOPPED"
                return False
            if action_errors >= 2:
                status = "ACTION_ERROR"
                return False
            return True
        change = res.get("change") or {}
        result["probes"] += 1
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
        if entry is not None:
            try:
                knowledge.learn(entry["id"], probe_count=1)
            except Exception:
                pass
        last_image = res.get("comparison_image") or last_image

        # Detection objective d'un changement d'ecran (ex. sous-ecran ouvert apres `enter`)
        if entry is not None and entry.get("sig") and change.get("changed_cells"):
            try:
                after_img = res.get("after_image") or probe_driver.capture()
                if after_img is not None:
                    after_sig = screen_signature(after_img)
                    # Hysteresis : evite les faux changements d'ecran lors d'une simple rotation d'apercu 3D.
                    switch_threshold = max(knowledge.threshold * 2.5, 11.0)
                    if signature_distance(entry.get("sig"), after_sig) > switch_threshold:
                        prev_id = entry["id"]
                        knowledge.learn(prev_id, key=key_to_test, effect="fait basculer vers un autre ecran")
                        new_entry, new_created = knowledge.ensure_screen(after_img)
                        entry = new_entry
                        known_text = UIKnowledge.format_for_prompt(entry)
                        history.append(f"  -> changement d'ecran detecte ({prev_id} -> {entry['id']})")
                        _log_event(
                            session_id,
                            {"event": "screen_changed", "from_screen": prev_id, "to_screen": entry["id"], "new": new_created},
                        )
            except Exception:
                pass
        return True

    # Si `first_key` est fourni par l'appelant (ex. action `probe` de chargen), sonder tout de suite sans gaspiller un appel Vision !
    fk = str(first_key or "").strip().lower()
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

        thought = str(decision.get("thought") or "").strip()
        for item in _normalize_learned(decision.get("learned")):
            learned_all.append(item)
            if entry is not None:
                try:
                    knowledge.learn(entry["id"], key=item["key"], effect=item["effect"])
                except Exception:
                    pass
            _log_event(session_id, {"event": "learned", **item})

        next_key = str(decision.get("next_key") or "").strip().lower()
        if decision.get("done") or not next_key:
            status = "RESOLVED"
            _log_event(session_id, {"event": "resolved", "attempt": attempt, "thought": thought})
            break

        if next_key not in ALLOWED_KEYS:
            history.append(f"essai {attempt} : touche '{next_key}' refusee (seuls fleches, enter, tab et 1..9 sont autorises)")
            _log_event(session_id, {"event": "key_refused", "attempt": attempt, "key": next_key})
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
        status = "RESUME" if explore_status in ("RESOLVED", "BUDGET") else explore_status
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
