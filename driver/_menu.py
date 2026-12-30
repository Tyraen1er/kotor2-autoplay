"""Relevés menu_state.txt v1 du producteur D20. Le HUD possède sa propre horloge de publication."""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path

# Le producteur échantillonne au mieux toutes les 200 ms, parfois seulement à la transition.
MENU_MAX_AGE_S = 1.0
MENU_CAPACITY = 4096
_SIMPLE = {
    "maincg_p", "leveluppnl_p", "ftchrgen_p", "pwrlvlup_p", "mainmenu_p", "loadscreen_p",
    "saveload_p", "character_p", "journal_p", "messages_p", "map_p", "galaxymap_p",
    "inventory_p", "equip_p", "store_p", "optionsingame_p", "areatrans_p", "pause_p",
    "dialog_p", "computer_p",
}
# Le préfixe des boutons +/- diffère parfois de l'identifiant natif de la ligne.
_ROWS = {
    "abchrgen_p": {name: name.upper() for name in ("str", "dex", "con", "wis", "int", "cha")},
    "skchrgen_p": {"computer_use": "COM", "demolitions": "DEM", "stealth": "STE",
                   "awareness": "AWA", "persuade": "PER", "repair": "REP",
                   "security": "SEC", "treat_injury": "TRE"},
}


def _uint(text: str, limit: int = 0xFFFFFFFF) -> int:
    if not re.fullmatch(r"[0-9]{1,10}", text) or int(text) > limit:
        raise ValueError("entier hors limites")
    return int(text)


def _panel(fields: dict[str, str]) -> dict:
    """Consommer uniquement les champs du panneau courant, sans fusion avec le précédent."""
    screen = fields.pop("menu_screen")
    menu = {"screen_id": screen}

    def label(key: str, limit: int) -> str:
        value = fields.pop(key)
        if len(value) > limit:
            raise ValueError("texte hors limites")
        return " ".join(value.split())

    def enabled(tag: str) -> bool:
        return {"1": True, "0": False}[fields.pop(f"control_{tag}_enabled")]

    def buttons(*tags: str) -> dict:
        return {tag: {"enabled": enabled(tag), "label": label(f"control_{tag}_label", 40)}
                for tag in tags}

    if screen == "message_box":
        menu["alert_text"] = label("menu_alert_text", 512)
        menu["buttons"] = buttons("BTN_OK", "BTN_CANCEL")
    elif screen == "container_p":
        if "menu_object_id" in fields:
            oid = _uint(fields.pop("menu_object_id"))
            if oid in (0, 0x7F000000):
                raise ValueError("objet absent")
            menu["object_id"] = str(oid)
    elif screen in _ROWS:
        menu["title"] = label("menu_title", 64)
        menu["points"] = _uint(fields.pop("menu_points"), 0x7FFFFFFF)
        menu["buttons"] = buttons("BTN_ACCEPT", "BTN_BACK", "BTN_RECOMMENDED")
        expected = _ROWS[screen]
        if _uint(fields.pop("menu_row_count")) != len(expected):
            raise ValueError("liste incomplète")
        rows = []
        for i in range(1, len(expected) + 1):
            prefix = f"menu_row_{i}_"
            name = fields.pop(prefix + "id")
            tag = expected[name]
            value = _uint(fields.pop(prefix + "value"), 0x7FFFFFFF)
            low = _uint(fields.pop(prefix + "min"), 0x7FFFFFFF)
            high = None
            if screen == "skchrgen_p" or prefix + "max" in fields:
                high = _uint(fields.pop(prefix + "max"), 0x7FFFFFFF)
            if value < low or (high is not None and value > high):
                raise ValueError("valeur incompatible avec les bornes")
            rows.append({"id": name, "label": label(prefix + "label", 64), "value": value,
                         "min": low, "max": high, "select": enabled(name.upper() + "_POINTS_BTN"),
                         "plus": enabled(tag + "_PLUS_BTN"), "minus": enabled(tag + "_MINUS_BTN")})
        menu["rows"] = rows
        # Le focus est en base zéro, les champs menu_row_N en base un.
        if "menu_focus_index" in fields:
            menu["focus"] = rows[_uint(fields.pop("menu_focus_index"), len(rows) - 1)]["id"]
    elif screen not in _SIMPLE:
        return {}
    if fields:
        raise ValueError("champs étrangers au panneau")
    return menu


def parse_menu(raw: bytes) -> tuple[int, dict] | None:
    """None indique une écriture incohérente. Un panneau inconnu ne fournit aucun indice."""
    if not raw or len(raw) > MENU_CAPACITY or not raw.endswith(b"\r\n") or b"\0" in raw:
        return None
    try:
        lines = raw[:-2].decode("cp1252").split("\r\n")
        if not lines[0].startswith("tick=") or not lines[-1].startswith("snapshot_tick="):
            return None
        fields = {}
        for line in lines:
            key, sep, value = line.partition("=")
            if not sep or not key or key in fields or "\r" in value or "\n" in value:
                return None
            fields[key] = value
        initial = fields.pop("tick")
        if initial != fields.pop("snapshot_tick") or fields.pop("menu_version") != "1":
            return None
        return _uint(initial), _panel(fields)
    except (ValueError, KeyError):
        return None


def read_snapshot(path: Path, tick_ms: Callable[[], int], max_age_s: float) -> dict:
    """Un relevé hors HUD ne rend jamais le HUD disponible ou frais."""
    limit = min(MENU_MAX_AGE_S, max_age_s)
    for attempt in range(2):
        try:
            # La date écarte aussi les restes de sessions antérieures après redémarrage.
            if time.time() - path.stat().st_mtime > max(2.0, limit):
                return {}
            with path.open("rb") as stream:
                raw = stream.read(MENU_CAPACITY + 1)
            if not raw:
                return {}
            parsed = parse_menu(raw)
            if parsed is not None:
                tick, menu = parsed
                age = ((tick_ms() - tick) & 0xFFFFFFFF) / 1000
                if menu and age <= limit:
                    return {"menu": menu, "menu_tick": tick, "menu_age_s": age}
                return {}
        except FileNotFoundError:
            return {}
        except OSError:
            pass
        if not attempt:
            time.sleep(0.01)
    return {}
