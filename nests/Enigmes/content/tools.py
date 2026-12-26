"""Outils du specialiste Enigmes pour KotOR 2 Autoplay."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import ast
import base64
import itertools
import json
import operator
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_KOTOR2_DIR = Path(r"D:\SteamLibrary\steamapps\common\Knights of the Old Republic II")
DEFAULT_PYKOTOR_SITE = Path(r"C:\Users\emman\Desktop\dev\D20_Overhaul_KotOR_2\.venv\Lib\site-packages")


def _ensure_pykotor_path() -> None:
    try:
        from core.paths import ensure_pykotor_path  # type: ignore[import-not-found]

        ensure_pykotor_path()
    except Exception:
        site_str = str(DEFAULT_PYKOTOR_SITE)
        if DEFAULT_PYKOTOR_SITE.exists() and site_str not in sys.path:
            sys.path.insert(0, site_str)


def _get_kotor2_dir() -> Path:
    try:
        from core.paths import KOTOR2_DIR  # type: ignore[import-not-found]

        return Path(KOTOR2_DIR)
    except Exception:
        return DEFAULT_KOTOR2_DIR


_tlk_cache: dict[str, Any] = {}


def _load_tlk(kotor_dir: Path) -> Any | None:
    key = str(kotor_dir)
    if key in _tlk_cache:
        return _tlk_cache[key]
    _ensure_pykotor_path()
    from pykotor.resource.formats.tlk import read_tlk

    tlk_path = kotor_dir / "dialog.tlk"
    if not tlk_path.exists():
        return None
    tlk = read_tlk(tlk_path)
    _tlk_cache[key] = tlk
    return tlk


def _resolve_locstring(loc: Any, tlk: Any | None = None) -> str:
    try:
        from core.kotor_io import resolve_locstring as _fast_loc

        return _fast_loc(loc, _get_kotor2_dir())
    except Exception:
        pass
    if loc is None:
        return ""
    stringref = getattr(loc, "stringref", -1)
    if tlk is not None and isinstance(stringref, int) and stringref >= 0:
        try:
            entry = tlk.get(stringref)
            if entry is not None and entry.text:
                return entry.text.replace("\r\n", "\n").strip()
        except Exception:
            pass
    try:
        for _lang, text in loc:
            if text:
                return str(text).strip()
    except Exception:
        pass
    return ""


def _extract_dlg_resources(kotor_dir: Path, module_name: str) -> tuple[list[tuple[str, str, bytes]], list[str]]:
    """Retourne ([(resname, source, raw_bytes)], sources_checked)."""
    _ensure_pykotor_path()
    from pykotor.resource.formats.erf import read_erf
    from pykotor.resource.formats.rim import read_rim
    from pykotor.resource.type import ResourceType

    mod_lower = module_name.strip().lower()
    if mod_lower.endswith((".rim", ".erf", ".mod")):
        mod_lower = mod_lower.rsplit(".", 1)[0]

    results: list[tuple[str, str, bytes]] = []
    seen: set[str] = set()
    sources_checked: list[str] = []

    modules_dir = kotor_dir / "Modules"
    candidate_names = [
        f"{mod_lower}.rim",
        f"{mod_lower}_s.rim",
        f"{mod_lower}_dlg.erf",
        f"{mod_lower}.mod",
    ]

    if modules_dir.exists():
        by_lower = {p.name.lower(): p for p in modules_dir.iterdir() if p.is_file()}
        for cname in candidate_names:
            path = by_lower.get(cname)
            if path is None:
                continue
            sources_checked.append(str(path.name))
            try:
                archive = read_rim(path) if path.suffix.lower() == ".rim" else read_erf(path)
                for res in archive:
                    if res.restype == ResourceType.DLG:
                        key = str(res.resref).lower()
                        if key not in seen:
                            seen.add(key)
                            results.append((str(res.resref), path.name, bytes(res.data)))
            except Exception:
                continue

    override_dir = kotor_dir / "Override"
    if override_dir.exists():
        for p in override_dir.iterdir():
            if p.is_file() and p.suffix.lower() == ".dlg":
                stem_lower = p.stem.lower()
                if mod_lower in stem_lower:
                    sources_checked.append(f"Override/{p.name}")
                    if stem_lower not in seen:
                        seen.add(stem_lower)
                        try:
                            results.append((p.stem, f"Override/{p.name}", p.read_bytes()))
                        except Exception:
                            continue

    return results, sources_checked


def inspect_module_dialogs(module_name: str, search_term: str = "", max_entries: int = 25) -> dict[str, Any]:
    """Lit les dialogues .dlg d'un module via pykotor et resout les textes FR via dialog.tlk."""
    _ensure_pykotor_path()
    try:
        from pykotor.extract.installation import Installation  # noqa: F401
        from pykotor.resource.generics.dlg import read_dlg
        from pykotor.resource.formats.erf import read_erf  # noqa: F401
        from pykotor.resource.formats.rim import read_rim  # noqa: F401
        from pykotor.resource.formats.tlk import read_tlk  # noqa: F401
    except Exception as exc:
        return {"ok": False, "error": f"Import pykotor impossible: {exc}"}

    kotor_dir = _get_kotor2_dir()
    if not kotor_dir.exists():
        return {"ok": False, "error": f"Dossier KotOR 2 introuvable: {kotor_dir}"}

    dlg_items, sources_checked = _extract_dlg_resources(kotor_dir, module_name)
    tlk = None
    if not dlg_items:
        return {
            "ok": False,
            "module": module_name,
            "sources_checked": sources_checked,
            "error": f"Aucune ressource .dlg trouvee pour le module '{module_name}'.",
        }

    term_lower = (search_term or "").strip().lower()
    cap = max(1, min(int(max_entries), 100))
    entries: list[dict[str, Any]] = []
    dialogs_scanned = 0
    total_matches = 0

    for resname, source, raw in dlg_items:
        dialogs_scanned += 1
        try:
            dlg = read_dlg(raw)
        except Exception:
            continue

        all_nodes: list[tuple[str, Any]] = []
        try:
            for node in dlg.all_entries():
                all_nodes.append(("entry", node))
            for node in dlg.all_replies():
                all_nodes.append(("reply", node))
        except Exception:
            continue

        for kind, node in all_nodes:
            text = _resolve_locstring(getattr(node, "text", None), tlk)
            script = str(getattr(node, "script1", "") or "").strip()
            script2 = str(getattr(node, "script2", "") or "").strip()
            active_scripts: list[str] = []
            for link in getattr(node, "links", []) or []:
                act = str(getattr(link, "active1", "") or "").strip()
                act2 = str(getattr(link, "active2", "") or "").strip()
                if act and act not in active_scripts:
                    active_scripts.append(act)
                if act2 and act2 not in active_scripts:
                    active_scripts.append(act2)
            speaker = str(getattr(node, "speaker", "") or "").strip()
            comment = str(getattr(node, "comment", "") or "").strip()

            haystack = " ".join([resname, speaker, text, script, script2, comment, " ".join(active_scripts)]).lower()
            if term_lower and term_lower not in haystack:
                continue
            if not term_lower and not text:
                continue

            total_matches += 1
            if len(entries) < cap:
                entry_obj: dict[str, Any] = {
                    "dialog": resname,
                    "source": source,
                    "kind": kind,
                    "speaker": speaker,
                    "text": text[:320],
                }
                if script:
                    entry_obj["script"] = script
                if script2:
                    entry_obj["script2"] = script2
                if active_scripts:
                    entry_obj["active_scripts"] = active_scripts[:5]
                entries.append(entry_obj)

    return {
        "ok": True,
        "module": module_name,
        "search_term": search_term,
        "sources_checked": sources_checked,
        "dialogs_found": len(dlg_items),
        "dialogs_scanned": dialogs_scanned,
        "total_matches": total_matches,
        "returned": len(entries),
        "entries": entries,
    }


