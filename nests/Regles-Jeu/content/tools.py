"""Outils du specialiste Regles-Jeu pour KotOR 2 Autoplay."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import re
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
_inst_cache: dict[str, Any] = {}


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


def _resolve_strref(raw_val: str, tlk: Any | None = None) -> str:
    if not raw_val:
        return ""
    try:
        from core.kotor_io import resolve_strref as _fast_strref

        return _fast_strref(raw_val, _get_kotor2_dir())
    except Exception:
        pass
    if tlk is None:
        return ""
    s = str(raw_val).strip()
    if not s or s == "****" or not s.lstrip("-").isdigit():
        return ""
    idx = int(s)
    if idx < 0:
        return ""
    try:
        entry = tlk.get(idx)
        return entry.text.replace("\r\n", "\n").strip() if entry and entry.text else ""
    except Exception:
        return ""


def _load_2da_with_source(kotor_dir: Path, table_name: str) -> tuple[Any | None, str]:
    _ensure_pykotor_path()
    from pykotor.extract.installation import Installation
    from pykotor.resource.formats.twoda import read_2da
    from pykotor.resource.type import ResourceType

    clean_name = table_name.strip().lower()
    if clean_name.endswith(".2da"):
        clean_name = clean_name[:-4]

    override_dir = kotor_dir / "Override"
    if override_dir.exists():
        by_lower = {p.name.lower(): p for p in override_dir.iterdir() if p.is_file()}
        ov_path = by_lower.get(f"{clean_name}.2da")
        if ov_path is not None:
            return read_2da(ov_path), f"Override/{ov_path.name}"

    key = str(kotor_dir)
    inst = _inst_cache.get(key)
    if inst is None:
        inst = Installation(kotor_dir)
        _inst_cache[key] = inst

    res = inst.resource(clean_name, ResourceType.TWO_DA)
    if res is not None and res.data:
        return read_2da(res.data), f"BIF:{getattr(res, 'filepath', clean_name)}"
    return None, "missing"


def detect_active_ruleset() -> dict[str, Any]:
    """Inspecte Override/ (feat.2da, spells.2da, baseitems.2da) pour identifier le ruleset actif."""
    _ensure_pykotor_path()
    from pykotor.resource.formats.twoda import read_2da

    kotor_dir = _get_kotor2_dir()
    if not kotor_dir.exists():
        return {"ok": False, "error": f"Dossier KotOR 2 introuvable: {kotor_dir}"}

    override_dir = kotor_dir / "Override"
    if not override_dir.exists():
        return {
            "ok": True,
            "ruleset": "Vanilla",
            "override_exists": False,
            "indicators": {},
        }

    ov_files = {p.name.lower(): p for p in override_dir.iterdir() if p.is_file()}
    checked_tables = ("feat.2da", "spells.2da", "baseitems.2da")
    indicators: dict[str, Any] = {
        "override_file_count": len(ov_files),
        "tables": {},
    }

    overhaul_hits = 0
    tslrcm_hits = 0

    for fname in checked_tables:
        p = ov_files.get(fname)
        if p is None:
            indicators["tables"][fname] = {"present_in_override": False}
            continue
        info: dict[str, Any] = {"present_in_override": True, "size_bytes": p.stat().st_size}
        try:
            tbl = read_2da(p)
            info["row_count"] = tbl.get_height()
            labels = []
            for row in tbl:
                lbl = str(row.get_string("label") or "").lower()
                if lbl and lbl != "****":
                    labels.append(lbl)
            if fname == "feat.2da":
                ataru_like = [x for x in labels if any(k in x for k in ("ataru", "makashi", "soresu", "shien", "juyo", "d20"))]
                info["overhaul_style_labels"] = ataru_like[:10]
                if tbl.get_height() > 210 or ataru_like:
                    overhaul_hits += 1
            elif fname == "spells.2da":
                if tbl.get_height() > 230:
                    overhaul_hits += 1
            elif fname == "baseitems.2da":
                if tbl.get_height() > 105:
                    overhaul_hits += 1
        except Exception as exc:
            info["read_error"] = str(exc)
        indicators["tables"][fname] = info

    # Indicators for TSLRCM / Overhaul scripts/files in Override
    tslrcm_markers = [name for name in ov_files if "tslrcm" in name or "k_sup_gohawk" in name or "a_give" in name]
    d20_markers = [name for name in ov_files if "d20" in name or "overhaul" in name or "combat_log" in name or "iprp_resistcost" in name]
    indicators["d20_marker_files"] = d20_markers[:15]
    indicators["tslrcm_marker_files"] = tslrcm_markers[:15]

    if d20_markers:
        overhaul_hits += 1
    if tslrcm_markers:
        tslrcm_hits += 1

    # Also check combat_log.txt as a strong D20 Overhaul signature
    if (kotor_dir / "combat_log.txt").exists():
        indicators["combat_log_present"] = True
        overhaul_hits += 1
    else:
        indicators["combat_log_present"] = False

    if overhaul_hits >= 2:
        ruleset = "D20_Overhaul"
    elif tslrcm_hits >= 1:
        ruleset = "TSLRCM"
    elif len(ov_files) > 0:
        ruleset = "Vanilla+Override"
    else:
        ruleset = "Vanilla"

    return {
        "ok": True,
        "ruleset": ruleset,
        "overhaul_score": overhaul_hits,
        "tslrcm_score": tslrcm_hits,
        "indicators": indicators,
    }


def query_game_2da(
    table_name: str,
    search: str = "",
    columns: list[str] | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Charge <table_name>.2da (Override prioritaire sur BIF) et resout les strref via dialog.tlk FR."""
    _ensure_pykotor_path()
    kotor_dir = _get_kotor2_dir()
    if not kotor_dir.exists():
        return {"ok": False, "error": f"Dossier KotOR 2 introuvable: {kotor_dir}"}

    try:
        table, source = _load_2da_with_source(kotor_dir, table_name)
    except Exception as exc:
        return {"ok": False, "table": table_name, "error": str(exc)}

    if table is None:
        return {"ok": False, "table": table_name, "error": f"Table '{table_name}.2da' introuvable."}

    tlk = None
    headers = list(table.get_headers())
    strref_cols = [h for h in headers if h.lower() in ("name", "description", "strref", "desc") or "strref" in h.lower()]
    needle = (search or "").strip().lower()
    cap = max(1, min(int(limit), 100))

    selected_cols = [c for c in columns if c in headers] if columns else headers[:12]
    matches: list[dict[str, Any]] = []
    total_matches = 0

    for row_idx in range(table.get_height()):
        row = table.get_row(row_idx)
        row_data: dict[str, Any] = {"row": row_idx}
        resolved_texts: dict[str, str] = {}
        hay_parts: list[str] = [str(row_idx)]

        for h in headers:
            try:
                val = row.get_string(h)
            except Exception:
                val = ""
            if val is None:
                val = ""
            if h in selected_cols:
                row_data[h] = val
            if needle:
                hay_parts.append(str(val))
            if h in strref_cols and val not in ("", "****"):
                res_txt = _resolve_strref(val, tlk)
                if res_txt:
                    resolved_texts[f"{h}_fr"] = res_txt[:240]
                    if needle:
                        hay_parts.append(res_txt)

        if needle and needle not in " ".join(hay_parts).lower():
            continue

        total_matches += 1
        if len(matches) < cap:
            row_data.update(resolved_texts)
            matches.append(row_data)

    return {
        "ok": True,
        "table": table_name,
        "source": source,
        "row_count": table.get_height(),
        "headers": headers,
        "search": search,
        "total_matches": total_matches,
        "returned": len(matches),
        "rows": matches,
    }


