"""Shared read-only KotOR 2 helpers, disk caches (TLK/2DA/JRL), save resolution, and UI constants."""

from __future__ import annotations

import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from core.paths import (
    CLOUDSAVES_DIR,
    DRIVER_URL,
    KOTOR2_DIR,
    RUNTIME_DIR,
    SAVE_ALIASES,
    SESSIONS_DIR,
    ensure_pykotor_path,
    ensure_runtime_dirs,
)

CACHE_DIR: Path = RUNTIME_DIR / "cache"

# Canonical KotOR 2 1024x768 equipment screen coordinates (list on left x=280, slots on right x=640..790)
EQUIP_SLOTS_1024: dict[str, tuple[int, int]] = {
    "implant": (640, 210),
    "tete": (715, 210),
    "head": (715, 210),
    "gants": (790, 210),
    "hands": (790, 210),
    "gloves": (790, 210),
    "bras_gauche": (640, 290),
    "left_arm": (640, 290),
    "corps": (715, 290),
    "armor": (715, 290),
    "body": (715, 290),
    "bras_droit": (790, 290),
    "right_arm": (790, 290),
    "ceinture": (715, 365),
    "belt": (715, 365),
    "arme_gauche": (640, 445),
    "left_weapon": (640, 445),
    "offhand": (640, 445),
    "off_hand": (640, 445),
    "arme_droite": (790, 445),
    "right_weapon": (790, 445),
    "mainhand": (790, 445),
    "main_hand": (790, 445),
}

EXTENDED_SAVE_ALIASES: dict[str, str] = {
    **SAVE_ALIASES,
    "game6": "000007 - Game6",
    "game7": "000008 - Game7",
}

_MEM_TLK_STRINGS: dict[str, list[str]] = {}
_MEM_BASEITEMS: dict[str, dict[int, dict[str, Any]]] = {}
_MEM_JRL_INDEX: dict[str, dict[str, dict[str, Any]]] = {}


def decode_cp1252(val: Any) -> str:
    if isinstance(val, bytes):
        return val.decode("cp1252", errors="replace").strip()
    return str(val).strip()


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _is_valid_save_dir(path: Path) -> bool:
    return path.is_dir() and ((path / "SAVEGAME.sav").is_file() or (path / "PARTYTABLE.res").is_file())


def _save_mtime(path: Path) -> float:
    for fname in ("SAVEGAME.sav", "PARTYTABLE.res", "savenfo.res"):
        f = path / fname
        if f.is_file():
            try:
                return f.stat().st_mtime
            except OSError:
                pass
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def read_save_last_module(save_dir: Path) -> str:
    """Lit LASTMODULE dans savenfo.res en lecture seule (minuscules), ou '' si illisible."""
    nfo = Path(save_dir) / "savenfo.res"
    if not nfo.is_file():
        return ""
    ensure_pykotor_path()
    try:
        from pykotor.resource.formats.gff import read_gff

        root = read_gff(nfo).root
        if root.exists("LASTMODULE"):
            return str(root.get_string("LASTMODULE") or "").strip().lower()
    except Exception:
        pass
    return ""


_read_save_last_module = read_save_last_module


