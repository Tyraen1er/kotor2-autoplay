"""Memoire d'interface du nid Sondeur (logs/runtime/ui_knowledge.json).

Chaque entree decrit un etat d'ecran reconnu par la ressemblance de sa capture (signature basse
resolution) et liste ce que Mistral a conclu des touches testees dessus : « sur cet ecran,
Droite augmente la ligne selectionnee ». Le Sondeur y ecrit ; le Joueur et la creation de
personnage y lisent pour ne pas reexplorer un ecran deja compris.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from core.paths import UI_KNOWLEDGE_PATH, ensure_runtime_dirs

SIG_COLS = 32
SIG_ROWS = 24
# Distance moyenne (echelle 0-255) sur la zone centrale utile (sans bordure doree commune).
MATCH_THRESHOLD = 4.5
MAX_ENTRIES = 60
MAX_KEYS_PER_SCREEN = 12


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def screen_signature(img: Any) -> list[int] | None:
    """Signature basse resolution d'une capture : grille grise 32x24 sur la zone centrale utile (hors bordure)."""
    if img is None:
        return None
    try:
        from PIL import Image as PILImage

        gray = img.convert("L")
        w, h = gray.size
        if w >= 64 and h >= 64:
            gray = gray.crop((int(w * 0.10), int(h * 0.08), int(w * 0.90), int(h * 0.92)))
        small = gray.resize((SIG_COLS, SIG_ROWS), PILImage.Resampling.BILINEAR)
        return list(small.getdata())
    except Exception:
        return None


def signature_distance(sig_a: list[int] | None, sig_b: list[int] | None) -> float:
    if not sig_a or not sig_b or len(sig_a) != len(sig_b):
        return 255.0
    return sum(abs(a - b) for a, b in zip(sig_a, sig_b)) / float(len(sig_a))