def analyze_combat_and_feedback_logs(tail_lines: int = 60) -> dict[str, Any]:
    """Lit combat_log.txt et feedback_log.txt (cp1252) et synthetise les statistiques et anomalies."""
    kotor_dir = _get_kotor2_dir()
    cap = max(1, min(int(tail_lines), 500))

    def _read_tail(path: Path) -> tuple[bool, int, list[str]]:
        if not path.exists():
            return False, 0, []
        raw = path.read_bytes().decode("cp1252", errors="replace")
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        return True, len(lines), lines[-cap:]

    c_exists, c_total, c_lines = _read_tail(kotor_dir / "combat_log.txt")
    f_exists, f_total, f_lines = _read_tail(kotor_dir / "feedback_log.txt")

    hits = misses = parries = crits = rd_count = saves = 0
    damage_values: list[int] = []
    anomalies: list[str] = []

    for line in c_lines:
        low = line.lower()
        if "[touché]" in low or "[touche]" in low or "touche " in low:
            hits += 1
        if "[raté]" in low or "[rate]" in low or "rate son attaque" in low:
            misses += 1
        if "parade" in low or "paré" in low or "pare " in low or "dévié" in low:
            parries += 1
        if "critique" in low:
            crits += 1
        if "[rd/rés]" in low or "[rd/res]" in low or "réduction" in low or "resistance" in low or "résistance" in low:
            rd_count += 1
        if "sauvegarde" in low or "réflexes" in low or "vigueur" in low or "volonté" in low:
            saves += 1
        m_dmg = re.search(r"(\d+)\s+points?\s+de\s+d[ée]g[âa]ts", low)
        if m_dmg:
            val = int(m_dmg.group(1))
            if val > 0:
                damage_values.append(val)

    attacks_total = hits + misses
    hit_rate = round((hits / attacks_total) * 100.0, 1) if attacks_total > 0 else None
    miss_rate = round((misses / attacks_total) * 100.0, 1) if attacks_total > 0 else None

    if attacks_total >= 5 and hit_rate is not None and hit_rate < 35.0:
        anomalies.append(f"Taux de touche tres faible ({hit_rate}% sur {attacks_total} attaques).")
    if attacks_total >= 5 and crits > hits:
        anomalies.append("Plus de mentions de critique que de touches comptabilisees (verifier format du log).")
    if not c_exists:
        anomalies.append("combat_log.txt absent.")
    if not f_exists:
        anomalies.append("feedback_log.txt absent.")

    feedback_alerts: list[str] = []
    for line in f_lines:
        low = line.lower()
        if any(k in low for k in ("verrouill", "impossible", "échec", "echec", "insuffisant", "erreur", "bloqué", "bloque")):
            feedback_alerts.append(line)

    return {
        "ok": True,
        "tail_lines": cap,
        "combat_log": {
            "exists": c_exists,
            "total_lines": c_total,
            "analyzed_lines": len(c_lines),
            "hits": hits,
            "misses": misses,
            "hit_rate_pct": hit_rate,
            "miss_rate_pct": miss_rate,
            "parries_or_deflects": parries,
            "crit_mentions": crits,
            "rd_res_mentions": rd_count,
            "saving_throws": saves,
            "avg_damage_on_hit": round(sum(damage_values) / len(damage_values), 2) if damage_values else None,
            "last_lines": c_lines[-8:],
        },
        "feedback_log": {
            "exists": f_exists,
            "total_lines": f_total,
            "analyzed_lines": len(f_lines),
            "alerts_count": len(feedback_alerts),
            "alerts": feedback_alerts[-10:],
            "last_lines": f_lines[-8:],
        },
        "anomalies": anomalies,
    }