def resolve_kotor_save_dir(
    save_name: str = "latest",
    *,
    cloudsaves_dir: Path = CLOUDSAVES_DIR,
    module_hint: str = "",
) -> Path | None:
    """Resolve 'latest', an alias, a folder name, or a path to a valid KotOR 2 save folder."""
    raw = (save_name or "latest").strip()
    key = raw.lower()

    direct_path = Path(raw)
    if direct_path.is_absolute() and _is_valid_save_dir(direct_path):
        return direct_path

    if not cloudsaves_dir.is_dir():
        return direct_path if _is_valid_save_dir(direct_path) else None

    if key in ("", "latest", "auto", "current"):
        candidates = [d for d in cloudsaves_dir.iterdir() if _is_valid_save_dir(d)]
        if not candidates:
            return None
        candidates.sort(key=_save_mtime, reverse=True)
        hint = (module_hint or "").strip().lower()
        if hint and hint != "dry_run":
            # Priorite absolue au LASTMODULE reellement lisible dans savenfo.res :
            # un dossier dont le nom contient hint mais dont LASTMODULE le contredit est ecarte.
            recent = candidates
            unreadable_name_matches: list[Path] = []
            for cand in recent:
                actual_mod = read_save_last_module(cand)
                if actual_mod:
                    if actual_mod == hint:
                        return cand
                    # LASTMODULE lisible et different de hint -> ne pas se fier au nom du dossier
                    continue
                if hint in cand.name.lower():
                    unreadable_name_matches.append(cand)
            if unreadable_name_matches:
                return unreadable_name_matches[0]
            # Aucun LASTMODULE ne correspond. Ne pas selectionner une partie incompatible.
            return None
        return candidates[0]

    alias = EXTENDED_SAVE_ALIASES.get(key)
    if alias:
        cand = cloudsaves_dir / alias
        if _is_valid_save_dir(cand):
            return cand

    in_cloud = cloudsaves_dir / raw
    if _is_valid_save_dir(in_cloud):
        return in_cloud

    if _is_valid_save_dir(direct_path):
        return direct_path.resolve()

    for d in cloudsaves_dir.iterdir():
        if key in d.name.lower() and _is_valid_save_dir(d):
            return d
    return None


def get_tlk_strings(kotor_dir: Path = KOTOR2_DIR) -> list[str] | None:
    """Return dialog.tlk strings list, using an in-memory + disk JSON cache keyed by size & mtime_ns."""
    key = str(kotor_dir)
    if key in _MEM_TLK_STRINGS:
        return _MEM_TLK_STRINGS[key]

    tlk_path = Path(kotor_dir) / "dialog.tlk"
    if not tlk_path.is_file():
        return None

    st = tlk_path.stat()
    ensure_runtime_dirs()
    cache_file = CACHE_DIR / f"tlk_{st.st_size}_{st.st_mtime_ns}.json"
    if cache_file.is_file():
        try:
            loaded = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                _MEM_TLK_STRINGS[key] = loaded
                return loaded
        except Exception:
            pass

    ensure_pykotor_path()
    from pykotor.resource.formats.tlk import read_tlk

    tlk = read_tlk(tlk_path)
    strings: list[str] = []
    for idx in range(len(tlk)):
        entry = tlk.get(idx)
        txt = decode_cp1252(entry.text) if entry is not None and getattr(entry, "text", None) else ""
        strings.append(txt.replace("\r\n", "\n"))

    # Purge older tlk_*.json cache files
    if CACHE_DIR.is_dir():
        for old in CACHE_DIR.glob("tlk_*.json"):
            if old != cache_file:
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass
    _atomic_write_json(cache_file, strings)
    _MEM_TLK_STRINGS[key] = strings
    return strings


def resolve_strref(idx: int | str | None, kotor_dir: Path = KOTOR2_DIR) -> str:
    if idx is None:
        return ""
    if isinstance(idx, str):
        s = idx.strip()
        if not s or s == "****" or not s.lstrip("-").isdigit():
            return ""
        idx = int(s)
    if not isinstance(idx, int) or idx < 0:
        return ""
    strings = get_tlk_strings(kotor_dir)
    if strings is None or idx >= len(strings):
        return ""
    return strings[idx]


def resolve_locstring(loc: Any, kotor_dir: Path = KOTOR2_DIR) -> str:
    if loc is None:
        return ""
    if hasattr(loc, "values"):
        try:
            for val in loc.values():
                if val is not None:
                    s = decode_cp1252(val)
                    if s:
                        return s
        except Exception:
            pass
    sr = getattr(loc, "stringref", -1)
    if isinstance(sr, int) and sr >= 0:
        txt = resolve_strref(sr, kotor_dir)
        if txt:
            return txt
    try:
        for _lang, txt in loc:
            if txt:
                return decode_cp1252(txt)
    except Exception:
        pass
    return ""


