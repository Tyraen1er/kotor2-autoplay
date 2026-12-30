"""Mémoire de campagne bornée. Seule une observation peut confirmer un effet."""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

from core.paths import SESSIONS_DIR

EFFECTS = ("moved", "dialogue_opened", "dialogue_closed", "module_changed",
           "target_changed", "target_damaged", "ui_changed", "quest_updated", "combat_ended", "world_resumed")
# Un changement d'interface ou de cible peut être immédiat, même en pause.
WORLD_EFFECTS = {"moved", "dialogue_opened", "target_damaged", "combat_ended", "module_changed"}
_JOURNAL = re.compile(r"(?:journal|qu[eê]te|quest).{0,30}(?:mis[e]? à jour|updated|ajout|termin|reçu)"
                      r"|(?:nouvelle|new|completed) (?:qu[eê]te|quest)", re.I)


def short(value: Any, limit: int = 150) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def snapshot(gs: dict, mode: str) -> dict:
    return {
        "module": short(gs.get("module"), 40).lower(), "mode": mode,
        "fresh": gs.get("fresh") is True, "tick": gs.get("tick"),
        "paused": gs.get("paused"), "pause_mask": gs.get("pause_mask"),
        "unpaused_samples": gs.get("unpaused_samples"),
        "x": gs.get("x"), "y": gs.get("y"), "combat": gs.get("combat"),
        "dialogue": gs.get("dlg_active"), "quest": short(gs.get("quest_revision"), 48),
        "target_valid": gs.get("target_valid"), "target_name": short(gs.get("target_name"), 80),
        "target": gs.get("target_id") if gs.get("target_valid") else None,
        "hp": gs.get("target_hp"),
        "popup_ok": gs.get("_popup_ok") if isinstance(gs.get("_popup_ok"), bool) else None,
    }


def waiting_for_world(effect: str, a: dict, b: dict) -> bool:
    """Le tick Windows seul ne prouve aucune reprise entre deux mesures en pause."""
    if effect not in WORLD_EFFECTS or a.get("world_ran"):
        return False
    if a.get("paused") is not True or b.get("paused") is not True:
        return False
    old, new = a.get("unpaused_samples"), b.get("unpaused_samples")
    return old is None or new is None or old == new


def verify(effect: str, a: dict, b: dict, journal: bool) -> str:
    """Ne pas confondre télémétrie absente, résultat négatif et action exécutée."""
    if effect == "quest_updated" and journal:
        return "observed"
    # Le HUD peut rester figé quand une console s'ouvre. Seule l'interface
    # observée sur l'image est alors vérifiable, pas les données du moteur.
    if effect == "ui_changed" and a["mode"] == "HUD_INGAME" and b["mode"] == "TERMINAL":
        return "observed"
    if effect == "world_resumed":
        if not (a["fresh"] and a["mode"] == "HUD_INGAME" and a.get("paused") is True
                and a.get("pause_mask") == 2):
            return "unknown"
        # smart_step a vu un relevé hors pause avant de rétablir la pause.
        if a.get("world_ran") is True:
            return "observed"
        old, new = a.get("unpaused_samples"), b.get("unpaused_samples")
        if (b["fresh"] and a["module"] and a["module"] == b["module"]
                and type(old) is int and type(new) is int and 0 < (new - old) % (2**32) < 2**31):
            return "observed"
        return "unknown"
    if not (a["fresh"] and b["fresh"]) or (a["tick"] is not None and a["tick"] == b["tick"]):
        return "unknown"
    if effect != "module_changed" and a["module"] != b["module"]:
        return "unknown"
    if effect == "module_changed" and a["module"] and b["module"]:
        ok = a["module"] != b["module"]
    elif effect == "moved" and all(type(s[k]) in (int, float) for s in (a, b) for k in ("x", "y")):
        ok = math.hypot(a["x"] - b["x"], a["y"] - b["y"]) >= 0.45
    elif effect == "target_changed":
        if a["target_valid"] is False and b["target_valid"] is True:
            return "observed"
        if a["target"] is not None and b["target"] is not None:
            ok = a["target"] != b["target"]
        elif (a["target_valid"] and b["target_valid"] and a["target_name"] and b["target_name"]
              and a["target_name"] != b["target_name"]):
            return "observed"
        else:
            return "unknown"
    elif (effect == "target_damaged" and a["target"] is not None and a["target"] == b["target"]
          and all(type(s["hp"]) in (int, float) for s in (a, b))):
        ok = b["hp"] < a["hp"]
    elif effect in ("dialogue_opened", "dialogue_closed"):
        desired = effect == "dialogue_opened"
        if a["dialogue"] is None or a["dialogue"] == desired or b["dialogue"] is None:
            return "unknown"
        ok = b["dialogue"] is desired
    elif effect == "combat_ended" and a["combat"] and b["combat"] is not None:
        ok = b["combat"] is False
    elif effect == "ui_changed":
        if a["mode"] != b["mode"]:
            ok = True
        elif a.get("popup_ok") is not None and b.get("popup_ok") is not None:
            if a["popup_ok"] != b["popup_ok"]:
                ok = True
            elif a["popup_ok"] is True and b["popup_ok"] is True:
                ok = False
            else:
                return "unknown"
        else:
            return "unknown"
    elif effect == "quest_updated" and a["quest"] and b["quest"]:
        ok = a["quest"] != b["quest"]
    else:
        return "unknown"
    if ok:
        return "observed"
    return "unknown" if waiting_for_world(effect, a, b) else "not_observed"


