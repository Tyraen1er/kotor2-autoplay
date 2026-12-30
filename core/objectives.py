"""Pile de session. Le Résolveur choisit le plan, le pilote ne constate que des faits."""
from __future__ import annotations

import json
import math
from pathlib import Path

from core.campaign import short
from core.handoff import HandoffReport, _atomic_write_text
from core.paths import SESSIONS_DIR

KINDS = {"ATTEINDRE", "OUVRIR", "FOUILLER", "PARLER", "UTILISER_TERMINAL",
         "COMBATTRE", "FRANCHIR", "DIALOGUE", "EXAMINER"}
MAX_STOCK = 8


def situation(gs, mode):
    return {"module": short(gs.get("module"), 40).lower(), "combat": bool(gs.get("combat")),
            "dialogue": bool(gs.get("dlg_active") or mode in ("DIALOGUE", "DIALOGUE_OR_CUTSCENE")),
            "terminal": mode == "TERMINAL"}


def describe(obj):
    return f"{obj['kind']} {obj['target']} — réussite attendue : {obj['success']}"


def _validate(raw, module):
    if not isinstance(raw, dict):
        raise ValueError("Objectif absent")
    kind = short(raw.get("kind"), 40).upper()
    target = short(raw.get("target"), 100)
    success = short(raw.get("success"), 200)
    if kind not in KINDS or not target or not success:
        raise ValueError("Chaque objectif exige kind, target et success")
    return dict(kind=kind, target=target, success=success,
                module=short(raw.get("module"), 40).lower() or module)


class ObjectiveStack:
    """Un fichier par session, sous le verrou du relais. Le sommet est à l'indice zéro."""

    def __init__(self, session_id, mission="", sessions_dir=None):
        self.path = Path(sessions_dir or SESSIONS_DIR) / session_id / "objectives.json"
        if self.path.is_file():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state.get("schema") != 1 or not isinstance(self.state.get("stack"), list):
                raise ValueError("Pile de session illisible")
        else:
            self.state = {"schema": 1, "mission": short(mission, 400) or "Progresser dans KotOR II",
                          "serial": 0, "stack": [], "history": []}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(self.path, json.dumps(self.state, ensure_ascii=False, indent=2))

    @property
    def top(self):
        return self.state["stack"][0] if self.state["stack"] else {}

    def brief(self):
        return json.dumps({"mission": self.state["mission"], "pile": self.state["stack"],
                           "derniers_resultats": self.state["history"][-3:]}, ensure_ascii=False)

    def _pop(self, evidence):
        current = self.state["stack"].pop(0)
        row = dict(id=current["id"], target=current["target"], kind=current["kind"],
                   evidence=short(evidence, 180))
        self.state["history"] = (self.state["history"] + [row])[-12:]

    def accept(self, report):
        """Un message ancien ou une simple déclaration du modèle ne dépile jamais."""
        data = report.data
        if data.get("reset_plan"):
            self.state.update(stack=[], history=[])
            self.save()
            return False
        if (report.from_nest != "Joueur" or report.status != "OBJECTIVE_REACHED" or not self.top
                or data.get("objective_id") != self.top["id"] or data.get("verified") is not True):
            return False
        self._pop(report.reason)
        self.save()
        gs = report.game_state
        return bool(self.top and not data.get("review") and data.get("ui_mode") == "HUD_INGAME"
                    and controlled(gs) and self.top["module"] == str(gs.get("module")).lower())

    def apply(self, payload, origin):
        """Valider le lot entier avant de modifier le plan. Un détour préserve le reste."""
        operation = str(payload.get("operation", "")).lower()
        items = payload.get("objectives", [])
        if operation not in {"replace", "insert", "resume", "confirm"}:
            raise ValueError("Opération de plan inconnue")
        if not isinstance(items, list) or len(items) > 4:
            raise ValueError("Un à quatre objectifs par proposition")
        if operation in ("replace", "insert") and not items:
            raise ValueError("Plan vide")
        if operation == "resume" and items:
            raise ValueError("resume conserve le plan courant")
        module = short(origin.game_state.get("module"), 40).lower()
        added = [_validate(raw, module) for raw in items]
        old = self.state["stack"]
        if operation == "confirm":
            if (not self.top or origin.from_nest != "Joueur" or origin.status != "OBJECTIVE_REACHED"
                    or origin.data.get("objective_id") != self.top["id"]
                    or origin.data.get("verified") or not short(payload.get("evidence"))):
                raise ValueError("Confirmation sans observation liée à l'objectif")
            old = old[1:]
        if operation == "replace":
            old = []
        if not 1 <= len(added) + len(old) <= MAX_STOCK:
            raise ValueError("Prévoir la suite, avec huit objectifs au plus")
        active = (added or old)[0]
        if (module and origin.game_state.get("fresh") and active["module"]
                and active["module"] != module):
            raise ValueError("Le premier objectif doit appartenir au module actuel")
        if operation == "confirm":
            self._pop(payload["evidence"])
        for item in added:
            self.state["serial"] += 1
            item["id"] = self.state["serial"]
        self.state["stack"] = added + old
        self.save()

    def assign(self, session_id, seq, origin, directive="", automatic=False):
        if not self.top:
            raise ValueError("Aucun objectif à confier au Joueur")
        self.state["slices"] = 0
        self.state["baseline"] = situation(origin.game_state, origin.data.get("ui_mode"))
        self.save()
        return HandoffReport(session_id=session_id, seq=seq, from_nest="Resolveur", to_nest="Joueur",
                             incident_id=origin.incident_id, status="RESUME",
                             directive=short(directive, 400), directive_ttl_steps=4,
                             summary_md=describe(self.top), game_state=origin.game_state,
                             data={"objective": dict(self.top), "automatic": automatic})

    def player_result(self, report):
        if report.status in ("STOPPED_BY_USER", "BACKEND_ERROR", "GAME_NOT_RUNNING", "ACTION_ERROR"):
            return
        if self.top:
            report.data["objective_id"] = self.top["id"]
        if report.status == "CONTINUE":
            self.state["slices"] = self.state.get("slices", 0) + 1
            self.save()
            if self.state["slices"] < 3:
                report.data["objective"] = dict(self.top)
                return
            report.status = "OBJECTIVE_BLOCKED"
            report.reason = "Trois tranches sans validation du même objectif. Réévaluer l'approche."
        if report.status == "DONE":
            report.status = "OBJECTIVE_REACHED"
            report.data["verified"] = False
            report.reason = short(report.summary_md, 320)
        elif report.status == "ESCALATE":
            report.status = "OBJECTIVE_BLOCKED"
        if report.status in ("PLAN_REQUIRED", "INTERRUPTION", "OBJECTIVE_REACHED", "OBJECTIVE_BLOCKED"):
            report.to_nest = "Resolveur"
            report.incident_id = f"{report.session_id}-inc-{report.seq:04d}"