def get_cached_baseitems(kotor_dir: Path = KOTOR2_DIR) -> dict[int, dict[str, Any]]:
    """Return parsed baseitems.2da table with French names resolved, cached on disk."""
    key = str(kotor_dir)
    if key in _MEM_BASEITEMS:
        return _MEM_BASEITEMS[key]

    kdir = Path(kotor_dir)
    ov_file: Path | None = None
    override_dir = kdir / "Override"
    if override_dir.is_dir():
        for p in override_dir.iterdir():
            if p.is_file() and p.name.lower() == "baseitems.2da":
                ov_file = p
                break

    tlk_path = kdir / "dialog.tlk"
    tlk_sig = f"{tlk_path.stat().st_mtime_ns}" if tlk_path.is_file() else "notlk"
    ov_sig = f"ov_{ov_file.stat().st_size}_{ov_file.stat().st_mtime_ns}" if ov_file else "bif"
    ensure_runtime_dirs()
    cache_file = CACHE_DIR / f"baseitems_{ov_sig}_{tlk_sig}.json"

    if cache_file.is_file():
        try:
            raw_map = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(raw_map, dict):
                parsed = {int(k): v for k, v in raw_map.items()}
                _MEM_BASEITEMS[key] = parsed
                return parsed
        except Exception:
            pass

    ensure_pykotor_path()
    from pykotor.extract.installation import Installation
    from pykotor.resource.formats.twoda import read_2da
    from pykotor.resource.type import ResourceType

    table = read_2da(ov_file) if ov_file is not None else None
    if table is None:
        inst = Installation(kdir)
        res = inst.resource("baseitems", ResourceType.TWO_DA)
        if res is not None and res.data:
            table = read_2da(res.data)

    mapping: dict[int, dict[str, Any]] = {}
    if table is not None:
        headers = {h.lower(): h for h in table.get_headers()}

        def _get(row: Any, col: str) -> str:
            real = headers.get(col.lower())
            if not real:
                return ""
            try:
                v = row.get_string(real)
                return "" if v is None or v == "****" else str(v).strip()
            except Exception:
                return ""

        for idx in range(table.get_height()):
            row = table.get_row(idx)
            label = _get(row, "label")
            name_str = resolve_strref(_get(row, "name"), kdir) or label
            mapping[idx] = {
                "label": label,
                "name": name_str,
                "equipable_slots": _get(row, "equipableslots"),
                "num_dice": _get(row, "numdice"),
                "die_to_roll": _get(row, "dietoroll"),
                "crit_threat": _get(row, "critthreat"),
                "crit_hit_mult": _get(row, "crithitmult"),
                "base_ac": _get(row, "baseac"),
                "dex_bonus": _get(row, "dexbonus"),
                "weapon_type": _get(row, "weapontype"),
                "weapon_wield": _get(row, "weaponwield"),
                "ranged": _get(row, "rangedweapon"),
                "armor_check_pen": _get(row, "armorcheckpen"),
                "damage_flags": _get(row, "damageflags"),
            }

    if CACHE_DIR.is_dir():
        for old in CACHE_DIR.glob("baseitems_*.json"):
            if old != cache_file:
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass
    _atomic_write_json(cache_file, {str(k): v for k, v in mapping.items()})
    _MEM_BASEITEMS[key] = mapping
    return mapping