def _parse_damage_dice(damage_dice: str) -> tuple[int, int, int]:
    """Parse une formule du type '2d6+3' ou '1d8' -> (count, sides, bonus)."""
    s = (damage_dice or "1d8").strip().lower().replace(" ", "")
    m = re.fullmatch(r"(\d*)d(\d+)([+-]\d+)?", s)
    if not m:
        raise ValueError(f"Format de des invalide: '{damage_dice}' (ex: '1d8', '2d6+2').")
    count = int(m.group(1)) if m.group(1) else 1
    sides = int(m.group(2))
    bonus = int(m.group(3)) if m.group(3) else 0
    if count < 1 or sides < 1:
        raise ValueError("Nombre et faces des des doivent etre >= 1.")
    return count, sides, bonus


def simulate_d20_exchange(
    attack_bonus: int,
    target_defense: int,
    damage_dice: str = "1d8",
    flat_bonus: int = 0,
    crit_min: int = 20,
    crit_mult: int = 2,
) -> dict[str, Any]:
    """Calcule exactement sur d20 hit/threat/crit/miss et le DPR attendu."""
    try:
        dice_count, dice_sides, dice_bonus = _parse_damage_dice(damage_dice)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    ab = int(attack_bonus)
    td = int(target_defense)
    fb = int(flat_bonus) + dice_bonus
    cmin = max(2, min(int(crit_min), 20))
    cmult = max(2, int(crit_mult))

    avg_base_dmg = dice_count * ((dice_sides + 1) / 2.0) + fb
    avg_crit_dmg = max(0.0, avg_base_dmg * cmult)
    avg_normal_dmg = max(0.0, avg_base_dmg)

    def _roll_hits(d: int) -> bool:
        if d == 1:
            return False
        if d == 20:
            return True
        return (d + ab) >= td

    hit_rolls = sum(1 for d in range(1, 21) if _roll_hits(d))
    p_hit = hit_rolls / 20.0
    p_miss = 1.0 - p_hit

    # Confirmation roll probability (same d20 check)
    p_confirm = p_hit

    threat_rolls = sum(1 for d in range(1, 21) if d >= cmin and _roll_hits(d))
    p_threat = threat_rolls / 20.0
    p_crit_confirmed = p_threat * p_confirm
    p_normal_hit = p_hit - p_crit_confirmed

    dpr = p_normal_hit * avg_normal_dmg + p_crit_confirmed * avg_crit_dmg

    return {
        "ok": True,
        "inputs": {
            "attack_bonus": ab,
            "target_defense": td,
            "damage_dice": damage_dice,
            "flat_bonus": int(flat_bonus),
            "crit_min": cmin,
            "crit_mult": cmult,
        },
        "probabilities": {
            "hit": round(p_hit, 4),
            "miss": round(p_miss, 4),
            "threat": round(p_threat, 4),
            "crit_confirmed": round(p_crit_confirmed, 4),
            "normal_hit": round(p_normal_hit, 4),
        },
        "damage": {
            "avg_normal_hit": round(avg_normal_dmg, 2),
            "avg_crit_hit": round(avg_crit_dmg, 2),
            "expected_dpr": round(dpr, 3),
        },
    }


