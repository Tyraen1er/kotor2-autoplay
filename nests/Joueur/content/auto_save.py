"""Gestionnaire de sauvegardes nommees automatiques fiabilisees (sans ecrasement) pour nests/Joueur.

Regles metier (P0 #1) :
- Avant F4, releve l'empreinte initiale (`size`, `mtime_ns`) de `000000 - QUICKSAVE`.
- Apres `quicksave`, exige `ok == True`, une nouvelle ecriture confirmee par rapport
  a l'empreinte pre-F4 (`mtime_updated` vrai ou nouveau `(mtime_ns, size)` sur `SAVEGAME.sav`
  avec `size > 0`), suivie de deux lectures stables consecutives des fichiers requis
  (`SAVEGAME.sav` et `savenfo.res`, sans fichier `.sav`/`.res` vide en cours d'ecriture).
- Verifie `LASTMODULE` dans `savenfo.res` via `read_savenfo_fields` (insensible a la casse)
  et refuse toute promotion en cas de desaccord ou d'illisibilite (ne reecrit JAMAIS `LASTMODULE`).
- Prepare la copie dans un sous-dossier de staging hors des dossiers selectionnables
  (`.autosave_staging/stage_...`), met a jour `SAVEGAMENAME`, `SAVENUMBER` et `TIMESTAMP`,
  relit `savenfo.res` pour confirmer le patch et l'integrite de `LASTMODULE`, puis publie
  par renommage atomique sans ecrasement vers un slot libre `>= 000100`.
- Sur tout echec de confirmation : nettoie le staging, journalise le motif, conserve la
  demande en attente avec limite de reessais consecutifs (`max_retries`) avant cooldown borne,
  sans jamais incrementer `save_count` ni purger/tourner les anciennes sauvegardes.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.paths import CLOUDSAVES_DIR, SESSIONS_DIR, ensure_pykotor_path  # noqa: E402

MIN_NAMED_SAVE_SLOT = 100
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_COOLDOWN_S = 30.0
DEFAULT_CONFIRM_TIMEOUT_S = 0.6
DEFAULT_STABILITY_POLL_S = 0.04
STAGING_CONTAINER_NAME = ".autosave_staging"
_SLOT_PREFIX_RE = re.compile(r"^(\d{6})\s*-")
_REQUIRED_SAVE_FILES = ("SAVEGAME.sav", "savenfo.res")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _sanitize_label(text: str, max_len: int = 36) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(text))
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned[:max_len] or "save"


def _snapshot_quicksave_dir(qs_dir: Path) -> dict[str, Any]:
    """Releve l'existence et les couples (size, mtime_ns) de tous les fichiers de 000000 - QUICKSAVE."""
    if not qs_dir.is_dir():
        return {"exists": False, "files": {}}
    files: dict[str, tuple[int, int]] = {}
    try:
        for child in qs_dir.iterdir():
            if child.is_file():
                st = child.stat()
                name = {"savegame.sav": "SAVEGAME.sav", "savenfo.res": "savenfo.res"}.get(child.name.lower(), child.name)
                files[name] = (int(st.st_size), int(st.st_mtime_ns))
    except OSError as exc:
        return {"exists": True, "files": {}, "error": str(exc)}
    return {"exists": True, "files": files}


def read_savenfo_fields(save_dir: Path) -> dict[str, Any]:
    """Lit en lecture seule les champs de savenfo.res (LASTMODULE, SAVEGAMENAME, SAVENUMBER, TIMESTAMP)."""
    nfo_path = Path(save_dir) / "savenfo.res"
    if not nfo_path.is_file():
        return {"ok": False, "error": f"savenfo.res introuvable : {nfo_path}"}
    try:
        if nfo_path.stat().st_size <= 0:
            return {"ok": False, "error": f"savenfo.res vide : {nfo_path}"}
    except OSError as exc:
        return {"ok": False, "error": f"savenfo.res inaccessible : {exc}"}

    ensure_pykotor_path()
    try:
        from pykotor.resource.formats.gff import read_gff

        root = read_gff(nfo_path).root
        last_mod = str(root.get_string("LASTMODULE") if root.exists("LASTMODULE") else "").strip()
        save_name = str(root.get_string("SAVEGAMENAME") if root.exists("SAVEGAMENAME") else "")
        save_num = int(root.acquire("SAVENUMBER", 0)) if root.exists("SAVENUMBER") else None
        ts_val = int(root.acquire("TIMESTAMP", 0)) if root.exists("TIMESTAMP") else None
        area_name = str(root.get_string("AREANAME") if root.exists("AREANAME") else "")
        return {
            "ok": True,
            "LASTMODULE": last_mod,
            "last_module": last_mod.lower(),
            "SAVEGAMENAME": save_name,
            "SAVENUMBER": save_num,
            "TIMESTAMP": ts_val,
            "AREANAME": area_name,
        }
    except Exception as exc:
        return {"ok": False, "error": f"savenfo.res GFF illisible : {exc}"}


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
    """Met a jour UNIQUEMENT SAVEGAMENAME, SAVENUMBER et TIMESTAMP dans savenfo.res (ne touche JAMAIS LASTMODULE)."""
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


