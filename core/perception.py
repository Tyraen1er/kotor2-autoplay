"""Sélection de l'entrée de Mistral. Les captures locales restent disponibles aux gardes."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
from pathlib import Path


def ocr_hint(img) -> str:
    """Indices locaux sur le texte visible. Aucune décision ne dépend uniquement de l'OCR."""
    if img is None or os.getenv("KOTOR2_OCR") != "1":
        return ""
    exe = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR/tesseract.exe"
    if not exe.is_file():
        found = shutil.which("tesseract")
        if not found:
            return ""
        exe = Path(found)
    lang = "fra" if (exe.parent / "tessdata/fra.traineddata").exists() else "eng"
    try:
        buf = io.BytesIO()
        # Le canal vert préserve les libellés cyan sombres de l'interface.
        img.convert("RGB").getchannel("G").point(lambda n: 255 - n).save(buf, format="PNG")
        proc = subprocess.run([str(exe), "stdin", "stdout", "-l", lang, "--psm", "11", "tsv"],
                              input=buf.getvalue(), capture_output=True, timeout=2.5,
                              env={**os.environ, "OMP_THREAD_LIMIT": "1"}, check=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lines = {}
        for record in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
            cols = record.split("\t", 11)
            if len(cols) != 12 or cols[0] != "5" or float(cols[10]) < 72 or not cols[11].strip():
                continue
            key = tuple(cols[2:5])
            line = lines.setdefault(key, [f"({cols[6]},{cols[7]})"])
            line.append(cols[11])
        text = " | ".join(" ".join(line) for line in lines.values())[:480]
        return f"OCR local incertain (x,y) {text}" if text else ""
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def text_ready(gs: dict, mode: str, step: int, *, combat_diff: str, uncertain: bool) -> bool:
    """Réserver le texte seul aux tours de combat documentés, avec rappel visuel."""
    return bool(not uncertain and not gs.get("menu") and os.getenv("KOTOR2_ALWAYS_VISION") != "1"
                and mode == "HUD_INGAME" and gs.get("fresh") and gs.get("ingame")
                and gs.get("leader_valid") and gs.get("hud_visible") and not gs.get("dlg_active")
                and gs.get("paused") and gs.get("pause_mask") == 2 and gs.get("module")
                and gs.get("x") is not None and gs.get("y") is not None
                and gs.get("combat") and gs.get("target_valid") and combat_diff.strip()
                and step % 4 != 1)


def needs_image(decision: dict) -> bool:
    actions = decision.get("actions")
    return bool(decision.get("need_vision") or (
        isinstance(actions, list) and any(isinstance(a, dict) and
        str(a.get("action")).strip().lower() in ("click", "scroll") for a in actions)))


def menu_brief(gs: dict | None, mode: str = "") -> str:
    """Réduire le relevé natif à des observations lisibles, sans choisir d'action."""
    menu = (gs or {}).get("menu")
    if not isinstance(menu, dict) or not menu.get("screen_id"):
        return ""
    screen = menu["screen_id"]
    if screen in ("none", "hud", "unknown") or mode == "LOADING":
        return ""
    # Le dernier événement peut encore désigner l'écran précédent.
    if mode == "HUD_INGAME" and screen != "message_box":
        return ""
    if screen == "mainmenu_p" and mode and mode != "MAIN_MENU":
        return ""
    if mode == "MAIN_MENU" and screen not in ("mainmenu_p", "message_box"):
        return ""
    header = [str(screen)]
    if menu.get("title"):
        header.append(menu["title"])
    if "points" in menu:
        header.append(f"points restants={menu['points']}")
    if "object_id" in menu:
        header.append(f"objet={menu['object_id']}")
    if menu.get("rows"):
        header.append("sélection=" + str(menu.get("focus") or "inconnue"))
    lines = ["MENU MOTEUR (indice à confronter à l'image) " + " | ".join(header)]
    if menu.get("alert_text"):
        lines.append("Message affiché « " + menu["alert_text"] + " »")
    for row in menu.get("rows", []):
        name = row["id"]
        label = f"{row['label']} ({name})" if row["label"] else name
        high = row["max"] if row["max"] is not None else "?"
        active = "".join(symbol for key, symbol in (("plus", "+"), ("minus", "-")) if row[key])
        lines.append(f"{label}={row['value']} [{row['min']}..{high}] actif={active or 'aucun'}"
                     + ("" if row["select"] else " sélection désactivée"))
    if menu.get("buttons"):
        lines.append("Boutons " + ", ".join(
            f"{btn['label'] or tag}={'actif' if btn['enabled'] else 'inactif'}"
            for tag, btn in menu["buttons"].items()))
    return "\n".join(lines)


def prompt_state(gs: dict) -> dict:
    """Séparer le bloc du menu et éviter de répéter les données brutes dans le prompt."""
    return {k: v for k, v in gs.items() if k not in ("menu", "menu_tick", "menu_age_s", "raw")}


def report_state(gs: dict) -> dict:
    """Un rapport mémorisé n'est pas une nouvelle lecture de l'écran."""
    state = prompt_state(gs)
    brief = menu_brief(gs)
    if brief:
        state["menu_lors_du_rapport"] = brief
    return state


def _mask(before, after):
    from PIL import ImageChops

    channels = ImageChops.difference(before.convert("RGB"), after.convert("RGB")).split()
    diff = ImageChops.lighter(ImageChops.lighter(*channels[:2]), channels[2])
    return diff.point(lambda v: 255 if v >= 32 else 0)


def _negligible(mask) -> bool:
    # Une moyenne globale masquerait le changement d'une seule valeur.
    return (mask.histogram()[255] <= max(8, mask.width * mask.height // 1500)
            and mask.reduce(12).getextrema()[1] < 18)


def same_terminal_image(before, after) -> bool:
    """Comparer le texte, les choix et les ressources sans les flèches animées à droite."""
    if before is None or after is None or before.size != after.size:
        return False
    w, h = before.size
    box = (110 * w // 1024, 80 * h // 768, 892 * w // 1024, 700 * h // 768)
    return same_menu_image(before.crop(box), after.crop(box))


def same_menu_image(before, after) -> bool:
    """Tolérer le bruit diffus, tout en détectant un chiffre ou un surlignage local."""
    if before is None or after is None or before.size != after.size:
        return False
    return before == after or _negligible(_mask(before, after))


def motion_sample(capture):
    """Deux images rapprochées pour repérer les animations, sans appel au modèle."""
    import time

    try:
        time.sleep(0.12)
        return capture()
    except Exception:
        return None


def _only_motion(before, sample, current, latest) -> bool:
    from PIL import ImageChops

    if any(img is None or img.size != before.size for img in (sample, current, latest)):
        return False
    # Une animation doit bouger des deux côtés de l'inférence. Ne jamais ignorer
    # un secteur entier du menu ni masquer une transition de grande amplitude.
    early = _mask(before, sample)
    late = _mask(current, latest)
    if not early.getbbox() or not late.getbbox():
        return False
    moving = ImageChops.lighter(early, late)
    if moving.histogram()[255] > before.width * before.height // 20:
        return False
    # Ne neutraliser que les mouvements proches d'une animation déjà présente.
    from PIL import Image, ImageFilter

    def nearby(mask):
        cells = mask.reduce(12).point(lambda v: 255 if v else 0)
        return cells.filter(ImageFilter.MaxFilter(3)).resize(before.size, Image.Resampling.NEAREST)

    animated = ImageChops.darker(moving, ImageChops.darker(nearby(early), nearby(late)))
    persistent = ImageChops.subtract(_mask(before, latest), animated)
    return _negligible(persistent)


def menu_check(before: dict, after: dict | None, image=None, recapture=None, sample=None) -> str:
    """La disparition d'un relevé exige une vérification visuelle, sans prolonger sa validité."""
    if after is None:
        return "read_failed"
    old, new = before.get("menu"), after.get("menu")
    if old == new:
        return "unchanged"
    if new:
        return "panel_changed" if (old or {}).get("screen_id") != new.get("screen_id") else "controls_changed"
    if image is None or recapture is None:
        return "expired_unverified"
    try:
        current = recapture()
        if current is None:
            return "capture_failed"
        if same_menu_image(image, current):
            return "expired_verified"
        if sample is not None and _only_motion(image, sample, current, motion_sample(recapture)):
            return "expired_motion"
    except Exception:
        return "capture_failed"
    return "image_changed"


MENU_OK = ("unchanged", "expired_verified", "expired_motion")


def menu_changed(before: dict, after: dict | None, image=None, recapture=None) -> bool:
    return menu_check(before, after, image, recapture) not in MENU_OK
