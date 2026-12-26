"""Gestionnaire de sauvegardes nommees automatiques (sans ecrasement) pour nests/Joueur.

Regles metier :
- A chaque chargement de lieu (transition de module reelle) et par intervalle sur,
  declenche un Quicksave moteur (F4 -> 000000 - QUICKSAVE) puis le promeut immediatement
  en une NOUVELLE sauvegarde nommee dediee dans cloudsaves\\50430446\\ (slots >= 000100,
  ex: `000100 - AUTO_104per_20261226_1750`) avec `SAVEGAMENAME`, `SAVENUMBER` et
  `TIMESTAMP` mis a jour dans `savenfo.res` via `pykotor`.
- Aucune sauvegarde existante n'est jamais ecrasee (ni les sauvegardes utilisateur
  000002..000008, ni le slot jetable 000099 - TEST_AUTO, ni les sauvegardes nommees
  precedentes 000100+).
- Les chargements de sauvegardes (demarrage initial ou macro load_first_save) ne
  declenchent PAS de sauvegarde.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.paths import CLOUDSAVES_DIR, SESSIONS_DIR, ensure_pykotor_path  # noqa: E402

MIN_NAMED_SAVE_SLOT = 100
_SLOT_PREFIX_RE = re.compile(r"^(\d{6})\s*-")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_label(text: str, max_len: int = 36) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(text))
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned[:max_len] or "save"


def next_free_named_slot(cloudsaves_dir: Path, min_slot: int = MIN_NAMED_SAVE_SLOT) -> int:
    """Retourne un numero de slot strictement superieur a tous les slots >= min_slot existants."""
    highest = int(min_slot) - 1
    used: set[int] = set()
    if cloudsaves_dir.is_dir():
        for child in cloudsaves_dir.iterdir():
            if not child.is_dir():
                continue
            m = _SLOT_PREFIX_RE.match(child.name)
            if not m:
                continue
            num = int(m.group(1))
            used.add(num)
            if num >= min_slot and num > highest:
                highest = num
    candidate = max(int(min_slot), highest + 1)
    while candidate in used:
        candidate += 1
    return candidate


def _patch_named_savenfo(save_dir: Path, display_name: str, save_number: int) -> bool:
    """Met a jour SAVEGAMENAME, SAVENUMBER et TIMESTAMP dans savenfo.res via pykotor."""
    nfo_path = save_dir / "savenfo.res"
    if not nfo_path.is_file():
        return False
    ensure_pykotor_path()
    try:
        from pykotor.resource.formats.gff import read_gff, write_gff

        gff = read_gff(nfo_path)
        gff.root.set_string("SAVEGAMENAME", str(display_name))
        filetime_now = int((time.time() + 11644473600) * 10_000_000)
        gff.root.set_uint64("TIMESTAMP", filetime_now)
        gff.root.set_uint32("SAVENUMBER", int(save_number))
        write_gff(gff, nfo_path)
        return True
    except Exception:
        return False


def promote_quicksave_to_named_save(
    cloudsaves_dir: Path,
    *,
    module: str,
    reason: str,
    min_slot: int = MIN_NAMED_SAVE_SLOT,
) -> dict[str, Any]:
    """Copie 000000 - QUICKSAVE vers un nouveau dossier nomme 000100+ sans jamais ecraser."""
    qs_dir = cloudsaves_dir / "000000 - QUICKSAVE"
    if not qs_dir.is_dir():
        return {"ok": False, "error": f"Dossier quicksave introuvable : {qs_dir}"}

    slot = next_free_named_slot(cloudsaves_dir, min_slot=min_slot)
    if slot < min_slot:
        raise RuntimeError(f"Refus d'ecrire dans un slot protege (< {min_slot}): {slot}")

    mod_clean = _sanitize_label(module or "zone", max_len=16)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = "lieu" if reason.startswith("area_transition") else "auto"
    folder_name = f"{slot:06d} - AUTO_{mod_clean}_{stamp}"
    dest_dir = cloudsaves_dir / folder_name
    if dest_dir.exists():
        raise FileExistsError(f"Refus d'ecraser une sauvegarde existante : {dest_dir}")

    shutil.copytree(qs_dir, dest_dir)
    display_name = f"AUTO #{slot} - {mod_clean} ({tag})"
    nfo_patched = _patch_named_savenfo(dest_dir, display_name, slot)

    return {
        "ok": True,
        "slot": slot,
        "folder_name": folder_name,
        "save_dir": str(dest_dir),
        "display_name": display_name,
        "savenfo_patched": nfo_patched,
    }


class AutoSaveManager:
    """Suit les transitions de lieux et cree des sauvegardes nommees non ecrasees."""

    def __init__(
        self,
        session_id: str,
        *,
        sessions_dir: Path | None = None,
        cloudsaves_dir: Path | None = None,
        periodic_interval_s: float = 600.0,
        periodic_steps: int = 25,
        min_cooldown_s: float = 15.0,
        create_named_save: bool = True,
        min_named_slot: int = MIN_NAMED_SAVE_SLOT,
        max_periodic_saves: int | None = None,
    ) -> None:
        self.session_id = str(session_id)
        self.sessions_dir = Path(sessions_dir) if sessions_dir else SESSIONS_DIR
        self.cloudsaves_dir = Path(cloudsaves_dir) if cloudsaves_dir else CLOUDSAVES_DIR
        self.periodic_interval_s = float(periodic_interval_s)
        self.periodic_steps = int(periodic_steps)
        self.min_cooldown_s = float(min_cooldown_s)
        self.create_named_save = bool(create_named_save)
        self.min_named_slot = int(min_named_slot)
        self.max_periodic_saves = int(max_periodic_saves) if max_periodic_saves is not None else None

        self.session_dir = self.sessions_dir / self.session_id
        self.state_path = self.session_dir / "autosave_state.json"
        self.state: dict[str, Any] = self._load_state()

    def _default_state(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "last_module": None,
            "suppress_next_module_change": False,
            "pending_reason": "",
            "last_save_wall_time": 0.0,
            "steps_since_last_save": 0,
            "save_count": 0,
            "history": [],
        }

    def _load_state(self) -> dict[str, Any]:
        if self.state_path.is_file():
            try:
                loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    merged = self._default_state()
                    merged.update(loaded)
                    return merged
            except Exception:
                pass
        return self._default_state()

    def _save_state(self) -> None:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def mark_save_loaded(self, reason: str = "load_save") -> None:
        """Signale qu'une sauvegarde vient d'etre chargee : ne pas sauvegarder au module observe."""
        self.state["suppress_next_module_change"] = True
        self.state["pending_reason"] = ""
        self.state["last_load_reason"] = reason
        self.state["last_load_at"] = _utc_now_iso()
        self._save_state()

    @staticmethod
    def is_safe_to_save(gs: dict[str, Any] | None, ui_mode: str) -> bool:
        if not gs:
            return False
        if gs.get("fresh") is False:
            return False
        mode = (ui_mode or "").strip().upper()
        if mode != "HUD_INGAME":
            return False
        if gs.get("ingame") is False:
            return False
        if gs.get("leader_valid") is False:
            return False
        if gs.get("hud_visible") is False:
            return False
        if gs.get("combat") is True:
            return False
        pause_mask = int(gs.get("pause_mask") or 0)
        if pause_mask & ~2:
            return False
        return True

    def observe_and_maybe_save(
        self,
        gs: dict[str, Any] | None,
        ui_mode: str,
        *,
        save_callback: Callable[[], dict[str, Any]] | None = None,
        now_s: float | None = None,
    ) -> dict[str, Any] | None:
        """Observe l'etat courant et cree une sauvegarde nommee non ecrasee si requis."""
        state = gs or {}
        cur_mod = str(state.get("module") or "").strip().lower()
        now = float(time.time() if now_s is None else now_s)

        if cur_mod and cur_mod != "dry_run":
            last_mod = self.state.get("last_module")
            if self.state.get("suppress_next_module_change"):
                self.state["last_module"] = cur_mod
                self.state["suppress_next_module_change"] = False
                self.state["pending_reason"] = ""
                self._save_state()
                return None
            if last_mod is None:
                self.state["last_module"] = cur_mod
                self._save_state()
            elif cur_mod != last_mod:
                self.state["pending_reason"] = f"area_transition:{last_mod}_to_{cur_mod}"
                self.state["last_module"] = cur_mod
                self._save_state()

        if self.is_safe_to_save(state, ui_mode):
            self.state["steps_since_last_save"] = int(self.state.get("steps_since_last_save", 0)) + 1

        reason = str(self.state.get("pending_reason") or "")
        last_save_ts = float(self.state.get("last_save_wall_time") or 0.0)
        elapsed_since_save = now - last_save_ts if last_save_ts > 0 else float("inf")

        if not reason:
            steps_since = int(self.state.get("steps_since_last_save", 0))
            if last_save_ts > 0 and elapsed_since_save >= self.periodic_interval_s:
                reason = f"periodic_time:{cur_mod or 'unknown'}"
            elif steps_since >= self.periodic_steps:
                reason = f"periodic_steps:{cur_mod or 'unknown'}"

        if not reason:
            self._save_state()
            return None

        if not self.is_safe_to_save(state, ui_mode):
            self._save_state()
            return None

        if last_save_ts > 0 and elapsed_since_save < self.min_cooldown_s:
            self._save_state()
            return None

        # 1. Declencher la capture moteur via F4 (000000 - QUICKSAVE)
        cb_result: dict[str, Any] = {"ok": True, "dry_run": True}
        if save_callback is not None:
            cb_result = dict(save_callback() or {})

        if not cb_result.get("ok", False):
            self._save_state()
            return {
                "ok": False,
                "reason": reason,
                "module": cur_mod,
                "callback_result": cb_result,
            }

        # 2. Promouvoir immediatement en sauvegarde nommee dediee (slots >= 000100, jamais ecrasee)
        named_info: dict[str, Any] = {}
        if self.create_named_save:
            named_info = promote_quicksave_to_named_save(
                self.cloudsaves_dir,
                module=cur_mod or "zone",
                reason=reason,
                min_slot=self.min_named_slot,
            )
            if not named_info.get("ok"):
                self._save_state()
                return {
                    "ok": False,
                    "reason": reason,
                    "module": cur_mod,
                    "error": named_info.get("error", "Echec promotion sauvegarde nommee"),
                }

        save_idx = int(self.state.get("save_count", 0)) + 1
        entry = {
            "index": save_idx,
            "timestamp": _utc_now_iso(),
            "module": cur_mod,
            "reason": reason,
            "slot": named_info.get("slot"),
            "display_name": named_info.get("display_name", ""),
            "save_dir": named_info.get("save_dir", ""),
            "savenfo_patched": named_info.get("savenfo_patched"),
            "callback_ok": bool(cb_result.get("ok", True)),
            "mtime_updated": cb_result.get("mtime_updated"),
        }
        self.state["save_count"] = save_idx
        self.state["last_save_wall_time"] = now
        self.state["steps_since_last_save"] = 0
        self.state["pending_reason"] = ""
        history = list(self.state.get("history") or [])
        history.append(entry)
        if self.create_named_save and self.max_periodic_saves is not None and self.max_periodic_saves > 0:
            self._prune_excess_periodic_saves(history)
        self.state["history"] = history[-100:]
        self._save_state()
        return {"ok": True, **entry}

    def _prune_excess_periodic_saves(self, history: list[dict[str, Any]]) -> None:
        """Purge optionnelle des plus vieilles sauvegardes periodiques >= min_named_slot (conserve tous les changements de lieu)."""
        if self.max_periodic_saves is None or self.max_periodic_saves <= 0:
            return
        periodic_entries = [
            e
            for e in history
            if not e.get("pruned")
            and str(e.get("reason") or "").startswith("periodic_")
            and isinstance(e.get("slot"), int)
            and int(e["slot"]) >= self.min_named_slot
            and e.get("save_dir")
        ]
        excess = len(periodic_entries) - self.max_periodic_saves
        for old_entry in periodic_entries[: max(0, excess)]:
            p = Path(str(old_entry["save_dir"]))
            if p.is_dir() and p.parent == self.cloudsaves_dir and " - AUTO_" in p.name:
                shutil.rmtree(p, ignore_errors=True)
                old_entry["pruned"] = True
