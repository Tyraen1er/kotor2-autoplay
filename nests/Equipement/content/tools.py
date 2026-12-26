"""Outils du specialiste Equipement pour KotOR 2 Autoplay."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_KOTOR2_DIR = Path(r"D:\SteamLibrary\steamapps\common\Knights of the Old Republic II")
DEFAULT_CLOUDSAVES_DIR = DEFAULT_KOTOR2_DIR / "cloudsaves" / "50430446"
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


def _get_saves_dir() -> Path:
    try:
        from core.paths import CLOUDSAVES_DIR  # type: ignore[import-not-found]

        return Path(CLOUDSAVES_DIR)
    except Exception:
        return DEFAULT_CLOUDSAVES_DIR


try:
    from core.kotor_io import EQUIP_SLOTS_1024
except Exception:
    EQUIP_SLOTS_1024 = {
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

_SAVE_ALIASES = {
    "avant-combat": "000007 - Game6",
    "game6": "000007 - Game6",
    "etabli": "000008 - Game7",
    "game7": "000008 - Game7",
    "quicksave": "000000 - QUICKSAVE",
    "autosave": "000001 - AUTOSAVE",
    "test_auto": "000099 - TEST_AUTO",
}

_SLOT_BITMASK_NAMES = {
    0x0001: "head",
    0x0002: "armor",
    0x0008: "gloves",
    0x0010: "main_hand",
    0x0020: "off_hand",
    0x0080: "left_arm",
    0x0100: "right_arm",
    0x0200: "implant",
    0x0400: "belt",
}

_tlk_cache: dict[str, Any] = {}
_baseitems_cache: dict[str, dict[int, dict[str, Any]]] = {}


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


def _resolve_strref(idx: int | str | None, tlk: Any | None) -> str:
    if tlk is None or idx is None:
        return ""
    if isinstance(idx, str):
        s = idx.strip()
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


def _resolve_locstring(loc: Any, tlk: Any | None) -> str:
    if loc is None:
        return ""
    sr = getattr(loc, "stringref", -1)
    if isinstance(sr, int) and sr >= 0:
        txt = _resolve_strref(sr, tlk)
        if txt:
            return txt
    try:
        for _lang, txt in loc:
            if txt:
                return str(txt).strip()
    except Exception:
        pass
    return ""


def _load_baseitems(kotor_dir: Path, tlk: Any | None = None) -> dict[int, dict[str, Any]]:
    try:
        from core.kotor_io import get_cached_baseitems

        return get_cached_baseitems(kotor_dir)
    except Exception:
        pass
    key = str(kotor_dir)
    if key in _baseitems_cache:
        return _baseitems_cache[key]
    _ensure_pykotor_path()
    from pykotor.extract.installation import Installation
    from pykotor.resource.formats.twoda import read_2da
    from pykotor.resource.type import ResourceType

    table = None
    override_dir = kotor_dir / "Override"
    if override_dir.exists():
        for p in override_dir.iterdir():
            if p.is_file() and p.name.lower() == "baseitems.2da":
                table = read_2da(p)
                break
    if table is None:
        inst = Installation(kotor_dir)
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
            name_str = _resolve_strref(_get(row, "name"), tlk) or label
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

    _baseitems_cache[key] = mapping
    return mapping


def _resolve_save_dir(save_name: str, module_hint: str = "") -> Path | None:
    try:
        from core.kotor_io import resolve_kotor_save_dir

        return resolve_kotor_save_dir(save_name, cloudsaves_dir=_get_saves_dir(), module_hint=module_hint)
    except Exception:
        pass
    saves_dir = _get_saves_dir()
    if not saves_dir.exists():
        return None
    key = (save_name or "latest").strip().lower()
    if key == "latest":
        candidates = [d for d in saves_dir.iterdir() if d.is_dir() and (d / "SAVEGAME.sav").exists()]
        if not candidates:
            return None
        return max(candidates, key=lambda d: (d / "SAVEGAME.sav").stat().st_mtime)

    alias = _SAVE_ALIASES.get(key)
    if alias:
        p = saves_dir / alias
        if p.exists():
            return p

    # Direct match or case-insensitive substring match
    direct = saves_dir / save_name
    if direct.exists() and (direct / "SAVEGAME.sav").exists():
        return direct
    for d in saves_dir.iterdir():
        if d.is_dir() and key in d.name.lower() and (d / "SAVEGAME.sav").exists():
            return d
    return None


def _parse_int(val: str, default: int = 0) -> int:
    try:
        return int(float(val))
    except Exception:
        return default


def _extract_properties(item_struct: Any) -> list[dict[str, int]]:
    props: list[dict[str, int]] = []
    plist = item_struct.get_list("PropertiesList") if item_struct.exists("PropertiesList") else None
    if not plist:
        return props
    for ps in plist:
        prop_id = ps.get_uint16("PropertyName") if ps.exists("PropertyName") else -1
        subtype = ps.get_uint16("Subtype") if ps.exists("Subtype") else 0
        cost_val = ps.get_uint16("CostValue") if ps.exists("CostValue") else 0
        param1_val = ps.get_uint8("Param1Value") if ps.exists("Param1Value") else 0
        props.append(
            {
                "property_name": int(prop_id),
                "subtype": int(subtype),
                "cost_value": int(cost_val),
                "param1_value": int(param1_val),
            }
        )
    return props


def _classify_slot(base_info: dict[str, Any], tag: str, name: str) -> str:
    tag_l = tag.lower()
    name_l = name.lower()
    label_l = str(base_info.get("label") or "").lower()
    slots_hex = str(base_info.get("equipable_slots") or "")

    # Consumables first
    if any(k in tag_l for k in ("g_i_medeq", "g_i_cmbtshot", "g_i_drdrepeq", "g_i_trapkit", "medpac", "stim", "grenade", "g_w_fraggren", "g_w_stungren", "g_w_iongren", "g_w_thermdet", "g_w_adhgren", "g_w_cryogren", "g_w_poisongren", "g_w_sonicgren")):
        return "consumable"
    if any(k in name_l for k in ("médipac", "medipac", "medpac", "stimulant", "grenade", "détonateur", "detonateur", "trousse")):
        return "consumable"
    if any(k in label_l for k in ("medpac", "grenade", "repairkit", "stim", "spike")):
        return "consumable"

    slot_mask = 0
    if slots_hex:
        try:
            slot_mask = int(slots_hex, 16) if slots_hex.lower().startswith("0x") else int(slots_hex)
        except Exception:
            slot_mask = 0

    if slot_mask & 0x0002:
        return "armor"
    if slot_mask & 0x0001:
        return "head"
    if slot_mask & 0x0008:
        return "gloves"
    if slot_mask & 0x0200:
        return "implant"
    if slot_mask & 0x0400:
        return "belt"
    if (slot_mask & 0x0080) or (slot_mask & 0x0100):
        return "armband"
    if slot_mask & 0x0010:
        return "weapon"
    if slot_mask & 0x0020:
        return "off_hand"

    if any(k in tag_l for k in ("a_robe", "a_light", "a_medium", "a_heavy", "g_a_")):
        return "armor"
    if any(k in tag_l for k in ("w_lghtsbr", "w_vbr", "w_melee", "w_blstr", "g_w_")):
        return "weapon"
    if "shield" in label_l or "shield" in tag_l or "bouclier" in name_l:
        return "armband"
    if "mask" in tag_l or "visor" in tag_l or "head" in tag_l:
        return "head"
    if "glove" in tag_l or "gauntlet" in tag_l:
        return "gloves"
    if "belt" in tag_l:
        return "belt"
    if "implant" in tag_l:
        return "implant"
    return "misc"


def _parse_item_struct(
    st: Any,
    baseitems: dict[int, dict[str, Any]],
    tlk: Any | None,
    uti_fallback: dict[str, Any] | None = None,
    is_equipped: bool = False,
) -> dict[str, Any]:
    tag = str(st.get_string("Tag") if st.exists("Tag") else "")
    resref = ""
    for k in ("EquippedRes", "InventoryRes", "TemplateResRef"):
        if st.exists(k):
            val = str(st.get_resref(k) or "").strip()
            if val:
                resref = val
                break

    src = st
    if not st.exists("BaseItem") and uti_fallback is not None:
        src = uti_fallback

    base_id = int(src.get_int32("BaseItem")) if src.exists("BaseItem") else -1
    base_info = baseitems.get(base_id, {})
    try:
        from core.kotor_io import resolve_locstring as _fast_locstring

        name = _fast_locstring(src.get_locstring("LocalizedName") if src.exists("LocalizedName") else None, _get_kotor2_dir())
        desc = _fast_locstring(src.get_locstring("DescIdentified") if src.exists("DescIdentified") else None, _get_kotor2_dir())
    except Exception:
        name = _resolve_locstring(src.get_locstring("LocalizedName") if src.exists("LocalizedName") else None, tlk)
        desc = _resolve_locstring(src.get_locstring("DescIdentified") if src.exists("DescIdentified") else None, tlk)
    if not name:
        name = base_info.get("name") or tag or resref or f"item_{base_id}"
    stack = int(st.get_uint16("StackSize")) if st.exists("StackSize") else 1
    cost = int(src.get_uint32("Cost")) if src.exists("Cost") else 0
    upgrade_level = int(src.get_uint8("UpgradeLevel")) if src.exists("UpgradeLevel") else 0
    props = _extract_properties(src)

    slot_cat = _classify_slot(base_info, tag or resref, name)
    equipped_slot = _SLOT_BITMASK_NAMES.get(getattr(st, "struct_id", 0), "") if is_equipped else ""

    item_obj: dict[str, Any] = {
        "name": name,
        "tag": tag,
        "resref": resref,
        "base_item": base_id,
        "base_label": base_info.get("label", ""),
        "slot_category": slot_cat,
        "stack_size": stack,
        "cost": cost,
        "upgrade_level": upgrade_level,
        "properties_count": len(props),
        "properties": props[:10],
    }
    if equipped_slot:
        item_obj["equipped_slot"] = equipped_slot
    if desc:
        item_obj["description"] = desc[:200]
    if base_info.get("ranged"):
        item_obj["ranged"] = base_info.get("ranged") == "1"
    if base_info.get("num_dice") and base_info.get("die_to_roll"):
        item_obj["base_damage"] = f"{base_info['num_dice']}d{base_info['die_to_roll']}"
    if base_info.get("crit_threat"):
        item_obj["crit_threat"] = base_info["crit_threat"]
    if base_info.get("crit_hit_mult"):
        item_obj["crit_mult"] = base_info["crit_hit_mult"]
    if base_info.get("base_ac") and slot_cat == "armor":
        item_obj["base_ac"] = _parse_int(base_info["base_ac"], 0)
    if base_info.get("dex_bonus") and slot_cat == "armor":
        item_obj["max_dex"] = _parse_int(base_info["dex_bonus"], 99)
    return item_obj


def inspect_save_equipment_and_inventory(save_name: str = "latest", module_hint: str = "") -> dict[str, Any]:
    """Ouvre SAVEGAME.sav en lecture seule et retourne les stats PJ, Equip_ItemList et le sac a dos."""
    _ensure_pykotor_path()
    try:
        from pykotor.resource.formats.erf import read_erf
        from pykotor.resource.formats.gff import read_gff
        from pykotor.resource.type import ResourceType
    except Exception as exc:
        return {"ok": False, "error": f"Import pykotor impossible: {exc}"}

    save_dir = _resolve_save_dir(save_name, module_hint=module_hint)
    if save_dir is None:
        return {"ok": False, "error": f"Sauvegarde introuvable pour '{save_name}'."}

    sav_path = save_dir / "SAVEGAME.sav"
    if not sav_path.exists():
        return {"ok": False, "error": f"SAVEGAME.sav absent dans {save_dir}"}

    kotor_dir = _get_kotor2_dir()
    baseitems = _load_baseitems(kotor_dir)
    tlk = None if baseitems else _load_tlk(kotor_dir)

    save_meta: dict[str, Any] = {"folder": save_dir.name, "save_name_requested": save_name}
    last_module = ""
    savenfo_path = save_dir / "savenfo.res"
    if savenfo_path.exists():
        try:
            snfo = read_gff(savenfo_path)
            save_meta["save_game_name"] = snfo.root.get_string("SAVEGAMENAME") if snfo.root.exists("SAVEGAMENAME") else ""
            save_meta["area_name"] = snfo.root.get_string("AREANAME") if snfo.root.exists("AREANAME") else ""
            save_meta["pc_name"] = snfo.root.get_string("PCNAME") if snfo.root.exists("PCNAME") else ""
            last_module = snfo.root.get_string("LASTMODULE") if snfo.root.exists("LASTMODULE") else ""
            save_meta["last_module"] = last_module
        except Exception:
            pass

    erf = read_erf(sav_path)

    # Index any standalone UTI inside SAVEGAME.sav
    uti_map: dict[str, Any] = {}
    for res in erf:
        if res.restype == ResourceType.UTI:
            try:
                uti_map[str(res.resref).lower()] = read_gff(res.data).root
            except Exception:
                continue

    # Locate PC struct: prefer LASTMODULE.sav -> module.ifo -> Mod_PlayerList[0]
    pc_struct = None
    pc_source = "missing"
    nested_savs = [res for res in erf if res.restype == ResourceType.SAV]
    ordered_savs = sorted(
        nested_savs,
        key=lambda r: (0 if last_module and str(r.resref).lower() == last_module.lower() else 1, str(r.resref).lower()),
    )
    for ns in ordered_savs:
        try:
            nerf = read_erf(ns.data)
            ifo_res = next((x for x in nerf if x.restype == ResourceType.IFO), None)
            if ifo_res is None:
                continue
            ig = read_gff(ifo_res.data)
            pl = ig.root.get_list("Mod_PlayerList") if ig.root.exists("Mod_PlayerList") else None
            if pl and len(pl) > 0:
                pc_struct = pl[0]
                pc_source = f"{ns.resref}.sav/module.ifo"
                break
        except Exception:
            continue

    if pc_struct is None:
        pc_res = next((r for r in erf if str(r.resref).lower() == "pc" and r.restype == ResourceType.UTC), None)
        if pc_res is not None:
            pc_struct = read_gff(pc_res.data).root
            pc_source = "pc.utc"

    pc_stats: dict[str, Any] = {"source": pc_source}
    equipped_items: list[dict[str, Any]] = []
    if pc_struct is not None:
        attrs = {}
        for k in ("Str", "Dex", "Con", "Int", "Wis", "Cha"):
            if pc_struct.exists(k):
                attrs[k] = int(pc_struct.get_uint8(k))
        pc_stats["attributes"] = attrs
        pc_stats["dex_modifier"] = (attrs.get("Dex", 10) - 10) // 2
        pc_stats["hp_current"] = int(pc_struct.get_int16("CurrentHitPoints")) if pc_struct.exists("CurrentHitPoints") else None
        pc_stats["hp_max"] = int(pc_struct.get_int16("MaxHitPoints")) if pc_struct.exists("MaxHitPoints") else None
        pc_stats["fp_current"] = int(pc_struct.get_int16("CurrentForce")) if pc_struct.exists("CurrentForce") else None
        pc_stats["fp_max"] = int(pc_struct.get_int16("MaxForce")) if pc_struct.exists("MaxForce") else None
        cl = pc_struct.get_list("ClassList") if pc_struct.exists("ClassList") else None
        classes = []
        total_level = 0
        if cl:
            for c in cl:
                cid = int(c.get_int32("Class")) if c.exists("Class") else -1
                clvl = int(c.get_int16("ClassLevel")) if c.exists("ClassLevel") else 0
                classes.append({"class_id": cid, "level": clvl})
                total_level += clvl
        pc_stats["classes"] = classes
        pc_stats["total_level"] = total_level

        eq_list = pc_struct.get_list("Equip_ItemList") if pc_struct.exists("Equip_ItemList") else None
        if eq_list:
            for eq in eq_list:
                key = str(eq.get_resref("EquippedRes") if eq.exists("EquippedRes") else eq.get_string("Tag") if eq.exists("Tag") else "").lower()
                equipped_items.append(_parse_item_struct(eq, baseitems, tlk, uti_map.get(key), is_equipped=True))
            pc_stats["equipped_source"] = pc_source

    if not equipped_items:
        pc_res = next((r for r in erf if str(r.resref).lower() == "pc" and r.restype == ResourceType.UTC), None)
        if pc_res is not None:
            pc_utc = read_gff(pc_res.data).root
            eq_list_utc = pc_utc.get_list("Equip_ItemList") if pc_utc.exists("Equip_ItemList") else None
            if eq_list_utc:
                for eq in eq_list_utc:
                    key = str(eq.get_resref("EquippedRes") if eq.exists("EquippedRes") else eq.get_string("Tag") if eq.exists("Tag") else "").lower()
                    equipped_items.append(_parse_item_struct(eq, baseitems, tlk, uti_map.get(key), is_equipped=True))
                pc_stats["equipped_source"] = "pc.utc (fallback)"

    inventory_items: list[dict[str, Any]] = []
    inv_res = next((r for r in erf if str(r.resref).lower() == "inventory"), None)
    if inv_res is not None:
        ig = read_gff(inv_res.data)
        ilist = ig.root.get_list("ItemList") if ig.root.exists("ItemList") else None
        if ilist:
            for it in ilist:
                key = str(it.get_resref("InventoryRes") if it.exists("InventoryRes") else it.get_string("Tag") if it.exists("Tag") else "").lower()
                inventory_items.append(_parse_item_struct(it, baseitems, tlk, uti_map.get(key), is_equipped=False))

    return {
        "ok": True,
        "save": save_meta,
        "pc": pc_stats,
        "equipped_count": len(equipped_items),
        "equipped": equipped_items,
        "inventory_count": len(inventory_items),
        "inventory": inventory_items,
    }


def _avg_dice(dice_str: str) -> float:
    if not dice_str or "d" not in dice_str.lower():
        return 0.0
    try:
        cnt, sides = dice_str.lower().split("d", 1)
        return int(cnt) * (int(sides) + 1) / 2.0
    except Exception:
        return 0.0


def _score_item(
    item: dict[str, Any],
    style: str,
    incoming_damage: str,
    dex_mod: int,
) -> tuple[float, str]:
    cat = item.get("slot_category", "misc")
    name_l = str(item.get("name", "")).lower()
    desc_l = str(item.get("description", "")).lower()
    tag_l = str(item.get("tag", "")).lower()
    props_cnt = int(item.get("properties_count", 0))
    upg = int(item.get("upgrade_level", 0))
    cost = int(item.get("cost", 0))

    score = 0.0
    reasons: list[str] = []

    if cat == "armor":
        base_ac = int(item.get("base_ac", 0))
        max_dex = int(item.get("max_dex", 99))
        eff_ac = base_ac + min(dex_mod, max_dex)
        score += eff_ac * 4.0
        reasons.append(f"CA effective={eff_ac} (base {base_ac} + min(DEX {dex_mod}, cap {max_dex}))")
        if "robe" in tag_l or "robe" in name_l:
            if style == "force":
                score += 12.0
                reasons.append("robe favorable aux pouvoirs de Force")
            else:
                score += 4.0
        if upg > 0:
            score += upg * 2.5
            reasons.append(f"upgrade lvl {upg}")
        score += props_cnt * 1.5
        if incoming_damage == "energy" and any(k in desc_l for k in ("énergie", "energie", "energy", "résist", "resist")):
            score += 6.0
            reasons.append("mention resistance energie")
        elif incoming_damage == "physical" and any(k in desc_l for k in ("tranchant", "perforant", "contondant", "physique")):
            score += 6.0
            reasons.append("mention resistance physique")
    elif cat == "weapon":
        is_ranged = bool(item.get("ranged", False))
        avg_d = _avg_dice(str(item.get("base_damage", "")))
        score += avg_d * 3.0
        if avg_d > 0:
            reasons.append(f"degats moyens base={avg_d:.1f}")
        if style == "ranged" and is_ranged:
            score += 12.0
            reasons.append("arme a distance adaptee au style ranged")
        elif style == "melee" and not is_ranged:
            score += 12.0
            reasons.append("arme melee adaptee au style melee")
        elif style == "force" and ("sabre" in name_l or "lightsaber" in tag_l or "lghtsbr" in tag_l):
            score += 14.0
            reasons.append("sabre laser synergy Force")
        if upg > 0:
            score += upg * 3.0
            reasons.append(f"upgrade lvl {upg}")
        score += props_cnt * 2.0
    elif cat in ("head", "gloves", "belt", "implant", "armband"):
        score += props_cnt * 4.0 + upg * 3.0 + min(cost / 250.0, 10.0)
        if props_cnt:
            reasons.append(f"{props_cnt} proprietes")
        if incoming_damage in ("energy", "ion", "sonic") and any(k in desc_l or k in name_l for k in ("bouclier", "shield", "énergie", "energie")):
            score += 8.0
            reasons.append(f"protection contre {incoming_damage}")
    elif cat == "consumable":
        score += min(int(item.get("stack_size", 1)) * 1.5, 10.0) + min(cost / 80.0, 10.0)
        if any(k in name_l for k in ("médipac", "medipac", "medpac")):
            reasons.append("soin d'urgence")
        elif "stim" in name_l:
            reasons.append("buff temporaire")
        elif "grenade" in name_l or "détonateur" in name_l:
            reasons.append("degats/controle de zone")
    else:
        score += props_cnt * 1.0 + min(cost / 500.0, 5.0)

    if props_cnt and cat not in ("head", "gloves", "belt", "implant", "armband"):
        reasons.append(f"{props_cnt} proprietes")
    if item.get("equipped_slot"):
        reasons.append(f"deja equipe ({item['equipped_slot']})")

    return round(score, 2), "; ".join(reasons) if reasons else "valeur standard"


def recommend_loadout(
    combat_style: str = "melee",
    incoming_damage: str = "energy",
    save_name: str = "latest",
    module_hint: str = "",
) -> dict[str, Any]:
    """Classe de facon deterministe les meilleures options equipees/en sac avec justification."""
    data = inspect_save_equipment_and_inventory(save_name=save_name, module_hint=module_hint)
    if not data.get("ok"):
        return data

    style = (combat_style or "melee").strip().lower()
    dmg = (incoming_damage or "energy").strip().lower()
    dex_mod = int(data["pc"].get("dex_modifier", 0))

    pool: list[dict[str, Any]] = []
    for it in data.get("equipped", []):
        entry = dict(it)
        entry["origin"] = "equipped"
        pool.append(entry)
    for it in data.get("inventory", []):
        entry = dict(it)
        entry["origin"] = "inventory"
        pool.append(entry)

    buckets: dict[str, list[dict[str, Any]]] = {
        "weapon": [],
        "armor": [],
        "armband": [],
        "gloves": [],
        "belt": [],
        "implant": [],
        "head": [],
        "consumable": [],
    }

    for it in pool:
        cat = it.get("slot_category", "misc")
        if cat == "off_hand":
            cat = "weapon"
        if cat not in buckets:
            continue
        score, why = _score_item(it, style, dmg, dex_mod)
        buckets[cat].append(
            {
                "name": it["name"],
                "tag": it.get("tag", ""),
                "origin": it["origin"],
                "equipped_slot": it.get("equipped_slot", ""),
                "stack_size": it.get("stack_size", 1),
                "score": score,
                "reason": why,
            }
        )

    recommendations: dict[str, list[dict[str, Any]]] = {}
    for cat, lst in buckets.items():
        lst.sort(key=lambda x: (-x["score"], x["name"]))
        recommendations[cat] = lst[:5]

    return {
        "ok": True,
        "save": data["save"],
        "combat_style": style,
        "incoming_damage": dmg,
        "pc_dex_modifier": dex_mod,
        "recommendations": recommendations,
    }


def build_equip_macro_plan(slot: str, item_name: str) -> dict[str, Any]:
    """Retourne la sequence d'actions calibree 1024x768 (touche U, EQUIP_SLOTS_1024, heartbeat 6,8 s)."""
    slot_key = (slot or "").strip().lower()
    if slot_key not in EQUIP_SLOTS_1024:
        return {
            "ok": False,
            "error": f"Emplacement inconnu '{slot}'. Valides: {sorted(EQUIP_SLOTS_1024.keys())}",
        }
    x, y = EQUIP_SLOTS_1024[slot_key]
    return {
        "ok": True,
        "resolution": "1024x768",
        "slot": slot_key,
        "item_name": item_name,
        "slot_coords": {"x": x, "y": y},
        "macro_hint": {"action": "macro", "args": {"name": "equip_slot", "slot": slot_key, "row": 2}},
        "steps": [
            {"action": "press", "args": {"key": "u"}, "note": "Ouvrir l'ecran Equipement"},
            {"action": "wait", "args": {"seconds": 0.6}, "note": "Laisser l'interface s'afficher"},
            {"action": "click", "args": {"x": x, "y": y}, "note": f"Selectionner le slot '{slot_key}' (droite)"},
            {"action": "wait", "args": {"seconds": 0.4}, "note": "Rafraichir la liste des objets compatibles (gauche x=280)"},
            {"action": "select_item_by_name", "item_name": item_name, "list_x": 280, "ok_coords": [312, 678], "note": "Cliquer l'objet dans la liste a gauche (x=280, y=235..405) puis OK (312, 678)"},
            {"action": "press", "args": {"key": "esc"}, "note": "Fermer l'ecran Equipement"},
            {"action": "wait_heartbeat", "seconds": 6.8, "note": "Attendre le cycle heartbeat Odyssey (6,8 s) pour recalcul CA/effets"},
        ],
        "warning": "Le moteur Odyssey actualise completement les effets d'equipement toutes les 6,8 s (heartbeat).",
    }