class UIKnowledge:
    """Memoire persistante des ecrans compris par le Sondeur."""

    def __init__(self, path: Path | str = UI_KNOWLEDGE_PATH, threshold: float = MATCH_THRESHOLD) -> None:
        self.path = Path(path)
        self.threshold = float(threshold)

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        entries = raw.get("entries") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            return []
        return [e for e in entries if isinstance(e, dict) and isinstance(e.get("sig"), list)]

    def _save(self, entries: list[dict[str, Any]]) -> None:
        ensure_runtime_dirs()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "kotor2-ui-knowledge/v1",
            "updated_at": _utc_now_iso(),
            "entries": entries[-MAX_ENTRIES:],
        }
        tmp = self.path.with_name(f"{self.path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def match(self, img_or_sig: Any) -> tuple[dict[str, Any] | None, float]:
        """Renvoie (entree la plus proche, distance) ; l'entree vaut None au-dela du seuil."""
        sig = img_or_sig if isinstance(img_or_sig, list) else screen_signature(img_or_sig)
        if not sig:
            return None, 255.0
        best: dict[str, Any] | None = None
        best_dist = 255.0
        for entry in self._load():
            dist = signature_distance(sig, entry.get("sig"))
            if dist < best_dist:
                best, best_dist = entry, dist
        if best is None or best_dist > self.threshold:
            return None, best_dist
        return best, best_dist

    def ensure_screen(self, img: Any, label: str = "") -> tuple[dict[str, Any], bool]:
        """Renvoie l'entree de cet ecran, en la creant si elle est inconnue (created=True)."""
        sig = screen_signature(img)
        entry, dist = self.match(sig)
        if entry is not None:
            return entry, False
        entries = self._load()
        # L'éviction des plus anciennes entrées ne doit jamais dupliquer les identifiants.
        serial = max((int(e["id"][7:]) for e in entries if str(e.get("id", "")).startswith("screen_")
                      and str(e["id"])[7:].isdigit()), default=0) + 1
        if sig is None:
            new_entry: dict[str, Any] = {"id": f"screen_{serial:03d}", "sig": [], "label": label}
        else:
            new_entry = {
                "id": f"screen_{serial:03d}",
                "sig": sig,
                "label": label,
                "keys": [],
                "notes": [],
                "recipe": "",
                "probes": 0,
                "created_at": _utc_now_iso(),
                "updated_at": _utc_now_iso(),
            }
        entries.append(new_entry)
        self._save(entries)
        return new_entry, True

    def learn(
        self,
        screen_id: str,
        *,
        key: str = "",
        effect: str = "",
        note: str = "",
        recipe: str = "",
        probe_count: int = 0,
    ) -> dict[str, Any] | None:
        """Enregistre une conclusion du Sondeur sur un ecran ; reeffiler le meme couple cle/effet le confirme."""
        entries = self._load()
        for entry in entries:
            if entry.get("id") != screen_id:
                continue
            clean_effect = (effect or "").strip()
            if key and clean_effect:
                keys = [k for k in entry.get("keys", []) if not (k.get("key") == key and not (k.get("effect") or "").strip())]
                known = next((k for k in keys if k.get("key") == key), None)
                if known is not None:
                    if known.get("effect") == clean_effect:
                        known["confirmations"] = int(known.get("confirmations", 1)) + 1
                    else:
                        known["effect"] = clean_effect
                        known["confirmations"] = 1
                else:
                    keys.append({"key": key, "effect": clean_effect, "confirmations": 1})
                entry["keys"] = keys[-MAX_KEYS_PER_SCREEN:]
            if note and note not in entry.setdefault("notes", []):
                entry["notes"] = (entry["notes"] + [note])[-8:]
            if recipe:
                entry["recipe"] = recipe
            # A direct key/effect report is evidence of a first probe. A transition
            # alone only creates an empty screen, never a trusted entry.
            count = int(entry.get("probes", 0)) + max(0, int(probe_count))
            entry["probes"] = max(1, count) if key and clean_effect else count
            if key and clean_effect:
                entry["failures"] = 0
                entry["stale"] = False
            entry["updated_at"] = _utc_now_iso()
            self._save(entries)
            return entry
        return None

    def store_procedure(self, screen_id: str, effect: str, steps: list) -> bool:
        entries = self._load()
        for entry in entries:
            if entry["id"] == screen_id and not entry.get("stale"):
                serial = int(entry.get("procedure_serial", 0)) + 1
                entry["procedure_serial"] = serial
                recipe = {"id": f"{screen_id}-{serial}", "effect": effect, "steps": steps}
                entry["procedures"] = (entry.get("procedures", []) + [recipe])[-3:]
                self._save(entries)
                return True
        return False

    def record_failure(self, screen_id: str, reason: str = "") -> dict[str, Any] | None:
        """Signale une stagnation/echec sur un ecran suppose connu : au bout de 2 echecs, le marque `stale` pour re-sondage."""
        entries = self._load()
        for entry in entries:
            if entry.get("id") != screen_id:
                continue
            fails = int(entry.get("failures", 0)) + 1
            entry["failures"] = fails
            if fails >= 2:
                entry["stale"] = True
                entry.pop("procedures", None)
            if reason:
                entry["last_failure"] = str(reason)[:160]
            entry["updated_at"] = _utc_now_iso()
            self._save(entries)
            return entry
        return None

    @staticmethod
    def is_trusted(entry: dict[str, Any] | None) -> bool:
        """Fiable si non stale et : recipe explicite, ou touches reellement issues de sondes (probes > 0).

        Un ecran cree par une bascule (`screen_changed`) sans aucune sonde faite dessus garde
        `probes == 0` : des `keys` parasites ne doivent pas le faire juger fiable/exploitable.
        """
        if not entry or entry.get("stale"):
            return False
        if str(entry.get("recipe") or "").strip():
            return True
        probes = int(entry.get("probes", 0) or 0)
        return bool(entry.get("keys") or entry.get("procedures")) and probes > 0

    def get(self, screen_id: str) -> dict[str, Any] | None:
        for candidate in self._load():
            if candidate.get("id") == screen_id:
                return candidate
        return None

    @staticmethod
    def format_for_prompt(entry: dict[str, Any] | None) -> str:
        """Synthese de ce qui est connu sur un ecran, en lignes courtes pour un prompt (vide si invalide/stale).

        Sans `recipe` explicite, un ecran jamais sonde (`probes <= 0`) n'est pas exploitable : ses
        `keys` heritees par erreur d'un autre ecran ne sont pas renvoyees au modele.
        """
        if not entry or entry.get("stale"):
            return ""
        has_recipe = bool(str(entry.get("recipe") or "").strip())
        if not has_recipe and int(entry.get("probes", 0) or 0) <= 0:
            return ""
        lines: list[str] = []
        for rec in entry.get("keys", [])[:8]:
            conf = int(rec.get("confirmations", 1))
            suffix = f" (confirme {conf}x)" if conf > 1 else ""
            lines.append(f"touche {rec.get('key')} -> {rec.get('effect')}{suffix}")
        for note in entry.get("notes", [])[:3]:
            lines.append(f"note : {note}")
        for proc in entry.get("procedures", []):
            keys = " ".join(step["key"] for step in proc["steps"])
            lines.append(f"procedure {proc['id']} ({keys}) → {proc['effect']}")
        if entry.get("recipe"):
            lines.append(f"sequence connue : {entry.get('recipe')}")
        return "\n".join(lines)