def _kotor2_point_buy_cost(score: int) -> int:
    """Cout cumulatif d'un attribut KotOR 2 depuis 8 (8..14=1/pt, 15..16=2/pt, 17..18=3/pt)."""
    cost = 0
    for val in range(9, int(score) + 1):
        if val <= 14:
            cost += 1
        elif val <= 16:
            cost += 2
        else:
            cost += 3
    return cost


_CHARGEN_ARCHETYPES: dict[str, dict[str, Any]] = {
    "sentinel_balanced": {
        "class_fr": "Sentinelle Jedi",
        "class_en": "Jedi Sentinel",
        "gender": "Feminin",
        "attributes": {"STR": 12, "DEX": 14, "CON": 14, "INT": 14, "WIS": 14, "CHA": 10},
        "skills_priority": [
            "Informatique",
            "Reparation",
            "Securite",
            "Persuasion",
            "Vigilance",
            "Premiers secours",
            "Demolition",
        ],
        "skills_level1_targets": {
            "Informatique": 4,
            "Persuasion": 4,
            "Vigilance": 4,
            "Securite": 4,
            "Reparation": 2,
        },
        "starting_feat": "Duel",
        "rationale": (
            "Profil optimal pour playthrough autonome : Sentinelle obtient l'immunite "
            "peur/etourdissement/paralysie et suffisamment de points de competences "
            "(INT 14) pour ouvrir terminaux, portes et quetes sans blocage."
        ),
    },
    "guardian_melee": {
        "class_fr": "Gardien Jedi",
        "class_en": "Jedi Guardian",
        "gender": "Masculin",
        "attributes": {"STR": 16, "DEX": 12, "CON": 14, "INT": 12, "WIS": 12, "CHA": 10},
        "skills_priority": ["Persuasion", "Vigilance", "Premiers secours", "Reparation"],
        "skills_level1_targets": {"Persuasion": 4, "Vigilance": 4, "Premiers secours": 4},
        "starting_feat": "Combat a deux armes",
        "rationale": "Profil oriente survie et degats physiques directs en melee.",
    },
    "consular_force": {
        "class_fr": "Consulaire Jedi",
        "class_en": "Jedi Consular",
        "gender": "Feminin",
        "attributes": {"STR": 8, "DEX": 14, "CON": 14, "INT": 14, "WIS": 15, "CHA": 12},
        "skills_priority": ["Persuasion", "Informatique", "Reparation", "Vigilance", "Premiers secours"],
        "skills_level1_targets": {
            "Persuasion": 4,
            "Informatique": 4,
            "Vigilance": 4,
            "Premiers secours": 4,
            "Reparation": 2,
        },
        "starting_feat": "Robustesse",
        "rationale": "Profil oriente pouvoirs de Force et controle de foule.",
    },
}