def get_cached_jrl_index(kotor_dir: Path = KOTOR2_DIR) -> dict[str, dict[str, Any]]:
    """Return global.jrl quest categories & entries index with French strings resolved, cached on disk."""
    key = str(kotor_dir)
    if key in _MEM_JRL_INDEX:
        return _MEM_JRL_INDEX[key]

    kdir = Path(kotor_dir)
    ov_jrl = kdir / "Override" / "global.jrl"
    tlk_path = kdir / "dialog.tlk"
    tlk_sig = f"{tlk_path.stat().st_mtime_ns}" if tlk_path.is_file() else "notlk"
    jrl_sig = f"ov_{ov_jrl.stat().st_size}_{ov_jrl.stat().st_mtime_ns}" if ov_jrl.is_file() else "bif"
    ensure_runtime_dirs()
    cache_file = CACHE_DIR / f"global_jrl_{jrl_sig}_{tlk_sig}.json"

    if cache_file.is_file():
        try:
            loaded = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for cat in loaded.values():
                    if isinstance(cat, dict) and isinstance(cat.get("entries"), dict):
                        cat["entries"] = {int(ek): ev for ek, ev in cat["entries"].items()}
                _MEM_JRL_INDEX[key] = loaded
                return loaded
        except Exception:
            pass

    ensure_pykotor_path()
    from pykotor.extract.installation import Installation
    from pykotor.resource.formats.gff import read_gff
    from pykotor.resource.type import ResourceType

    if ov_jrl.is_file():
        jrl_bytes: bytes | None = ov_jrl.read_bytes()
    else:
        inst = Installation(kdir)
        res = inst.resource("global", ResourceType.JRL)
        jrl_bytes = bytes(res.data) if res is not None and res.data else None

    jrl_index: dict[str, dict[str, Any]] = {}
    if jrl_bytes is not None:
        jrl_root = read_gff(jrl_bytes).root
        if jrl_root.exists("Categories"):
            for cat in jrl_root.get_list("Categories"):
                raw_tag = decode_cp1252(cat.acquire("Tag", ""))
                tag = raw_tag.lower()
                if not tag:
                    continue
                name = resolve_locstring(cat.get_locstring("Name") if cat.exists("Name") else None, kdir)
                entries: dict[int, dict[str, Any]] = {}
                if cat.exists("EntryList"):
                    for e in cat.get_list("EntryList"):
                        eid = int(e.acquire("ID", -1))
                        txt = resolve_locstring(e.get_locstring("Text") if e.exists("Text") else None, kdir)
                        is_end = bool(e.acquire("End", 0))
                        entries[eid] = {"text": txt, "end": is_end}
                jrl_index[tag] = {"tag": raw_tag, "name": name, "entries": entries}

    if CACHE_DIR.is_dir():
        for old in CACHE_DIR.glob("global_jrl_*.json"):
            if old != cache_file:
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass
    serializable = {
        tk: {**tv, "entries": {str(ek): ev for ek, ev in tv["entries"].items()}}
        for tk, tv in jrl_index.items()
    }
    _atomic_write_json(cache_file, serializable)
    _MEM_JRL_INDEX[key] = jrl_index
    return jrl_index


def capture_driver_crop_hd(
    region: str = "full_1024",
    *,
    driver_url: str = DRIVER_URL,
    session_id: str = "",
    save_prefix: str = "crop",
) -> dict[str, Any]:
    """Fetch a binary PNG crop from kotor2_driver_server (:8081/capture_crop) and save it cleanly."""
    params = urllib.parse.urlencode({"region": region})
    url = f"{driver_url.rstrip('/')}/capture_crop?{params}"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            if "application/json" in ctype.lower():
                data = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(data, dict):
                    data.setdefault("ok", resp.status == 200)
                    return data

            width: int | None = None
            height: int | None = None
            try:
                from PIL import Image

                im = Image.open(io.BytesIO(raw))
                width, height = im.size
            except Exception:
                pass

            ensure_runtime_dirs()
            shots_dir = (SESSIONS_DIR / session_id / "shots") if session_id else (RUNTIME_DIR / "shots")
            shots_dir.mkdir(parents=True, exist_ok=True)
            out_path = shots_dir / f"{save_prefix}_{region}.png"
            out_path.write_bytes(raw)
            return {
                "ok": True,
                "region": region,
                "content_type": ctype or "image/png",
                "bytes": len(raw),
                "width": width,
                "height": height,
                "saved_path": str(out_path),
            }
    except (urllib.error.URLError, TimeoutError, OSError):
        return {"ok": False, "reason": "driver_offline", "driver_url": driver_url, "region": region}
    except Exception as exc:
        return {"ok": False, "reason": "capture_error", "error": str(exc), "region": region}