def controlled(gs):
    return bool(gs.get("fresh") and gs.get("ingame") and gs.get("leader_valid") and gs.get("hud_visible")
                and gs.get("module") and not gs.get("combat") and not gs.get("dlg_active")
                and not gs.get("_popup_ok") and (gs.get("age_s") or 0) <= 0.8
                and (gs.get("menu") or {}).get("screen_id") in (None, "none", "hud", "unknown")
                and ((gs.get("paused") is True and gs.get("pause_mask") == 2)
                     or (gs.get("paused") is False and gs.get("pause_mask") == 0)))


def exact_poi(obj, gs, area):
    """Refuser les substitutions, les homonymes et les cartes d'un autre module."""
    module = str(gs.get("module") or "").lower()
    if not area or module != obj["module"] or area.module.lower() != module:
        return None
    target = obj["target"].casefold()
    matches = [p for p in area.pois if target in (
        str(p.get("poi_key") or "").casefold(), f"{p.get('kind')}:{p.get('tag')}".casefold(),
        *p.get("aliases", ()), *p.get("alias_keys", ()))]
    if len(matches) != 1 or not matches[0].get("poi_key") or matches[0].get("count", 1) != 1:
        return None
    poi = matches[0]
    if not all(type(v) in (float, int) and math.isfinite(v)
               for v in (gs.get("x"), gs.get("y"), poi.get("x"), poi.get("y"))):
        return None
    if distance(gs, poi) <= 2.2:
        try:
            surface = getattr(area, "surface", None)
            if surface and not surface.approach_ok((gs["x"], gs["y"]), (poi["x"], poi["y"])):
                return dict(poi, behind_wall=True)
        except (ValueError, ImportError, OSError):
            return None
    return poi


def distance(gs, poi):
    return math.hypot(gs["x"] - poi["x"], gs["y"] - poi["y"])