def plan_character_creation_build(
    archetype: str = "sentinel_balanced",
    name: str = "Exile",
    ruleset: str = "auto",
    creation_mode: str = "Personnalise",
) -> dict[str, Any]:
    """Genere un plan complet de creation de personnage KotOR 2 (mode Personnalise 30 pts par defaut, ou Rapide)."""
    key = (archetype or "sentinel_balanced").strip().lower()
    if key not in _CHARGEN_ARCHETYPES:
        key = "sentinel_balanced"
    preset = _CHARGEN_ARCHETYPES[key]

    detected = detect_active_ruleset() if ruleset == "auto" else {"ruleset": ruleset}
    active_ruleset = str(detected.get("ruleset", "unknown"))
    attrs = dict(preset["attributes"])
    point_buy_total = sum(_kotor2_point_buy_cost(v) for v in attrs.values())

    safe_name = "".join(ch for ch in str(name or "Exile") if ch.isalnum() or ch in (" ", "-")).strip()[:18] or "Exile"
    mode_norm = "Personnalise" if str(creation_mode or "").strip().lower().startswith("personnal") else "Rapide"

    starting_feat = str(preset["starting_feat"])
    if active_ruleset == "D20_Overhaul":
        starting_feat = {
            "Duel": "Duel I",
            "Combat a deux armes": "Ambidextrie I",
        }.get(starting_feat, starting_feat)

    classes_info = query_game_2da("classes", search="jedi", limit=10)
    return {
        "ok": point_buy_total == 30,
        "archetype": key,
        "ruleset": active_ruleset,
        "name": safe_name,
        "gender": preset["gender"],
        "class_fr": preset["class_fr"],
        "class_en": preset["class_en"],
        "creation_mode": mode_norm,
        "attributes": attrs,
        "point_buy_total": point_buy_total,
        "point_buy_expected": 30,
        "skills_priority": list(preset["skills_priority"]),
        "skills_level1_targets": dict(preset.get("skills_level1_targets") or {}),
        "starting_feat": starting_feat,
        "skip_prologue": False,
        "rationale": preset["rationale"],
        "classes_2da_matches": classes_info.get("total_matches", 0) if classes_info.get("ok") else 0,
    }


_LEVELUP_PRIORITY_ATTRIBUTE: dict[str, str] = {
    "sentinel_balanced": "INT",
    "guardian_melee": "STR",
    "consular_force": "WIS",
}

_LEVELUP_FEATS: dict[str, list[str]] = {
    "sentinel_balanced": ["Duel", "Robustesse", "Finesse", "Combat a deux armes"],
    "guardian_melee": ["Combat a deux armes", "Robustesse", "Duel", "Finesse"],
    "consular_force": ["Robustesse", "Finesse", "Duel", "Combat a deux armes"],
}

_LEVELUP_POWERS: dict[str, list[str]] = {
    "sentinel_balanced": ["Soin", "Vitesse de la Force", "Armure de Force", "Eclair de Force", "Onde de Force"],
    "guardian_melee": ["Vitesse de la Force", "Soin", "Armure de Force", "Onde de Force", "Eclair de Force"],
    "consular_force": ["Eclair de Force", "Onde de Force", "Soin", "Vitesse de la Force", "Armure de Force"],
}


