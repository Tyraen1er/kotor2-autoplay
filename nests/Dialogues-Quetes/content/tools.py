"""Outils specialises du nid Dialogues-Quetes pour Kotor2-autoplay.

Strictement lecture seule sur l'installation KotOR 2 et les sauvegardes de reference.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

KOTOR2_DIR = Path(r"D:\SteamLibrary\steamapps\common\Knights of the Old Republic II")
CLOUDSAVES_DIR = KOTOR2_DIR / "cloudsaves" / "50430446"
DRIVER_URL = "http://127.0.0.1:8081"

SAVE_PRESETS: dict[str, str] = {
    "avant-combat": "000007 - Game6",
    "etabli": "000008 - Game7",
    "quicksave": "000000 - QUICKSAVE",
    "autosave": "000001 - AUTOSAVE",
    "test_auto": "000099 - TEST_AUTO",
}

_TLK_CACHE: Any | None = None


def _decode_str(val: Any) -> str:
    if isinstance(val, bytes):
        return val.decode("cp1252", errors="replace").strip()
    return str(val).strip()


def _resolve_save_dir(save_name: str, module_hint: str = "") -> Path:
    try:
        from core.kotor_io import resolve_kotor_save_dir

        resolved = resolve_kotor_save_dir(save_name, cloudsaves_dir=CLOUDSAVES_DIR, module_hint=module_hint)
        if resolved is not None:
            return resolved
    except Exception:
        pass
    key = (save_name or "latest").strip().lower()
    if key in SAVE_PRESETS:
        return CLOUDSAVES_DIR / SAVE_PRESETS[key]
    cand = Path(save_name)
    if cand.is_dir():
        return cand
    return CLOUDSAVES_DIR / save_name


def _get_tlk() -> Any | None:
    global _TLK_CACHE
    if _TLK_CACHE is not None:
        return _TLK_CACHE
    tlk_path = KOTOR2_DIR / "dialog.tlk"
    if not tlk_path.is_file():
        return None
    from pykotor.resource.formats.tlk import read_tlk

    _TLK_CACHE = read_tlk(tlk_path)
    return _TLK_CACHE


def _resolve_locstring(loc: Any, tlk: Any | None = None) -> str:
    try:
        from core.kotor_io import resolve_locstring as _fast_loc

        return _fast_loc(loc, KOTOR2_DIR)
    except Exception:
        pass
    if loc is None:
        return ""
    if hasattr(loc, "values"):
        for val in loc.values():
            if val is not None:
                s = _decode_str(val)
                if s:
                    return s
    stringref = getattr(loc, "stringref", -1)
    if tlk is not None and isinstance(stringref, int) and 0 <= stringref < len(tlk):
        try:
            entry = tlk.get(stringref)
            if entry is not None and getattr(entry, "text", None):
                return _decode_str(entry.text)
        except Exception:
            pass
    return ""


def _load_global_jrl_data() -> bytes | None:
    override_jrl = KOTOR2_DIR / "Override" / "global.jrl"
    if override_jrl.is_file():
        return override_jrl.read_bytes()
    from pykotor.extract.installation import Installation
    from pykotor.resource.type import ResourceType

    inst = Installation(KOTOR2_DIR)
    res = inst.resource("global", ResourceType.JRL)
    return res.data if res is not None else None


def inspect_active_quests(save_name: str = "latest", module_hint: str = "") -> dict[str, Any]:
    """Lit PARTYTABLE.res (JNL_Entries, SWVarTable) + global.jrl + dialog.tlk FR."""
    try:
        from core.kotor_io import get_cached_jrl_index
        from pykotor.resource.formats.gff import read_gff

        save_dir = _resolve_save_dir(save_name, module_hint=module_hint)
        pt_path = save_dir / "PARTYTABLE.res"
        if not pt_path.is_file():
            return {"ok": False, "error": f"PARTYTABLE.res introuvable dans {save_dir}"}

        jrl_index = get_cached_jrl_index(KOTOR2_DIR)

        pt_root = read_gff(pt_path).root
        quests: list[dict[str, Any]] = []
        if pt_root.exists("JNL_Entries"):
            for entry in pt_root.get_list("JNL_Entries"):
                plot_id = _decode_str(entry.acquire("JNL_PlotID", ""))
                state = int(entry.acquire("JNL_State", 0))
                cat = jrl_index.get(plot_id.lower())
                q_name = cat["name"] if cat else plot_id
                step_info = cat["entries"].get(state) if cat else None
                q_text = step_info["text"] if step_info else ""
                is_end = bool(step_info["end"]) if step_info else False
                quests.append(
                    {
                        "Tag": plot_id,
                        "State": state,
                        "Name": q_name,
                        "Text": q_text,
                        "Completed": is_end,
                    }
                )

        # Resume leger des variables globales presentes dans PARTYTABLE.res
        sw_vars_count = 0
        if pt_root.exists("SWVarTable"):
            sw_vars_count = len(pt_root.get_list("SWVarTable"))

        return {
            "ok": True,
            "save_name": save_name,
            "save_dir": str(save_dir),
            "quest_count": len(quests),
            "quests": quests,
            "sw_var_table_count": sw_vars_count,
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _iter_module_dlg_resources(module_name: str) -> list[tuple[str, bytes]]:
    from pykotor.resource.formats.erf import read_erf
    from pykotor.resource.formats.rim import read_rim

    results: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    modules_dir = KOTOR2_DIR / "Modules"

    def _find_ci(directory: Path, filename: str) -> Path | None:
        if not directory.is_dir():
            return None
        target = filename.lower()
        for p in directory.iterdir():
            if p.name.lower() == target and p.is_file():
                return p
        return None

    # 1. Override (priorite max)
    override_dir = KOTOR2_DIR / "Override"
    if override_dir.is_dir():
        mod_l = module_name.lower()
        for p in override_dir.iterdir():
            if p.is_file() and p.suffix.lower() == ".dlg" and mod_l in p.stem.lower():
                key = p.stem.lower()
                if key not in seen:
                    seen.add(key)
                    results.append((p.stem, p.read_bytes()))

    # 2. Archives RIM / ERF du module
    for suffix, reader in (("_dlg.erf", read_erf), ("_s.rim", read_rim), (".rim", read_rim)):
        arch_path = _find_ci(modules_dir, f"{module_name}{suffix}")
        if arch_path is None:
            continue
        try:
            arch = reader(arch_path)
            for res in arch:
                if res.restype.extension == "dlg":
                    resref = str(res.resref)
                    key = resref.lower()
                    if key not in seen:
                        seen.add(key)
                        results.append((resref, bytes(res.data)))
        except Exception:
            continue

    return results


def search_module_dialogues(
    module_name: str,
    query: str = "",
    max_results: int = 15,
) -> dict[str, Any]:
    """Parcourt les .dlg d'un module via pykotor + dialog.tlk FR et retourne les extraits."""
    mod = str(module_name).strip()
    if not mod:
        return {"ok": False, "error": "module_name vide"}

    limit = max(1, min(100, int(max_results)))
    ql = str(query or "").strip().lower()

    try:
        from pykotor.resource.formats.gff import read_gff

        dlg_resources = _iter_module_dlg_resources(mod)
        matches: list[dict[str, Any]] = []

        for dlg_name, raw in dlg_resources:
            if len(matches) >= limit:
                break
            try:
                root = read_gff(raw).root
            except Exception:
                continue

            for list_name, role in (("EntryList", "npc"), ("ReplyList", "player")):
                if not root.exists(list_name):
                    continue
                for idx, node in enumerate(root.get_list(list_name)):
                    loc = node.get_locstring("Text") if node.exists("Text") else None
                    text = _resolve_locstring(loc)
                    if not text:
                        continue
                    speaker = _decode_str(node.acquire("Speaker", "")) if node.exists("Speaker") else ""
                    if ql and (ql not in text.lower() and ql not in dlg_name.lower() and ql not in speaker.lower()):
                        continue
                    matches.append(
                        {
                            "dlg": dlg_name,
                            "role": role,
                            "index": idx,
                            "speaker": speaker,
                            "text": text[:320],
                        }
                    )
                    if len(matches) >= limit:
                        break
                if len(matches) >= limit:
                    break

        return {
            "ok": True,
            "module": mod,
            "query": query,
            "dlg_files_scanned": len(dlg_resources),
            "result_count": len(matches),
            "results": matches,
        }
    except Exception as exc:
        return {"ok": False, "module": mod, "error": f"{type(exc).__name__}: {exc}"}