def _cleanup_staging_dir(stage_dir: Path | None, staging_root: Path | None) -> None:
    if stage_dir is not None and stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    if staging_root is not None and staging_root.is_dir():
        try:
            staging_root.rmdir()
        except OSError:
            pass


def _is_expected_module_enforced(expected_module: str) -> bool:
    norm = (expected_module or "").strip().lower()
    return bool(norm) and norm not in ("zone", "unknown", "dry_run")


def verify_quicksave_after_f4(
    qs_dir: Path,
    *,
    pre_snap: dict[str, Any],
    callback_result: dict[str, Any],
    expected_module: str = "",
    timeout_s: float = DEFAULT_CONFIRM_TIMEOUT_S,
    poll_interval_s: float = DEFAULT_STABILITY_POLL_S,
) -> dict[str, Any]:
    """Confirme une nouvelle ecriture de SAVEGAME.sav, 2 lectures stables et LASTMODULE coherent."""
    if not qs_dir.is_dir():
        return {
            "ok": False,
            "error_code": "QUICKSAVE_DIR_MISSING",
            "error": f"Dossier quicksave introuvable : {qs_dir}",
        }

    pre_files: dict[str, tuple[int, int]] = dict(pre_snap.get("files") or {})
    pre_sav = pre_files.get("SAVEGAME.sav")
    if pre_snap.get("error"):
        return {"ok": False, "error_code": "SNAPSHOT_FAILED", "error": pre_snap["error"]}
    if (callback_result.get("ok") is not True
            or callback_result.get("mtime_updated") is False
            or callback_result.get("savegame_updated") is False):
        return {"ok": False, "error_code": "STALE_QUICKSAVE", "error": "Ecriture F4 non confirmee."}

    poll_s = max(0.01, float(poll_interval_s))
    deadline = time.monotonic() + max(poll_s * 2.5, float(timeout_s))
    prev_files: dict[str, tuple[int, int]] | None = None
    stable_reads = 0
    last_files: dict[str, tuple[int, int]] = {}
    saw_sav = False
    saw_nfo = False
    saw_new_write = False

    while True:
        cur_snap = _snapshot_quicksave_dir(qs_dir)
        cur_files: dict[str, tuple[int, int]] = dict(cur_snap.get("files") or {})
        last_files = cur_files

        sav_stat = cur_files.get("SAVEGAME.sav")
        nfo_stat = cur_files.get("savenfo.res")
        sav_ok = sav_stat is not None and sav_stat[0] > 0
        nfo_ok = nfo_stat is not None and nfo_stat[0] > 0
        saw_sav = saw_sav or sav_ok
        saw_nfo = saw_nfo or nfo_ok

        no_empty_res = all(
            sz > 0
            for fname, (sz, _mt) in cur_files.items()
            if fname.lower().endswith((".sav", ".res"))
        )

        sav_changed = False
        if sav_ok and sav_stat is not None:
            if pre_sav is None:
                sav_changed = True
            elif sav_stat[1] > pre_sav[1]:
                sav_changed = True

        new_write_ok = sav_changed
        saw_new_write = saw_new_write or (sav_ok and new_write_ok)

        if sav_ok and nfo_ok and no_empty_res and new_write_ok:
            if prev_files is not None and cur_files == prev_files:
                stable_reads += 1
            else:
                stable_reads = 1
                prev_files = dict(cur_files)
            if stable_reads >= 2:
                break
        else:
            stable_reads = 0
            prev_files = None

        if time.monotonic() >= deadline:
            break
        time.sleep(poll_s)

    if not saw_sav or "SAVEGAME.sav" not in last_files or last_files["SAVEGAME.sav"][0] <= 0:
        return {
            "ok": False,
            "error_code": "MISSING_SAVEGAME_SAV",
            "error": "Copie/quicksave incomplet : SAVEGAME.sav absent ou vide dans 000000 - QUICKSAVE.",
            "stable_reads": stable_reads,
        }
    if not saw_nfo or "savenfo.res" not in last_files or last_files["savenfo.res"][0] <= 0:
        return {
            "ok": False,
            "error_code": "MISSING_SAVENFO",
            "error": "Copie/quicksave incomplet : savenfo.res absent ou vide dans 000000 - QUICKSAVE.",
            "stable_reads": stable_reads,
        }
    if not saw_new_write:
        return {
            "ok": False,
            "error_code": "STALE_QUICKSAVE",
            "error": "F4 sans effet : aucune nouvelle ecriture confirmee sur SAVEGAME.sav.",
            "stable_reads": stable_reads,
        }
    if stable_reads < 2:
        return {
            "ok": False,
            "error_code": "UNSTABLE_QUICKSAVE",
            "error": f"Fichiers de sauvegarde instables apres attente bornee (stable_reads={stable_reads} < 2).",
            "stable_reads": stable_reads,
        }

    meta = read_savenfo_fields(qs_dir)
    if not meta.get("ok"):
        return {
            "ok": False,
            "error_code": "SAVENFO_UNREADABLE",
            "error": str(meta.get("error") or "savenfo.res illisible."),
            "stable_reads": stable_reads,
        }
    actual_mod = str(meta.get("LASTMODULE") or "").strip()
    if not actual_mod:
        return {
            "ok": False,
            "error_code": "LASTMODULE_MISSING",
            "error": "Champ LASTMODULE absent ou vide dans savenfo.res.",
            "stable_reads": stable_reads,
        }
    if _is_expected_module_enforced(expected_module) and actual_mod.lower() != expected_module.strip().lower():
        return {
            "ok": False,
            "error_code": "LASTMODULE_MISMATCH",
            "last_module": actual_mod,
            "expected_module": expected_module.strip(),
            "error": f"Desaccord LASTMODULE : savenfo.res={actual_mod!r} != attendu={expected_module.strip()!r}.",
            "stable_reads": stable_reads,
        }

    return {
        "ok": True,
        "stable_reads": stable_reads,
        "last_module": actual_mod,
        "files": last_files,
        "savenfo": meta,
    }