def plan_levelup_choices(
    archetype: str = "sentinel_balanced",
    current_level: int = 2,
    ruleset: str = "auto",
) -> dict[str, Any]:
    """Genere un plan deterministe de montee de niveau KotOR 2 selon l'archetype et le niveau."""
    key = (archetype or "sentinel_balanced").strip().lower()
    if key not in _CHARGEN_ARCHETYPES:
        key = "sentinel_balanced"
    preset = _CHARGEN_ARCHETYPES[key]
    level = max(1, int(current_level))
    detected = detect_active_ruleset() if ruleset == "auto" else {"ruleset": ruleset}
    active_ruleset = str(detected.get("ruleset", "unknown"))

    attribute_point_due = (level % 4 == 0)
    priority_attribute = _LEVELUP_PRIORITY_ATTRIBUTE[key]
    feats_priority = list(_LEVELUP_FEATS[key])
    if active_ruleset == "D20_Overhaul":
        d20_map = {"Duel": "Duel I", "Combat a deux armes": "Ambidextrie I"}
        feats_priority = [d20_map.get(f, f) for f in feats_priority if f != "Finesse"]

    return {
        "ok": True,
        "archetype": key,
        "ruleset": active_ruleset,
        "current_level": level,
        "class_fr": preset["class_fr"],
        "class_en": preset["class_en"],
        "attribute_point_due": attribute_point_due,
        "priority_attribute": priority_attribute,
        "skills_priority": list(preset["skills_priority"]),
        "feats_priority": feats_priority,
        "powers_priority": list(_LEVELUP_POWERS[key]),
    }


TOOLS_REGISTRY: dict[str, dict[str, Any]] = {
    "detect_active_ruleset": {
        "fn": detect_active_ruleset,
        "doc": "Detecte si D20_Overhaul, TSLRCM ou Vanilla est actif via Override/.",
        "args": {},
    },
    "query_game_2da": {
        "fn": query_game_2da,
        "doc": "Interroge une table .2da (Override prioritaire sur BIF) avec resolution FR via dialog.tlk.",
        "args": {
            "table_name": "str (ex: 'feat', 'spells', 'baseitems')",
            "search": "str optionnel (insensible a la casse)",
            "columns": "list[str] optionnel",
            "limit": "int (defaut 20)",
        },
    },
    "analyze_combat_and_feedback_logs": {
        "fn": analyze_combat_and_feedback_logs,
        "doc": "Analyse combat_log.txt et feedback_log.txt (cp1252) et signale les anomalies.",
        "args": {"tail_lines": "int (defaut 60)"},
    },
    "simulate_d20_exchange": {
        "fn": simulate_d20_exchange,
        "doc": "Calcule exactement sur d20 hit/threat/crit/miss et le DPR attendu.",
        "args": {
            "attack_bonus": "int",
            "target_defense": "int",
            "damage_dice": "str (defaut '1d8')",
            "flat_bonus": "int (defaut 0)",
            "crit_min": "int (defaut 20)",
            "crit_mult": "int (defaut 2)",
        },
    },
    "plan_character_creation_build": {
        "fn": plan_character_creation_build,
        "doc": "Genere un plan de creation de personnage KotOR 2 (classe, 30 pts d'attributs, competences, don, nom).",
        "args": {
            "archetype": "str ('sentinel_balanced' | 'guardian_melee' | 'consular_force')",
            "name": "str (defaut 'Exile')",
            "ruleset": "str (defaut 'auto')",
        },
    },
    "plan_levelup_choices": {
        "fn": plan_levelup_choices,
        "doc": "Genere un plan de montee de niveau KotOR 2 (point d'attribut %4, attribut prioritaire, competences, dons, pouvoirs).",
        "args": {
            "archetype": "str ('sentinel_balanced' | 'guardian_melee' | 'consular_force')",
            "current_level": "int (defaut 2)",
            "ruleset": "str (defaut 'auto')",
        },
    },
}


def _main() -> None:
    parser = argparse.ArgumentParser(description="Outils du specialiste Regles-Jeu")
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