def capture_dialogue_hd(session_id: str = "") -> dict[str, Any]:
    """Capture dialogue_npc et dialogue_replies en PNG HD via http://127.0.0.1:8081/capture_crop."""
    from core.kotor_io import capture_driver_crop_hd

    regions = ("dialogue_npc", "dialogue_replies")
    captures: dict[str, Any] = {}
    for region in regions:
        res = capture_driver_crop_hd(
            region,
            driver_url=DRIVER_URL,
            session_id=session_id,
            save_prefix="dialogue",
        )
        if not res.get("ok"):
            return {
                "ok": False,
                "reason": res.get("reason", "driver_offline"),
                "driver_url": DRIVER_URL,
                "regions_requested": list(regions),
            }
        captures[region] = res
    return {
        "ok": True,
        "driver_url": DRIVER_URL,
        "captures": captures,
    }


TOOLS_REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    "inspect_active_quests": inspect_active_quests,
    "search_module_dialogues": search_module_dialogues,
    "capture_dialogue_hd": capture_dialogue_hd,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Outils Dialogues-Quetes (Kotor2-autoplay)")
    parser.add_argument("--list", action="store_true", help="Liste les outils disponibles")
    parser.add_argument("--call", default=None, help="Nom de l'outil a appeler")
    parser.add_argument("--args", default="{}", help="Arguments JSON de l'outil")
    args = parser.parse_args()

    if args.list:
        print(json.dumps({"tools": sorted(TOOLS_REGISTRY.keys())}, ensure_ascii=False, indent=2))
        return 0

    if args.call:
        fn = TOOLS_REGISTRY.get(args.call)
        if fn is None:
            print(json.dumps({"ok": False, "error": f"Outil inconnu: {args.call}"}, ensure_ascii=False))
            return 1
        try:
            call_args = json.loads(args.args) if args.args else {}
        except json.JSONDecodeError as exc:
            print(json.dumps({"ok": False, "error": f"JSON invalide: {exc}"}, ensure_ascii=False))
            return 1
        result = fn(**call_args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok", True) else 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