class Campaign:
    def __init__(self, session_id: str, sessions_dir: Path | None = None):
        self.path = Path(sessions_dir or SESSIONS_DIR) / session_id / "campaign_memory.json"
        self.data = {"schema": 1, "facts": [], "attempts": [], "failures": 0}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if (isinstance(raw, dict) and raw.get("schema") == 1
                    and isinstance(raw.get("facts"), list) and isinstance(raw.get("attempts"), list)
                    and type(raw.get("failures")) is int
                    and all(isinstance(row, dict) for row in raw["attempts"])
                    and isinstance(raw.get("journal", []), list)
                    and all(isinstance(text, str) for text in raw.get("journal", []))
                    and isinstance(raw.get("review", ""), str)):
                self.data = raw
        except (OSError, ValueError):
            pass

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def focus(self, objective_id: int, *, renewed: bool):
        """Conserver les faits de campagne pour le Résolveur, isoler les tentatives du Joueur."""
        if self.data.get("objective_id") != objective_id or renewed:
            for field in ("subgoal", "hypothesis", "intent", "pending", "feedback", "review"):
                self.data.pop(field, None)
            self.data.update(objective_id=objective_id, gestures=[], attempts=[], failures=0)
            self.save()

    def local_brief(self) -> str:
        return "\n".join(f"{short(row.get('action'), 90)} → {row.get('expected_result', '')} "
                         f"[{row.get('result', '?')}]" for row in self.data["attempts"][-3:])

    def plan(self, decision: dict):
        for key in ("subgoal", "hypothesis", "intent"):
            if key in decision and isinstance(decision[key], str):
                self.data[key] = short(decision[key])
        self.save()

    def attempt(self, action: str, effect: str, gs: dict, mode: str, status: str, feedback: str = "",
                *, world_ran: bool = False, time_only: bool = False):
        """Une ligne par lot. Un pas de simulation peut achever le lot précédent."""
        d = self.data
        if feedback:
            d["feedback"] = short(feedback[-500:], 500)
        if d.get("pending") and d["attempts"]:
            prior = d["attempts"][-1]
            if time_only and status == "executed" and (not effect or effect == prior.get("expected_result")):
                d["pending"]["world_ran"] = world_ran or d["pending"].get("world_ran", False)
                prior["continuation"] = short(action, 80)
                self.save()
                return
            # Une intention concurrente ne doit pas recevoir le crédit de l'ancienne.
            prior["result"] = "unknown"
            d.pop("pending")
            d["failures"] = 0

        row = dict(action=short(action, 180), intent=d.get("intent", ""), result=status)
        if effect in EFFECTS:
            row["expected_result"] = effect
            if status == "executed":
                d["pending"] = dict(snapshot(gs, mode), world_ran=world_ran)
                row["result"] = "pending"
        if row["result"] != "pending":
            d["failures"] = 0
        d["attempts"] = (d["attempts"] + [row])[-5:]
        self.save()

    def observe(self, gs: dict, mode: str, feedback: str) -> dict | None:
        d = self.data
        now = snapshot(gs, mode)
        events = []
        journal = _JOURNAL.search(feedback + " " + d.pop("feedback", ""))
        if now["fresh"]:
            for field in ("module", "quest"):
                if not now[field]:
                    continue
                prev = d.get(field)
                d[field] = now[field]
                if prev and prev != now[field]:
                    events.append(f"{field} {prev} → {now[field]}")
        if journal:
            events.append(short(journal.group()))
        if events:
            d["review"] = " / ".join(events)
        for text in events + feedback.splitlines()[-2:]:
            fact = short(text)
            if fact and fact not in d["facts"]:
                d["facts"] = (d["facts"] + [fact])[-6:]
        prior = d.pop("pending", None)
        verdict = None
        if prior and d["attempts"]:
            row = d["attempts"][-1]
            try:
                result = verify(row["expected_result"], prior, now, bool(journal))
            except (TypeError, KeyError, ValueError):
                result = "unknown"
            if (result == "unknown" and prior.get("fresh") and now["fresh"]
                    and prior.get("module") == now["module"]
                    and waiting_for_world(row.get("expected_result"), prior, now)):
                d["pending"] = prior
                result = "pending"
            else:
                d["failures"] = d["failures"] + 1 if result == "not_observed" else 0
            row["result"] = result
            verdict = row.copy()
        self.save()
        return verdict

    def quests(self, rows: list[dict]):
        """Comparer uniquement des sauvegardes vérifiées de la campagne courante."""
        before = self.data.get("quest_states")
        current = {short(q["Tag"], 80): q["State"] for q in rows if q.get("Tag")}
        changed = [q for q in rows if q.get("Tag") and before is not None
                   and before.get(short(q["Tag"], 80)) != q["State"]]
        self.data["quest_states"] = current
        if changed:
            self.data["review"] = "Journal actualisé sur sauvegarde vérifiée"
        selected = changed[-2:] or [q for q in rows if not q.get("Completed")][-2:]
        self.data["journal"] = [f"{short(q.get('Name') or q.get('Tag'), 60)} ({q['State']}) "
                                f"{short(q.get('Text'), 140)}" for q in selected]
        self.save()

    def reset_after_load(self):
        self.data = {"schema": 1, "facts": [], "attempts": [], "failures": 0,
                     "review": "Sauvegarde rechargée, réévaluer la situation."}
        self.save()

    def brief(self) -> str:
        d = self.data
        blocks = [f"{k}={short(d.get(k))}" for k in ("module", "subgoal", "hypothesis", "intent") if d.get(k)]
        if d.get("pending"):
            blocks.append("Effet en attente. Si le HUD le permet, step fait avancer le jeu, wait le laisse en pause.")
        last = d["attempts"][-1] if d["attempts"] else {}
        if last.get("expected_result") == "world_resumed" and last.get("result") == "observed":
            blocks.append("Reprise confirmée. La pause de réflexion est normale. Poursuis l'objectif sans répéter Espace.")
        if d.get("journal"):
            blocks.append("Dernière sauvegarde vérifiée " + " | ".join(d["journal"]))
        if d["facts"]:
            blocks.append("Observations moteur " + " | ".join(short(s, 100) for s in d["facts"][-4:]))
        for row in d["attempts"][-3:]:
            if isinstance(row, dict):
                blocks.append(f"{short(row.get('action'), 90)} → {row.get('expected_result', '')} "
                              f"[{row.get('result', '?')}]")
        return "\n".join(blocks)[:1900]
