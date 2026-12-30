"""Mémoire des observations du personnage et des validations envoyées par le Joueur."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from core import paths

PANELS = {
    "abchrgen_p": "attributes", "skchrgen_p": "skills", "ftchrgen_p": "feats",
    "pwrlvlup_p": "powers", "maincg_p": "overview", "leveluppnl_p": "overview",
    "message_box": "alert",
}
CREATION = ("class_select", "mode_select", "portrait", "attributes", "skills", "feats", "name", "confirm")
LEVEL = ("attributes", "skills", "feats", "powers", "confirm")
MEMORY_PROMPT = """
step = étape affichée. Utilise overview pour le récapitulatif, alert pour une alerte et confirm pour la validation finale.
Ajoute au JSON "choice":"choix réellement vus dans cette étape, noms et rangs des dons ou pouvoirs, ou valeurs".
Indique "remaining":N si le solde de points est visible et "complete":true seulement si l'étape est prête à valider. Omettre si inconnu.
Ne recopie pas un objectif comme acquis. Au récapitulatif, vérifie les étapes traitées et ouvre la suivante disponible.
Le numéro affiché ne garantit pas un raccourci. Si une touche échoue, essaie les flèches puis valide la ligne sélectionnée.
L'image actuelle prime sur les souvenirs.
"""


def active_path() -> Path:
    return paths.RUNTIME_DIR / "character_progress.json"


def load_progress(file: Path | None) -> dict:
    if file is not None:
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            if (isinstance(data, dict) and data.get("version") == 1
                    and isinstance(data.get("profile"), dict) and isinstance(data.get("levels"), dict)
                    and type(data.get("last_level")) is int and 0 <= data["last_level"] <= 100):
                return data
        except (OSError, ValueError):
            pass
    return {}


def _save(file: Path | None, data: dict) -> None:
    if file is None:
        return
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        temp = file.with_suffix(f".{os.getpid()}.tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(file)
    except OSError as exc:
        print(f"[Joueur] Écriture de la mémoire impossible ({exc})", flush=True)


def _text(value: Any) -> str:
    return " ".join(value.split())[:120] if isinstance(value, str) else ""


def _values(menu: dict) -> str:
    return " ".join(f"{r['id']}={r['value']}" for r in menu.get("rows", ()))


class CharacterProgress:
    """Une création ou une montée. Les données antérieures restent explicitement historiques."""

    def __init__(self, plan: dict, file: Path | None = None, *, creation=False):
        self.file = file
        self.creation = creation
        self.level = 1 if creation else int(plan["current_level"])
        self.order = CREATION if creation else LEVEL
        if creation and str(plan.get("creation_mode", "")).lower() == "rapide":
            self.order = ("class_select", "mode_select", "portrait", "name", "confirm")
        self.profile = {k: plan[k] for k in ("archetype", "ruleset", "name", "class_fr") if k in plan}
        self.data = {} if creation else load_progress(file)
        if self.data and any(self.data["profile"].get(k) != self.profile.get(k) for k in ("archetype", "ruleset")):
            # Un autre profil ne doit ni hériter des choix ni écraser le personnage actif.
            self.data = {}
            self.file = None
        if not self.data:
            self.data = {"version": 1, "profile": self.profile, "last_level": 0, "levels": {}}
        self.record: dict = {}
        suffix = ".creation.json" if creation else ".pending.json"
        self.draft = self.file.with_suffix(suffix) if self.file else None
        self.reset()

    def reset(self):
        self.record = {"observed": {}, "submitted": [], "exited": []}
        self.last = ""
        self.count = 0
        self.seen: set[tuple] = set()
        self.probed = False
        self.confirm_sent = False
        self.waiting = ""

    def resume(self):
        pending = load_progress(self.draft)
        if (pending.get("profile") == self.data["profile"] and pending.get("pending_level") == self.level
                and pending.get("levels") == self.data["levels"]):
            record = pending.get("record")
            if (isinstance(record, dict) and isinstance(record.get("observed"), dict)
                    and all(isinstance(record.get(k), list) for k in ("submitted", "exited"))):
                self.record = record
                self.waiting = _text(record.get("waiting"))

    def checkpoint(self):
        self.record["waiting"] = self.waiting
        _save(self.draft, {**self.data, "pending_level": self.level, "record": self.record})

    def finish(self):
        # Un retour au HUD sans tentative de confirmation peut être une annulation.
        if not self.creation and not self.confirm_sent:
            self._clear_draft()
            return False
        self.data["levels"] = {k: v for k, v in self.data["levels"].items()
                               if k.isdecimal() and len(k) <= 3 and int(k) < self.level}
        self.record.pop("waiting", None)
        self.data["levels"][str(self.level)] = self.record
        self.data["last_level"] = self.level
        _save(self.file, self.data)
        if load_progress(self.file) == self.data:
            self._clear_draft()
        return True

    def _clear_draft(self):
        if self.draft:
            try:
                self.draft.unlink(missing_ok=True)
            except OSError as exc:
                print(f"[Joueur] Brouillon conservé ({exc})", flush=True)

    def brief(self) -> str:
        old = []
        special = []
        for lvl, record in self.data["levels"].items():
            if not (lvl.isdecimal() and len(lvl) <= 3 and int(lvl) < self.level and isinstance(record, dict)):
                continue
            values = record.get("observed")
            if not isinstance(values, dict):
                continue
            choices = ", ".join(f"{k}={_text(values[k])}" for k in LEVEL if _text(values.get(k)))
            if choices:
                old.append(f"N{lvl} {choices}")
            for k in ("feats", "powers"):
                if _text(values.get(k)):
                    special.append(f"N{lvl} {k}={_text(values[k])}")
        parts = ["MÉMOIRE PERSONNAGE (historique à vérifier)"]
        if old:
            parts.append("Niveaux précédents " + " / ".join(old[-2:])[-720:])
            if len(old) > 2 and special:
                parts.append("Dons et pouvoirs signalés " + " / ".join(special)[-650:])
        seen = self.record["observed"]
        if seen:
            parts.append("Derniers choix observés " + " | ".join(
                f"{k}={_text(seen[k])}" for k in self.order if _text(seen.get(k))))
        done = self.record["submitted"]
        if done:
            parts.append("Validation envoyée, à vérifier " + ", ".join(str(k) for k in done))
        if self.record["exited"]:
            parts.append("Sortie de panneau observée " + ", ".join(str(k) for k in self.record["exited"]))
        recent = self.record.get("last_enter")
        if recent in self.order and self.order.index(recent) + 1 < len(self.order):
            following = self.order[self.order.index(recent) + 1]
            parts.append(f"Entrée envoyée sur {recent}. Si le récapitulatif confirme ce choix, vérifier {following}.")
        rest = [k for k in self.order if k not in done]
        parts.append("Étapes à vérifier si proposées " + " → ".join(rest))
        if self.count >= 3:
            parts.append(f"{self.count} décisions sans progrès mesuré. Vérifie la sélection ou demande une sonde.")
        return "\n".join(parts)

    def observe(self, gs: dict):
        """Les mesures du moteur priment sur les libellés proposés par le modèle."""
        menu = gs.get("menu") or {}
        panel = PANELS.get(menu.get("screen_id"), "")
        if self.waiting and panel and panel not in ("alert", self.waiting):
            if self.waiting not in self.record["exited"]:
                self.record["exited"].append(self.waiting)
            self.waiting = ""
            self.checkpoint()
        if panel in ("attributes", "skills") and menu.get("rows"):
            self.record["observed"][panel] = _values(menu) + f" reste={menu.get('points', '?')}"
            if menu.get("points", 0) > 0:
                for key in ("submitted", "exited"):
                    if panel in self.record[key]:
                        self.record[key].remove(panel)
                if self.waiting == panel:
                    self.waiting = ""
                if self.record.get("last_enter") == panel:
                    self.record.pop("last_enter")

    def decide(self, gs: dict, decision: dict, *, still=False) -> str:
        """Compter les essais sans nouvel état. Revoir A/B/A ne réarme pas le garde."""
        menu = gs.get("menu") or {}
        native = PANELS.get(menu.get("screen_id"), "")
        label = _text(decision.get("step")).lower()
        step = "confirm" if native == "overview" and label == "confirm" else native or label
        choice = _text(decision.get("choice"))
        if step in self.order and label == step and choice and not menu.get("rows"):
            self.record["observed"][step] = choice

        # Ne compter ni les ticks, ni un changement de formulation, ni une alerte
        # comme progression. Une transition visuelle nouvelle peut suppléer le moteur.
        key = None
        if native and native != "alert":
            key = ("menu", native, menu.get("points"), _values(menu), menu.get("focus"))
        elif not native and not still and step in self.order + ("overview",):
            points = decision.get("remaining")
            if step not in LEVEL or type(points) is not int or not 0 <= points <= 100:
                points = None
            key = ("vision", step, points)
        if key and key not in self.seen:
            self.seen.add(key)
            self.count = 0
            self.probed = False
        self.count += 1
        self.last = step
        self.checkpoint()
        return step

    def sent(self, gs: dict, decision: dict, action: str, args: dict):
        """Appelé uniquement après succès de l'entrée. L'acceptation reste à observer."""
        step = self.last
        if action != "wait":
            self.confirm_sent = False
        if step not in self.order:
            return
        menu = gs.get("menu") or {}
        if menu.get("points", 0) != 0:
            return
        enter = action == "press" and str(args.get("key", "")).lower() in ("enter", "return")
        if not (enter or (action == "click" and decision.get("complete") is True)):
            return
        if enter:
            self.record["last_enter"] = step
            self.checkpoint()
        # Un simple Enter peut ouvrir le panneau ou fermer une fenêtre d'aide.
        if (step in ("attributes", "skills", "feats", "powers") and menu.get("points") != 0
                and decision.get("complete") is not True):
            return
        self.confirm_sent = step == "confirm"
        if step not in self.record["submitted"]:
            self.record["submitted"].append(step)
        self.waiting = step
        self.checkpoint()
