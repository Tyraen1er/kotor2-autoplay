"""Séquences du Sondeur. L'agent choisit un identifiant, jamais du code à exécuter."""
from __future__ import annotations

from core.paths import STOP_REQUEST_PATH
from core.ui_knowledge import SIG_COLS, SIG_ROWS, UIKnowledge, screen_signature, signature_distance

KEYS = ("up", "down", "left", "right", "tab")


def _valid(sig):
    return isinstance(sig, list) and len(sig) == SIG_COLS * SIG_ROWS and all(type(n) is int and 0 <= n <= 255 for n in sig)


def _matches(sig, expected):
    return (_valid(sig) and _valid(expected) and signature_distance(sig, expected) <= 2.0
            and max(abs(x - y) for x, y in zip(sig, expected)) <= 10)


def learn(knowledge: UIKnowledge, screen_id: str, proposal, trace: list) -> bool:
    """N'accepter que la fin exacte d'une expérience réellement mesurée."""
    if not isinstance(proposal, dict) or not isinstance(proposal.get("effect"), str):
        return False
    keys = proposal.get("keys")
    effect = " ".join(proposal["effect"].split())[:100]
    if not effect or not isinstance(keys, list) or not 1 <= len(keys) <= min(3, len(trace)):
        return False
    steps = trace[-len(keys):]
    if keys != [s["key"] for s in steps] or any(k not in KEYS for k in keys):
        return False
    for i, step in enumerate(steps):
        if (step["screen"] != screen_id or not _valid(step["before"]) or not _valid(step["after"])
                or _matches(step["before"], step["after"])
                or (i and not _matches(steps[i - 1]["after"], step["before"]))):
            return False
    return knowledge.store_procedure(screen_id, effect, steps)


def replay(knowledge, identifier, mode, pilot) -> dict:
    """Arrêt au premier écart de focus, de mode, d'effet ou de disponibilité."""
    fail = {"ok": False, "error": "PROCEDURE_GUARD"}
    stop = {"ok": False, "stopped": True, "stop_reason": "STOPPED_BY_USER"}
    if mode not in ("CHARGEN", "MODAL_GUI") or not pilot or not isinstance(identifier, str):
        return fail
    if STOP_REQUEST_PATH.is_file():
        return stop
    img = pilot.capture()
    entry, _ = knowledge.match(img)
    if not entry or entry.get("stale"):
        return fail
    record = next((p for p in entry.get("procedures", []) if p.get("id") == identifier), {})
    steps = record.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 3:
        return fail
    for i, step in enumerate(steps):
        if (not isinstance(step, dict) or step.get("key") not in KEYS or step.get("screen") != entry["id"]
                or not _valid(step.get("before")) or not _valid(step.get("after"))
                or _matches(step["before"], step["after"])
                or (i and not _matches(steps[i - 1]["after"], step["before"]))):
            return fail
    for step in steps:
        if pilot.mode(img) != mode or not _matches(screen_signature(img), step["before"]):
            return fail
        if STOP_REQUEST_PATH.is_file():
            return stop
        result = pilot.probe(step["key"])
        if (STOP_REQUEST_PATH.is_file() or result.get("stopped") or result.get("status_code") == 423
                or result.get("stop_reason") == "STOPPED_BY_USER"):
            return stop
        if not result.get("ok") or not (result.get("change") or {}).get("changed_cells"):
            return fail
        img = result.get("after_image") or pilot.capture()
        if not _matches(screen_signature(img), step["after"]) or pilot.mode(img) != mode:
            return fail
    return {"ok": True, "steps": len(steps)}