def promote_quicksave_to_named_save(
    cloudsaves_dir: Path,
    *,
    module: str,
    reason: str,
    min_slot: int = MIN_NAMED_SAVE_SLOT,
    verified_files: dict[str, tuple[int, int]] | None = None,
) -> dict[str, Any]:
    """Prepare 000000 - QUICKSAVE en staging cache, verifie savenfo.res et publie atomiquement sans ecrasement."""
    cloudsaves_dir = Path(cloudsaves_dir)
    qs_dir = cloudsaves_dir / "000000 - QUICKSAVE"
    if not qs_dir.is_dir():
        return {
            "ok": False,
            "error_code": "QUICKSAVE_DIR_MISSING",
            "error": f"Dossier quicksave introuvable : {qs_dir}",
            "savenfo_patched": False,
        }

    # 1. Verifier la presence des fichiers requis et la coherence de LASTMODULE avant toute copie
    for req_name in _REQUIRED_SAVE_FILES:
        req_path = qs_dir / req_name
        try:
            if not req_path.is_file() or req_path.stat().st_size <= 0:
                return {
                    "ok": False,
                    "error_code": "INCOMPLETE_QUICKSAVE",
                    "error": f"Fichier requis absent ou vide dans QUICKSAVE : {req_name}",
                    "savenfo_patched": False,
                }
        except OSError as exc:
            return {
                "ok": False,
                "error_code": "INCOMPLETE_QUICKSAVE",
                "error": f"Impossible de lire {req_name} : {exc}",
                "savenfo_patched": False,
            }

    src_meta = read_savenfo_fields(qs_dir)
    if not src_meta.get("ok"):
        return {
            "ok": False,
            "error_code": "SAVENFO_UNREADABLE",
            "error": str(src_meta.get("error") or "savenfo.res illisible"),
            "savenfo_patched": False,
        }
    actual_mod = str(src_meta.get("LASTMODULE") or "").strip()
    if not actual_mod:
        return {
            "ok": False,
            "error_code": "LASTMODULE_MISSING",
            "error": "LASTMODULE absent ou vide dans savenfo.res",
            "savenfo_patched": False,
        }
    if _is_expected_module_enforced(module) and actual_mod.lower() != module.strip().lower():
        return {
            "ok": False,
            "error_code": "LASTMODULE_MISMATCH",
            "last_module": actual_mod,
            "expected_module": module.strip(),
            "error": f"Desaccord LASTMODULE : savenfo.res={actual_mod!r} != attendu={module.strip()!r}",
            "savenfo_patched": False,
        }

    source = _snapshot_quicksave_dir(qs_dir)
    if source.get("error") or (verified_files is not None and source["files"] != verified_files):
        return {"ok": False, "error_code": "UNSTABLE_QUICKSAVE", "error": "Source modifiee avant copie."}
    src_files = {name: stat[0] for name, stat in source["files"].items()}

    slot = next_free_named_slot(cloudsaves_dir, min_slot=min_slot)
    if slot < min_slot:
        raise RuntimeError(f"Refus d'ecrire dans un slot protege (< {min_slot}): {slot}")

    mod_clean = _sanitize_label(module or actual_mod or "zone", max_len=16)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = "lieu" if reason.startswith("area_transition") else "auto"

    # Choisir un nom de dossier libre sans jamais ecraser un slot existant
    while True:
        folder_name = f"{slot:06d} - AUTO_{mod_clean}_{stamp}"
        dest_dir = cloudsaves_dir / folder_name
        if not dest_dir.exists():
            break
        slot += 1

    staging_root = cloudsaves_dir / STAGING_CONTAINER_NAME
    stage_dir = staging_root / f"stage_{slot:06d}_{os.getpid()}_{time.monotonic_ns()}"
    published = False

    try:
        staging_root.mkdir(parents=True, exist_ok=True)
        shutil.copytree(qs_dir, stage_dir)
        if _snapshot_quicksave_dir(qs_dir) != source:
            return {"ok": False, "error_code": "UNSTABLE_QUICKSAVE", "error": "Source modifiee pendant la copie."}

        # 2. Verifier que la copie en staging est complete (tous les fichiers presents et tailles identiques)
        for fname, expected_sz in src_files.items():
            copied_f = stage_dir / fname
            if not copied_f.is_file() or int(copied_f.stat().st_size) != expected_sz:
                return {
                    "ok": False,
                    "error_code": "INCOMPLETE_COPY",
                    "error": f"Copie en staging incomplete pour {fname}",
                    "savenfo_patched": False,
                }
        for req_name in _REQUIRED_SAVE_FILES:
            if not (stage_dir / req_name).is_file() or (stage_dir / req_name).stat().st_size <= 0:
                return {
                    "ok": False,
                    "error_code": "INCOMPLETE_COPY",
                    "error": f"Fichier requis manquant en staging : {req_name}",
                    "savenfo_patched": False,
                }

        # 3. Patcher SAVEGAMENAME / SAVENUMBER / TIMESTAMP dans le staging (sans toucher LASTMODULE)
        display_name = f"AUTO #{slot} - {mod_clean} ({tag})"
        nfo_patched = _patch_named_savenfo(stage_dir, display_name, slot)
        if not nfo_patched:
            return {
                "ok": False,
                "error_code": "SAVENFO_PATCH_FAILED",
                "error": "Echec de mise a jour des metadonnees savenfo.res en staging.",
                "savenfo_patched": False,
            }

        # 4. Relire savenfo.res en staging pour confirmer le patch et l'integrite de LASTMODULE
        verify_meta = read_savenfo_fields(stage_dir)
        if (
            not verify_meta.get("ok")
            or str(verify_meta.get("SAVEGAMENAME") or "") != display_name
            or int(verify_meta.get("SAVENUMBER") or -1) != slot
            or str(verify_meta.get("LASTMODULE") or "").strip().lower() != actual_mod.lower()
        ):
            return {
                "ok": False,
                "error_code": "SAVENFO_VERIFY_FAILED",
                "error": "La relecture de savenfo.res apres patch n'a pas confirme SAVEGAMENAME/SAVENUMBER/LASTMODULE.",
                "savenfo_patched": False,
            }

        # 5. Publication par renommage atomique sans ecrasement
        if dest_dir.exists():
            return {
                "ok": False,
                "error_code": "DEST_ALREADY_EXISTS",
                "error": f"Refus d'ecraser une sauvegarde existante : {dest_dir}",
                "savenfo_patched": False,
            }
        os.rename(stage_dir, dest_dir)
        published = True
        return {
            "ok": True,
            "slot": slot,
            "folder_name": folder_name,
            "save_dir": str(dest_dir),
            "display_name": display_name,
            "savenfo_patched": True,
            "last_module": actual_mod,
        }
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "PROMOTE_EXCEPTION",
            "error": str(exc),
            "savenfo_patched": False,
        }
    finally:
        if not published:
            _cleanup_staging_dir(stage_dir, staging_root)
        else:
            _cleanup_staging_dir(None, staging_root)