def target_matches(gs, poi):
    if not gs.get("target_valid") or not gs.get("target_id"):
        return False
    tx, ty = gs.get("target_x"), gs.get("target_y")
    return (type(tx) in (float, int) and type(ty) in (float, int)
            and math.hypot(tx - poi["x"], ty - poi["y"]) <= 0.45
            and math.hypot(tx - gs["x"], ty - gs["y"]) <= 2.2)


def pilot_action(obj, gs, mode, poi, tried):
    """Un seul geste à la fois, toujours revalidé avant exécution par le Joueur."""
    if (mode != "HUD_INGAME" or not controlled(gs) or not poi
            or obj["kind"] not in ("ATTEINDRE", "OUVRIR", "FOUILLER", "UTILISER_TERMINAL", "PARLER")):
        return None
    required = {"FOUILLER": "container", "PARLER": "npc", "UTILISER_TERMINAL": "terminal"}
    if obj["kind"] in required and poi.get("kind") != required[obj["kind"]]:
        return None
    if "r" in tried:
        if ("step" not in tried and gs.get("paused") is True and target_matches(gs, poi)
                and poi["kind"] in ("terminal", "container", "door", "npc")):
            return {"intent": "Laisser agir l'interaction", "gesture": "step", "expected_result": "ui_changed",
                    "actions": [{"action": "step", "args": {"duration": 1.0}}]}
        return None
    if distance(gs, poi) > 2.2 or poi.get("behind_wall"):
        key, action, effect = "navigate", {"action": "navigate", "args": {"target": poi["poi_key"]}}, "moved"
    elif obj["kind"] == "ATTEINDRE" or poi.get("kind") not in ("terminal", "container", "door", "npc", "workbench"):
        return None
    elif target_matches(gs, poi):
        key, action, effect = "r", {"action": "press", "args": {"key": "r"}}, "ui_changed"
    else:
        key, action, effect = "e", {"action": "press", "args": {"key": "e"}}, "target_changed"
    if key in tried:
        return None
    return {"intent": describe(obj), "actions": [action], "expected_result": effect, "gesture": key}


def assess(obj, baseline, gs, mode, poi, review, tried):
    """Seules les conditions mécaniques de ces types sont vérifiables sans arbitrage."""
    now = situation(gs, mode)
    module_changed = bool(gs.get("fresh") and baseline.get("module") and now["module"]
                          and now["module"] != baseline["module"])
    if obj["kind"] == "FRANCHIR" and module_changed and now["module"] == obj["target"].lower():
        return "OBJECTIVE_REACHED", "Module atteint " + now["module"]
    if module_changed or (gs.get("fresh") and obj["module"] and now["module"] != obj["module"]):
        return "INTERRUPTION", "Changement de module vers " + now["module"]
    if review:
        return "INTERRUPTION", short(review, 240)
    if gs.get("fresh") and now["combat"] and not baseline.get("combat") and obj["kind"] != "COMBATTRE":
        return "INTERRUPTION", "Combat imprévu"
    if now["dialogue"] and not baseline.get("dialogue"):
        return "INTERRUPTION", "Dialogue ouvert, réévaluer les choix"
    if now["terminal"] and not baseline.get("terminal"):
        if obj["kind"] == "OUVRIR" and "r" in tried and obj["target"].lower().startswith("terminal:"):
            return "OBJECTIVE_REACHED", "Ouverture de la console constatée après interaction ciblée"
        if obj["kind"] != "UTILISER_TERMINAL":
            return "INTERRUPTION", "Console ouverte, vérifier ses options"
    if mode == "HUD_INGAME" and controlled(gs):
        if baseline.get("dialogue"):
            return "INTERRUPTION", "Dialogue terminé. Vérifier son résultat avant toute nouvelle interaction."
        if baseline.get("terminal") or "terminal" in tried:
            return "INTERRUPTION", "Console fermée. Vérifier le résultat avant de la rouvrir."
        if (obj["kind"] == "COMBATTRE" and (baseline.get("combat") or "combat" in tried)
                and gs.get("combat") is False and (gs.get("hp") is None or gs["hp"] > 0)):
            return "OBJECTIVE_REACHED", "Fin du combat constatée sur le HUD"
        if obj["kind"] == "ATTEINDRE" and poi and not poi.get("behind_wall") and distance(gs, poi) <= 2.2:
            return "OBJECTIVE_REACHED", f"{poi['poi_key']} à {distance(gs, poi):.2f} m"
    return None