_SAFE_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_SAFE_UNARYOPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _safe_eval_ast(node: ast.AST) -> float | int:
    if isinstance(node, ast.Expression):
        return _safe_eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BINOPS:
        left = _safe_eval_ast(node.left)
        right = _safe_eval_ast(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("Exposant trop grand (limite 100).")
        return _SAFE_BINOPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARYOPS:
        return _SAFE_UNARYOPS[type(node.op)](_safe_eval_ast(node.operand))
    raise ValueError(f"Operation AST non autorisee: {type(node).__name__}")


def _hanoi_moves(n: int, src: str, aux: str, dst: str, out: list[str]) -> None:
    if n <= 0:
        return
    _hanoi_moves(n - 1, src, dst, aux, out)
    out.append(f"{src} -> {dst}")
    _hanoi_moves(n - 1, aux, src, dst, out)


def _solve_equation_search(items: list[float | int], target: float | int) -> dict[str, Any]:
    if not items or len(items) > 5:
        return {"ok": False, "error": "equation_search requiert entre 1 et 5 nombres."}
    nums = [float(x) for x in items]
    tgt = float(target)
    ops = [
        ("+", operator.add),
        ("-", operator.sub),
        ("*", operator.mul),
        ("/", operator.truediv),
    ]
    solutions: list[str] = []
    seen_expr: set[str] = set()

    def _fmt(v: float) -> str:
        return str(int(v)) if float(v).is_integer() else str(v)

    # Search both full-length and subset permutations
    for length in (len(nums), *[k for k in range(len(nums) - 1, 1, -1)]):
        for perm in itertools.permutations(nums, length):
            for op_combo in itertools.product(ops, repeat=length - 1):
                # Left-associative evaluation
                try:
                    val = perm[0]
                    expr = _fmt(perm[0])
                    valid = True
                    for idx, (sym, fn) in enumerate(op_combo):
                        nxt = perm[idx + 1]
                        if sym == "/" and abs(nxt) < 1e-12:
                            valid = False
                            break
                        val = fn(val, nxt)
                        expr = f"({expr} {sym} {_fmt(nxt)})"
                    if valid and abs(val - tgt) < 1e-6 and expr not in seen_expr:
                        seen_expr.add(expr)
                        solutions.append(expr)
                        if len(solutions) >= 10:
                            return {"ok": True, "mode": "equation_search", "target": target, "items": items, "solutions": solutions}
                except Exception:
                    continue

                # Also try parenthesized binary tree for 3 or 4 items (standard precedence)
                if length in (3, 4):
                    raw_expr = " ".join(
                        [_fmt(perm[0])] + [f"{op_combo[i][0]} {_fmt(perm[i + 1])}" for i in range(length - 1)]
                    )
                    try:
                        val2 = _safe_eval_ast(ast.parse(raw_expr, mode="eval"))
                        if abs(float(val2) - tgt) < 1e-6 and raw_expr not in seen_expr:
                            seen_expr.add(raw_expr)
                            solutions.append(raw_expr)
                            if len(solutions) >= 10:
                                return {
                                    "ok": True,
                                    "mode": "equation_search",
                                    "target": target,
                                    "items": items,
                                    "solutions": solutions,
                                }
                    except Exception:
                        continue

        if solutions:
            break

    return {
        "ok": True,
        "mode": "equation_search",
        "target": target,
        "items": items,
        "found": len(solutions) > 0,
        "solutions": solutions,
    }


def _detect_sequence(items: list[float | int]) -> dict[str, Any]:
    if not items or len(items) < 2:
        return {"ok": False, "error": "sequence requiert au moins 2 nombres."}
    nums = [float(x) for x in items]
    diffs = [nums[i + 1] - nums[i] for i in range(len(nums) - 1)]

    if all(abs(d - diffs[0]) < 1e-9 for d in diffs):
        step = diffs[0]
        nxt = nums[-1] + step
        return {
            "ok": True,
            "mode": "sequence",
            "pattern": "arithmetique",
            "step": int(step) if step.is_integer() else step,
            "next_value": int(nxt) if nxt.is_integer() else nxt,
            "next_three": [int(nums[-1] + step * k) if (nums[-1] + step * k).is_integer() else nums[-1] + step * k for k in (1, 2, 3)],
        }

    if all(abs(nums[i]) > 1e-12 for i in range(len(nums) - 1)):
        ratios = [nums[i + 1] / nums[i] for i in range(len(nums) - 1)]
        if all(abs(r - ratios[0]) < 1e-6 for r in ratios):
            ratio = ratios[0]
            nxt = nums[-1] * ratio
            return {
                "ok": True,
                "mode": "sequence",
                "pattern": "geometrique",
                "ratio": int(ratio) if float(ratio).is_integer() else round(ratio, 6),
                "next_value": int(nxt) if abs(nxt - round(nxt)) < 1e-6 else round(nxt, 6),
            }

    # Finite differences up to depth 4
    table = [nums]
    while len(table[-1]) >= 2 and len(table) <= 5:
        row = [table[-1][i + 1] - table[-1][i] for i in range(len(table[-1]) - 1)]
        table.append(row)
        if len(row) >= 2 and all(abs(x - row[0]) < 1e-9 for x in row):
            # Reconstruct next value
            last_ext = [r[-1] for r in table]
            for idx in range(len(last_ext) - 2, -1, -1):
                last_ext[idx] += last_ext[idx + 1]
            nxt = last_ext[0]
            return {
                "ok": True,
                "mode": "sequence",
                "pattern": f"differences_finies_ordre_{len(table) - 1}",
                "differences": [[int(x) if float(x).is_integer() else round(x, 4) for x in r] for r in table[1:]],
                "next_value": int(nxt) if abs(nxt - round(nxt)) < 1e-6 else round(nxt, 6),
            }

    return {
        "ok": True,
        "mode": "sequence",
        "pattern": "non_triviale",
        "differences": [[int(x) if float(x).is_integer() else round(x, 4) for x in r] for r in table[1:]],
    }


def solve_math_or_logic(
    mode: str,
    expression: str = "",
    items: list[float | int] | None = None,
    target: float | int | None = None,
    num_disks: int = 4,
) -> dict[str, Any]:
    """Solveur deterministe (eval AST securise, hanoi, equation_search, sequence)."""
    m = (mode or "").strip().lower()
    if m == "eval":
        if not expression.strip():
            return {"ok": False, "error": "expression vide pour mode='eval'."}
        try:
            tree = ast.parse(expression.strip(), mode="eval")
            value = _safe_eval_ast(tree)
            return {"ok": True, "mode": "eval", "expression": expression.strip(), "result": value}
        except Exception as exc:
            return {"ok": False, "mode": "eval", "expression": expression, "error": str(exc)}

    if m == "hanoi":
        n = max(1, min(int(num_disks), 6))
        moves: list[str] = []
        _hanoi_moves(n, "A", "B", "C", moves)
        return {
            "ok": True,
            "mode": "hanoi",
            "num_disks": n,
            "optimal_count": len(moves),
            "moves": moves,
        }

    if m == "equation_search":
        if items is None or target is None:
            return {"ok": False, "error": "items et target sont requis pour mode='equation_search'."}
        return _solve_equation_search(items, target)

    if m == "sequence":
        if items is None:
            return {"ok": False, "error": "items est requis pour mode='sequence'."}
        return _detect_sequence(items)

    return {
        "ok": False,
        "error": f"mode inconnu: '{mode}'. Utiliser 'eval', 'hanoi', 'equation_search' ou 'sequence'.",
    }


def capture_puzzle_hd(region: str = "full_1024", session_id: str = "") -> dict[str, Any]:
    """Capture une zone HD via le driver HTTP local (127.0.0.1:8081/capture_crop)."""
    try:
        from core.kotor_io import capture_driver_crop_hd

        return capture_driver_crop_hd(region, session_id=session_id, save_prefix="puzzle")
    except Exception:
        pass
    params = urllib.parse.urlencode({"region": region})
    url = f"http://127.0.0.1:8081/capture_crop?{params}"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            if "application/json" in ctype.lower():
                data = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(data, dict):
                    data.setdefault("ok", True)
                    return data
            return {
                "ok": True,
                "region": region,
                "content_type": ctype,
                "bytes": len(raw),
                "image_base64_preview": base64.b64encode(raw[:96]).decode("ascii"),
            }
    except (urllib.error.URLError, TimeoutError, OSError):
        return {"ok": False, "reason": "driver_offline", "url": url, "region": region}
    except Exception as exc:
        return {"ok": False, "reason": "capture_error", "error": str(exc), "region": region}


TOOLS_REGISTRY: dict[str, dict[str, Any]] = {
    "inspect_module_dialogs": {
        "fn": inspect_module_dialogs,
        "doc": "Lit les fichiers .dlg d'un module KotOR 2 via pykotor et resout les textes FR via dialog.tlk.",
        "args": {
            "module_name": "str (ex: '103per')",
            "search_term": "str optionnel pour filtrer",
            "max_entries": "int (defaut 25)",
        },
    },
    "solve_math_or_logic": {
        "fn": solve_math_or_logic,
        "doc": "Solveur deterministe: mode='eval' | 'hanoi' | 'equation_search' | 'sequence'.",
        "args": {
            "mode": "str ('eval', 'hanoi', 'equation_search', 'sequence')",
            "expression": "str pour mode='eval'",
            "items": "list[number] pour equation_search/sequence",
            "target": "number pour equation_search",
            "num_disks": "int (1..6, defaut 4) pour mode='hanoi'",
        },
    },
    "capture_puzzle_hd": {
        "fn": capture_puzzle_hd,
        "doc": "Appelle http://127.0.0.1:8081/capture_crop pour capturer la zone d'enigme en HD.",
        "args": {"region": "str (defaut 'full_1024')"},
    },
}


def _main() -> None:
    parser = argparse.ArgumentParser(description="Outils du specialiste Enigmes")
    parser.add_argument("--list", action="store_true", help="Liste les outils disponibles")
    parser.add_argument("--call", type=str, help="Nom de l'outil a appeler")
    parser.add_argument("--args", type=str, default="{}", help="Arguments JSON")
    parsed = parser.parse_args()

    if parsed.list:
        listing = {k: {"doc": v["doc"], "args": v["args"]} for k, v in TOOLS_REGISTRY.items()}
        print(json.dumps(listing, ensure_ascii=False, indent=2))
        return

    if parsed.call:
        entry = TOOLS_REGISTRY.get(parsed.call)
        if not entry:
            print(json.dumps({"ok": False, "error": f"Outil inconnu: {parsed.call}"}, ensure_ascii=False))
            sys.exit(1)
        kwargs = json.loads(parsed.args or "{}")
        result = entry["fn"](**kwargs)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    parser.print_help()


if __name__ == "__main__":
    _main()