class AutoSaveManager:
    """Suit les transitions de lieux et cree des sauvegardes nommees confirmees et non ecrasees."""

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
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_cooldown_s: float = DEFAULT_RETRY_COOLDOWN_S,
        confirm_timeout_s: float = DEFAULT_CONFIRM_TIMEOUT_S,
        stability_poll_s: float = DEFAULT_STABILITY_POLL_S,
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
        self.max_retries = max(1, int(max_retries))
        self.retry_cooldown_s = max(0.0, float(retry_cooldown_s))
        self.confirm_timeout_s = max(0.05, float(confirm_timeout_s))
        self.stability_poll_s = max(0.01, float(stability_poll_s))

        self.session_dir = self.sessions_dir / self.session_id
        self.state_path = self.session_dir / "autosave_state.json"
        self.state: dict[str, Any] = self._load_state()

    def _default_state(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "last_module": None,
            "last_saved_module": None,
            "suppress_next_module_change": False,
            "pending_reason": "",
            "pending_module": "",
            "retry_count": 0,
            "retry_cooldown_until": 0.0,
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
                    if merged.get("last_saved_module") is None and merged.get("last_module") is not None:
                        if not merged.get("pending_reason"):
                            merged["last_saved_module"] = merged["last_module"]
                    return merged
            except Exception:
                pass
        return self._default_state()

    def _save_state(self) -> None:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(f"{self.state_path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def mark_save_loaded(self, reason: str = "load_save") -> None:
        """Signale qu'une sauvegarde vient d'etre chargee : ne pas sauvegarder au module observe."""
        self.state["suppress_next_module_change"] = True
        self.state["pending_reason"] = ""
        self.state["pending_module"] = ""
        self.state["retry_count"] = 0
        self.state["retry_cooldown_until"] = 0.0
        self.state["last_load_reason"] = reason
        self.state["last_load_at"] = _now_iso()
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
        if gs.get("ingame") is False or gs.get("in_game") is False:
            return False
        if gs.get("leader_valid") is False:
            return False
        if gs.get("hud_visible") is False:
            return False
        if gs.get("combat") is True:
            return False
        if gs.get("dlg_active") is True:
            return False
        pause_mask = int(gs.get("pause_mask") or 0)
        if pause_mask & ~2:
            return False
        return True

    def _record_failed_attempt(
        self,
        *,
        now: float,
        cur_mod: str,
        reason: str,
        error_code: str,
        error_msg: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Journalise un echec sans incrementer save_count ni consommer pending_reason ni purger."""
        retries = int(self.state.get("retry_count") or 0) + 1
        self.state["retry_count"] = retries
        cooldown_until = float(self.state.get("retry_cooldown_until") or 0.0)
        if retries >= self.max_retries and self.retry_cooldown_s > 0.0:
            cooldown_until = now + self.retry_cooldown_s
            self.state["retry_cooldown_until"] = cooldown_until

        fail_entry: dict[str, Any] = {
            "ok": False,
            "timestamp": _now_iso(),
            "module": cur_mod,
            "reason": reason,
            "error_code": error_code,
            "error": error_msg,
            "retry_count": retries,
            "pending": True,
        }
        if cooldown_until > now:
            fail_entry["cooldown_until"] = cooldown_until
        if extra:
            fail_entry.update(extra)

        history = list(self.state.get("history") or [])
        history.append(fail_entry)
        self.state["history"] = history[-100:]
        self._save_state()
        return dict(fail_entry)

    def observe_and_maybe_save(
        self,
        gs: dict[str, Any] | None,
        ui_mode: str,
        *,
        save_callback: Callable[[], dict[str, Any]] | None = None,
        now_s: float | None = None,
    ) -> dict[str, Any] | None:
        """Observe l'etat courant et cree une sauvegarde nommee confirmee et non ecrasee si requis."""
        state = gs or {}
        cur_mod = str(state.get("module") or "").strip().lower()
        now = float(time.time() if now_s is None else now_s)

        if cur_mod and cur_mod != "dry_run":
            last_saved = self.state.get("last_saved_module")
            if self.state.get("suppress_next_module_change"):
                self.state["last_module"] = cur_mod
                self.state["last_saved_module"] = cur_mod
                self.state["suppress_next_module_change"] = False
                self.state["pending_reason"] = ""
                self.state["pending_module"] = ""
                self.state["retry_count"] = 0
                self.state["retry_cooldown_until"] = 0.0
                self._save_state()
                return None
            if last_saved is None and self.state.get("last_module") is None:
                # Premier module observe au lancement : point de reference initial, pas de transition
                self.state["last_module"] = cur_mod
                self.state["last_saved_module"] = cur_mod
                self._save_state()
            else:
                anchor_mod = str(last_saved or self.state.get("last_module") or "")
                if anchor_mod and cur_mod != anchor_mod:
                    new_reason = f"area_transition:{anchor_mod}_to_{cur_mod}"
                    if self.state.get("pending_reason") != new_reason:
                        self.state["pending_reason"] = new_reason
                        self.state["pending_module"] = cur_mod
                        self.state["retry_count"] = 0
                        self.state["retry_cooldown_until"] = 0.0
                    self.state["last_module"] = cur_mod
                    self._save_state()
                elif anchor_mod and cur_mod == anchor_mod and str(self.state.get("pending_reason") or "").startswith("area_transition:"):
                    # Retour dans le module deja sauvegarde avant que la transition n'ait abouti
                    self.state["pending_reason"] = ""
                    self.state["pending_module"] = ""
                    self.state["retry_count"] = 0
                    self.state["retry_cooldown_until"] = 0.0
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
            if reason:
                self.state["pending_reason"] = reason
                self.state["pending_module"] = cur_mod
                self.state["retry_count"] = 0
                self.state["retry_cooldown_until"] = 0.0

        if not reason:
            self._save_state()
            return None

        if not self.is_safe_to_save(state, ui_mode):
            self._save_state()
            return None

        if last_save_ts > 0 and elapsed_since_save < self.min_cooldown_s:
            self._save_state()
            return None

        # Limite de reessais consecutifs : attendre la fin du cooldown borne avant de retenter F4
        cooldown_until = float(self.state.get("retry_cooldown_until") or 0.0)
        if cooldown_until > 0.0:
            if now < cooldown_until:
                self._save_state()
                return None
            # Cooldown ecoule : autoriser une nouvelle serie bornee d'essais
            self.state["retry_count"] = 0
            self.state["retry_cooldown_until"] = 0.0

        # 0. Relever l'empreinte initiale de 000000 - QUICKSAVE avant d'appuyer sur F4
        qs_dir = self.cloudsaves_dir / "000000 - QUICKSAVE"
        pre_snap = _snapshot_quicksave_dir(qs_dir) if self.create_named_save else {}

        # 1. Declencher la capture moteur via F4 (000000 - QUICKSAVE)
        cb_result: dict[str, Any] = {"ok": not self.create_named_save, "dry_run": True}
        if save_callback is not None:
            try:
                cb_result = dict(save_callback() or {})
                if cb_result.get("stopped") or cb_result.get("status_code") == 423:
                    cb_result["ok"] = False
            except Exception as exc:
                return self._record_failed_attempt(
                    now=now,
                    cur_mod=cur_mod,
                    reason=reason,
                    error_code="CALLBACK_EXCEPTION",
                    error_msg=f"Exception durant save_callback : {exc}",
                    extra={"callback_result": {"stopped": (
                        type(exc).__name__ == "StoppedByUser"
                        or getattr(getattr(exc, "response", None), "status_code", None) == 423
                    )}},
                )

        if not cb_result.get("ok", False):
            return self._record_failed_attempt(
                now=now,
                cur_mod=cur_mod,
                reason=reason,
                error_code="CALLBACK_FAILED",
                error_msg=str(cb_result.get("error") or "quicksave a retourne ok=False"),
                extra={"callback_result": cb_result},
            )

        # Une simulation ne lit ni ne publie la sauvegarde active du joueur.
        is_pure_dry_run = not self.create_named_save

        verified_info: dict[str, Any] = {}
        named_info: dict[str, Any] = {}
        if not is_pure_dry_run:
            verified_info = verify_quicksave_after_f4(
                qs_dir,
                pre_snap=pre_snap,
                callback_result=cb_result,
                expected_module=cur_mod,
                timeout_s=self.confirm_timeout_s,
                poll_interval_s=self.stability_poll_s,
            )
            if not verified_info.get("ok"):
                return self._record_failed_attempt(
                    now=now,
                    cur_mod=cur_mod,
                    reason=reason,
                    error_code=str(verified_info.get("error_code") or "QUICKSAVE_UNVERIFIED"),
                    error_msg=str(verified_info.get("error") or "Quicksave non confirme sur disque"),
                    extra={
                        "callback_result": cb_result,
                        **(
                            {"last_module": verified_info["last_module"]}
                            if "last_module" in verified_info
                            else {}
                        ),
                    },
                )

            if self.create_named_save:
                named_info = promote_quicksave_to_named_save(
                    self.cloudsaves_dir,
                    module=cur_mod or verified_info.get("last_module") or "zone",
                    reason=reason,
                    min_slot=self.min_named_slot,
                    verified_files=verified_info["files"],
                )
                if not named_info.get("ok") or named_info.get("savenfo_patched") is not True:
                    # Si un mock externe a cree un dossier non valide sans staging, ne pas le promouvoir
                    return self._record_failed_attempt(
                        now=now,
                        cur_mod=cur_mod,
                        reason=reason,
                        error_code=str(named_info.get("error_code") or "SAVENFO_PATCH_FAILED"),
                        error_msg=str(
                            named_info.get("error")
                            or "Echec promotion sauvegarde nommee ou savenfo_patched=False"
                        ),
                        extra={"savenfo_patched": bool(named_info.get("savenfo_patched"))},
                    )

        # 3. Succes confirme : incrementer save_count une seule fois, consommer pending_reason, puis rotation eventuelle
        save_idx = int(self.state.get("save_count", 0)) + 1
        entry = {
            "ok": True,
            "index": save_idx,
            "timestamp": _now_iso(),
            "module": cur_mod,
            "last_module": named_info.get("last_module") or verified_info.get("last_module") or cur_mod,
            "reason": reason,
            "slot": named_info.get("slot"),
            "display_name": named_info.get("display_name", ""),
            "save_dir": named_info.get("save_dir", ""),
            "savenfo_patched": named_info.get("savenfo_patched", False),
            "callback_ok": True,
            "mtime_updated": True if not is_pure_dry_run else cb_result.get("mtime_updated"),
            "stable_reads": verified_info.get("stable_reads", 0),
            "dry_run": is_pure_dry_run,
        }
        self.state["save_count"] = save_idx
        self.state["last_save_wall_time"] = now
        self.state["steps_since_last_save"] = 0
        self.state["pending_reason"] = ""
        self.state["pending_module"] = ""
        self.state["retry_count"] = 0
        self.state["retry_cooldown_until"] = 0.0
        if cur_mod and cur_mod != "dry_run":
            self.state["last_module"] = cur_mod
            self.state["last_saved_module"] = cur_mod

        history = list(self.state.get("history") or [])
        history.append(entry)
        if (
            not is_pure_dry_run
            and self.create_named_save
            and self.max_periodic_saves is not None
            and self.max_periodic_saves > 0
        ):
            self._prune_excess_periodic_saves(history)
        self.state["history"] = history[-100:]
        self._save_state()
        return dict(entry)

    def _prune_excess_periodic_saves(self, history: list[dict[str, Any]]) -> None:
        """Purge optionnelle des plus vieilles sauvegardes periodiques confirmees >= min_named_slot."""
        if self.max_periodic_saves is None or self.max_periodic_saves <= 0:
            return
        periodic_entries = [
            e
            for e in history
            if e.get("ok", True) is True
            and not e.get("pruned")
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