TOOLS_REGISTRY: dict[str, dict[str, Any]] = {
    "inspect_save_equipment_and_inventory": {
        "fn": inspect_save_equipment_and_inventory,
        "doc": "Lit SAVEGAME.sav en lecture seule: stats PJ, Equip_ItemList et inventory.res (ItemList).",
        "args": {"save_name": "str ('avant-combat', 'etabli', 'quicksave', 'autosave', 'test_auto', 'latest')"},
    },
    "recommend_loadout": {
        "fn": recommend_loadout,
        "doc": "Classe de facon deterministe les meilleurs equipements et consommables selon le style et degats entrants.",
        "args": {
            "combat_style": "str ('melee', 'ranged', 'force')",
            "incoming_damage": "str ('energy', 'physical', 'ion', 'sonic')",
            "save_name": "str (defaut 'avant-combat')",
        },
    },
    "build_equip_macro_plan": {
        "fn": build_equip_macro_plan,
        "doc": "Genere le plan d'actions 1024x768 (touche U, EQUIP_SLOTS_1024, avertissement heartbeat 6,8 s).",
        "args": {"slot": "str (nom du slot)", "item_name": "str (nom de l'objet)"},
    },
}


def _main() -> None:
    parser = argparse.ArgumentParser(description="Outils du specialiste Equipement")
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
