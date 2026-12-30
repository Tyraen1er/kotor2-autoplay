"""Sous-module interne : captures, crops HD, détection de mode UI, diff et sonde clavier."""

from __future__ import annotations

import base64
import io
import sys
import time
from pathlib import Path
from typing import Any

import mss
import requests
from PIL import Image, ImageChops, ImageDraw, ImageStat

sys.dont_write_bytecode = True

try:
    from core.paths import STOP_REQUEST_PATH
except ImportError:
    STOP_REQUEST_PATH = Path(__file__).resolve().parents[1] / "logs" / "runtime" / "stop.request"

# Régions HD calibrées sur 1024x768 (left, top, right, bottom)
CROP_REGIONS_1024: dict[str, tuple[int, int, int, int]] = {
    "full_1024": (0, 0, 1024, 768),
    "dialogue_npc": (0, 0, 1024, 340),
    "dialogue_replies": (0, 500, 1024, 768),
    "center_modal": (140, 110, 884, 658),
}

CHANGE_GRID_COLS = 16
CHANGE_GRID_ROWS = 12
CHANGE_CELL_PCT = 0.5  # % de pixels changes au-dessus duquel une cellule compte comme touche
NOISE_SAMPLE_S = 0.35  # ecart entre les deux captures sans entree qui mesurent le bruit de fond


def _facade() -> Any:
    return sys.modules.get("driver.kotor2_driver") or sys.modules.get("kotor2_driver")


def capture_client(win: dict[str, Any], grid: bool = False) -> Image.Image:
    region = {
        "left": win["left"],
        "top": win["top"],
        "width": win["width"],
        "height": win["height"],
    }
    with mss.mss() as sct:
        raw = sct.grab(region)
        img = Image.frombytes("RGB", raw.size, raw.rgb)

    if grid:
        draw = ImageDraw.Draw(img)
        w, h = img.size
        for x in range(0, w, 100):
            draw.line([(x, 0), (x, h)], fill=(0, 255, 255), width=1)
            draw.text((x + 3, 4), str(x), fill=(255, 255, 0))
        for y in range(0, h, 100):
            draw.line([(0, y), (w, y)], fill=(0, 255, 255), width=1)
            draw.text((4, y + 3), str(y), fill=(255, 255, 0))
    return img


def crop_image_region(img: Image.Image, region: str = "full_1024") -> Image.Image:
    """Découpe une capture cliente selon une région HD calibrée sur 1024x768."""
    key = (region or "full_1024").strip().lower()
    if key not in CROP_REGIONS_1024:
        raise ValueError(
            f"Région de crop inconnue: {region!r}. Valides: {sorted(CROP_REGIONS_1024)}"
        )
    if key == "full_1024":
        return img.convert("RGB")
    rgb = img.convert("RGB")
    w, h = rgb.size
    left, top, right, bottom = CROP_REGIONS_1024[key]
    sx = w / 1024.0
    sy = h / 768.0
    box = (
        max(0, int(round(left * sx))),
        max(0, int(round(top * sy))),
        min(w, int(round(right * sx))),
        min(h, int(round(bottom * sy))),
    )
    return rgb.crop(box)


def capture_crop_hd(
    region: str = "full_1024",
    focus: bool = False,
    *,
    remote_url: str | None = None,
) -> Image.Image:
    """Capture une région HD native (non réduite à 512px) de la fenêtre KotOR 2."""
    drv = _facade()
    key = (region or "full_1024").strip().lower()
    if key not in CROP_REGIONS_1024:
        raise ValueError(
            f"Région de crop inconnue: {region!r}. Valides: {sorted(CROP_REGIONS_1024)}"
        )
    if remote_url:
        r = requests.get(
            f"{remote_url.rstrip('/')}/capture_crop",
            params={"region": key, "focus": "1" if focus else "0"},
            timeout=15.0,
        )
        if r.status_code == 404:
            img = drv.do_capture(grid=False, focus=focus, remote_url=remote_url)
            return crop_image_region(img, key)
        r.raise_for_status()
        return Image.open(io.BytesIO(r.content)).convert("RGB")
    win = drv.find_kotor2_window()
    if win is None:
        raise RuntimeError("Fenêtre KotOR 2 introuvable.")
    if focus:
        drv.focus_kotor2(win)
    img = drv.capture_client(win, grid=False)
    return crop_image_region(img, key)


def is_main_menu_image(img: Image.Image) -> bool:
    """Détecte le menu principal KotOR 2 (rejette noir, logos d'intro et écran Charger)."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w < 320 or h < 240:
        return False
    px = rgb.load()
    if sum(px[int(w * 0.05), int(h * 0.05)]) >= 35:
        return False
    x = int(w * 0.605)
    bands = ((0.48, 0.52), (0.53, 0.57), (0.58, 0.62), (0.63, 0.67), (0.68, 0.73))
    hits = 0
    for b0, b1 in bands:
        for y in range(int(h * b0), int(h * b1) + 1):
            r, g, b = px[x, y]
            if 15 <= r <= 95 and g >= 95 and b >= 75 and g > r * 1.7 and b > r * 1.3:
                hits += 1
                break
    return hits >= 4


def locate_popup_ok_1024(img: Image.Image | None) -> tuple[int, int] | None:
    """Localise en repère 1024x768 le centre (x, y) d'un bouton unique [ OK ] centré de popup KotOR 2.

    Couvre à la fois les notifications HUD courtes d'une ligne (« NOUVELLE ENTRÉE DANS LE JOURNAL »,
    y ~ 400, bordure cyan) et les fenêtres didacticielles multi-lignes (y ~ 440..580, bordure blanche ou cyan),
    tout en rejetant les boîtes de confirmation à deux boutons côte à côte ([ OK ] / [ ANNULER ]).
    """
    if img is None:
        return None
    rgb = img.convert("RGB")
    if rgb.width < 320 or rgb.height < 240:
        return None
    if rgb.size != (1024, 768):
        rgb = rgb.resize((1024, 768))
    if is_main_menu_image(rgb):
        return None
    px = rgb.load()

    def _is_border_px(r: int, g: int, b: int) -> bool:
        return (r > 175 and g > 175 and b > 165) or (g > 105 and g > r * 1.5 and b > 75)

    horiz_rows: list[int] = []
    for y in range(320, 630):
        in_cnt = sum(1 for x in range(445, 575) if _is_border_px(*px[x, y]))
        if in_cnt < 85:
            continue
        # Exclut le cadre extérieur de la boîte ainsi que les boîtes à 2 boutons ([ OK ] + [ ANNULER ])
        out_cnt = sum(1 for x in (*range(395, 432), *range(588, 625)) if _is_border_px(*px[x, y]))
        if out_cnt <= 8:
            horiz_rows.append(y)
    if len(horiz_rows) < 2:
        return None

    bands: list[list[int]] = []
    for y in horiz_rows:
        if bands and y - bands[-1][-1] <= 3:
            bands[-1].append(y)
        else:
            bands.append([y])

    for i in range(len(bands)):
        for j in range(i + 1, len(bands)):
            y_top = bands[i][-1]
            y_bot = bands[j][0]
            h = y_bot - y_top
            if 18 <= h <= 36:
                ymid = (y_top + y_bot) // 2
                left_ok = any(_is_border_px(*px[x, ymid]) for x in range(435, 466))
                right_ok = any(_is_border_px(*px[x, ymid]) for x in range(555, 589))
                if left_ok and right_ok:
                    xs = [
                        x
                        for x in range(435, 589)
                        if _is_border_px(*px[x, y_top]) or _is_border_px(*px[x, y_bot])
                    ]
                    xmid = (min(xs) + max(xs)) // 2 if xs else 510
                    return (xmid, ymid)
    return None


def _has_letterbox_bars(img: Image.Image) -> bool:
    """Détecte les bandes noires horizontales (haut/bas) caractéristiques des dialogues/cinématiques."""
    gray = img.convert("L")
    w, h = gray.size
    if w < 160 or h < 120:
        return False
    band_h = max(8, int(h * 0.09))
    top_mean = ImageStat.Stat(gray.crop((0, 0, w, band_h))).mean[0]
    bot_mean = ImageStat.Stat(gray.crop((0, h - band_h, w, h))).mean[0]
    mid_mean = ImageStat.Stat(gray.crop((0, int(h * 0.30), w, int(h * 0.70)))).mean[0]
    return top_mean < 12.0 and bot_mean < 12.0 and mid_mean > 14.0


def _is_terminal_image(img: Image.Image) -> bool:
    """La console fige parfois le dernier relevé du HUD, même avant son expiration."""
    # Deux cadres cyan sur fond noir, texte en haut et réponses au milieu.
    # Vérifier les quatre bords longs et l'espace entre eux, sans lire les choix.
    small = img.resize((256, 192), Image.Resampling.BOX).convert("RGB")
    pixels = small.load()
    xs = range(46, 210, 8)

    def cyan(x, y):
        r, g, b = pixels[x, y]
        return b >= 100 and g >= r + 35 and b >= g + 10

    for y in (20, 73, 84, 137):
        if not any(sum(cyan(x, row) for x in xs) >= 17 for row in range(y - 1, y + 2)):
            return False
    return all(sum(max(pixels[x, y]) < 45 for x in xs) >= 17 for y in (70, 78, 135))


def detect_ui_mode(gs: dict[str, Any] | None, img: Image.Image | None = None) -> str:
    """Distingue le mode d'interface actif de KotOR 2.

    Valeurs retournées :
      - "MAIN_MENU"
      - "LOADING"
      - "DIALOGUE_OR_CUTSCENE"
      - "CHARGEN"
      - "TERMINAL"
      - "HUD_INGAME"
      - "MODAL_GUI"
    """
    panel = ((gs or {}).get("menu") or {}).get("screen_id")
    if panel == "mainmenu_p" and not (gs.get("fresh") and gs.get("ingame")):
        return "MAIN_MENU"
    if panel == "loadscreen_p":
        return "LOADING"
    if panel == "saveload_p":
        return "MODAL_GUI"
    letterbox = _has_letterbox_bars(img) if img is not None else False
    main_menu_img = is_main_menu_image(img) if img is not None else False

    if (img is not None and gs and gs.get("ingame") and not main_menu_img
            and not (gs.get("fresh") and gs.get("dlg_active")) and _is_terminal_image(img)):
        return "TERMINAL"

    if gs is None or not gs.get("fresh"):
        if gs is not None and gs.get("ingame") is True:
            # Sur un menu modal (inventaire/carte/equipement/etabli), Odyssey fige game_state.txt :
            # conserver MODAL_GUI au lieu de deriver vers LOADING puis CHARGEN a l'expiration de fresh.
            if gs.get("hud_visible") is False and int(gs.get("gui_panels") or 0) >= 4:
                if img is None or (not main_menu_img and ImageStat.Stat(img.convert("L")).mean[0] >= 8.0):
                    return "MODAL_GUI"
            if float(gs.get("age_s") or 999.0) < 30.0:
                return "LOADING"
        if img is not None:
            if main_menu_img:
                return "MAIN_MENU"
            gray = img.convert("L")
            mean_lum = ImageStat.Stat(gray).mean[0]
            if mean_lum < 8.0:
                return "LOADING"
            if letterbox:
                return "DIALOGUE_OR_CUTSCENE"
            return "CHARGEN"
        return "LOADING"

    ingame = gs.get("ingame")
    if ingame is False:
        if main_menu_img:
            return "MAIN_MENU"
        if img is not None:
            mean_lum = ImageStat.Stat(img.convert("L")).mean[0]
            if mean_lum > 18.0:
                return "CHARGEN"
        return "LOADING"

    if gs is not None and gs.get("fresh") and gs.get("dlg_active") is True:
        return "DIALOGUE_OR_CUTSCENE"

    hud_visible = gs.get("hud_visible")
    pause_mask = int(gs.get("pause_mask") or 0)
    gui_panels = int(gs.get("gui_panels") or 0)
    engine_pause = bool(pause_mask & ~2)

    if letterbox and (hud_visible is False or engine_pause):
        return "DIALOGUE_OR_CUTSCENE"
    if pause_mask & (0x04 | 0x08 | 0x10):
        return "DIALOGUE_OR_CUTSCENE"
    if hud_visible is False:
        if letterbox or (gui_panels <= 2 and img is not None and ImageStat.Stat(img.convert("L")).mean[0] > 14.0):
            return "DIALOGUE_OR_CUTSCENE"
        return "MODAL_GUI"
    if gui_panels >= 4:
        return "MODAL_GUI"
    return "HUD_INGAME"


def compute_screen_diff_pct(
    img_a: Image.Image,
    img_b: Image.Image,
    *,
    center_only: bool = False,
) -> float:
    """Retourne le % moyen de différence de luminance (0.0 à 100.0) entre 2 captures."""
    a = img_a.convert("L")
    b = img_b.convert("L")
    if a.size != b.size:
        b = b.resize(a.size)
    if center_only:
        w, h = a.size
        box = (int(w * 0.18), int(h * 0.18), int(w * 0.82), int(h * 0.72))
        a = a.crop(box)
        b = b.crop(box)
    a_small = a.resize((128, 96))
    b_small = b.resize((128, 96))
    diff = ImageChops.difference(a_small, b_small)
    mean_val = ImageStat.Stat(diff).mean[0]
    return round((mean_val / 255.0) * 100.0, 2)


def screen_change(
    before: Image.Image,
    after: Image.Image,
    *,
    threshold: int = 28,
    noise: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Localise ce qui a change entre deux captures, en grille 16x12."""
    a = before.convert("L")
    b = after.convert("L")
    if a.size != b.size:
        b = b.resize(a.size)
    mask = ImageChops.difference(a, b).point(lambda v: 255 if v >= threshold else 0)
    w, h = a.size
    cw, ch = max(1, w // CHANGE_GRID_COLS), max(1, h // CHANGE_GRID_ROWS)
    noise_pct: dict[tuple[int, int], float] = {}
    if noise and noise.get("cells_all"):
        noise_pct = {(c["row"], c["col"]): float(c.get("pct") or 0.0) for c in noise["cells_all"]}
    cells: list[dict[str, Any]] = []
    for row in range(CHANGE_GRID_ROWS):
        for col in range(CHANGE_GRID_COLS):
            box = (col * cw, row * ch, min(w, (col + 1) * cw), min(h, (row + 1) * ch))
            hist = mask.crop(box).histogram()
            pct = (hist[255] / max(1, (box[2] - box[0]) * (box[3] - box[1]))) * 100.0
            n_pct = noise_pct.get((row, col), 0.0)
            floor = max(CHANGE_CELL_PCT, n_pct * 2.5 + 1.5) if n_pct > 0.0 else CHANGE_CELL_PCT
            if pct >= floor:
                cells.append({"row": row, "col": col, "pct": round(pct, 2), "box": box})
    bbox: tuple[int, int, int, int] | None = None
    if cells:
        x0 = min(c["box"][0] for c in cells)
        y0 = min(c["box"][1] for c in cells)
        x1 = max(c["box"][2] for c in cells)
        y1 = max(c["box"][3] for c in cells)
        bbox = (x0, y0, x1, y1)
    total_changed = mask.histogram()[255]
    cells_all = list(cells)
    cells.sort(key=lambda c: -c["pct"])
    return {
        "diff_pct": round((total_changed / max(1, w * h)) * 100.0, 2),
        "changed_cells": len(cells),
        "bbox": bbox,
        "cells": cells[:6],
        "cells_all": [{"row": c["row"], "col": c["col"], "pct": c["pct"]} for c in cells_all],
    }


def build_probe_comparison(before: Image.Image, after: Image.Image, key: str, change: dict[str, Any]) -> Image.Image:
    """Compose une image 'AVANT | APRES' de la zone changee, a taille d'origine (ou reduite si trop large)."""
    bbox = change.get("bbox") or (0, 0, before.width, before.height)
    pad = 16
    x0 = max(0, bbox[0] - pad)
    y0 = max(0, bbox[1] - pad)
    x1 = min(before.width, bbox[2] + pad)
    y1 = min(before.height, bbox[3] + pad)
    crop_a = before.convert("RGB").crop((x0, y0, x1, y1))
    crop_b = after.convert("RGB").crop((x0, y0, x1, y1))
    label_h = 18
    gap = 8
    total_w = crop_a.width * 2 + gap
    if total_w > 1024:
        scale = 1024.0 / total_w
        new_size = (max(1, int(crop_a.width * scale)), max(1, int(crop_a.height * scale)))
        crop_a = crop_a.resize(new_size, Image.LANCZOS)
        crop_b = crop_b.resize(new_size, Image.LANCZOS)
    canvas = Image.new("RGB", (crop_a.width * 2 + gap, crop_a.height + label_h), (12, 12, 12))
    canvas.paste(crop_a, (0, label_h))
    canvas.paste(crop_b, (crop_a.width + gap, label_h))
    draw = ImageDraw.Draw(canvas)
    draw.text((4, 3), f"AVANT  touche={key}", fill=(255, 220, 120))
    draw.text((crop_a.width + gap + 4, 3), f"APRES  zone=({x0},{y0})-({x1},{y1})", fill=(120, 255, 160))
    return canvas


def build_list_contact_sheet(
    crops: list[Image.Image],
    *,
    step_key: str = "down",
) -> Image.Image:
    """Assemble une planche-contact numerotee des bandeaux de titre captures lors d'un balayage clavier."""
    if not crops:
        return Image.new("RGB", (420, 60), (14, 18, 16))
    rev_key = "up" if str(step_key).lower() == "down" else "down"
    total = len(crops)
    row_w = max(c.width for c in crops)
    row_h = max(c.height for c in crops)
    label_w = 112
    pad = 4
    header_h = 22
    canvas_w = label_w + row_w + pad * 2
    canvas_h = header_h + total * (row_h + pad) + pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), (12, 16, 15))
    draw = ImageDraw.Draw(canvas)
    draw.text(
        (6, 4),
        f"PLANCHE ({total} elements, sens={step_key}) -> retour via {rev_key} K",
        fill=(140, 255, 180),
    )
    for idx, crop in enumerate(crops):
        y = header_h + idx * (row_h + pad)
        back = total - 1 - idx
        tag = f"#{idx} (actuel)" if back == 0 else f"#{idx} ({rev_key} {back})"
        draw.rectangle([(pad, y), (label_w - 2, y + row_h - 1)], fill=(20, 34, 30), outline=(60, 120, 100))
        draw.text((pad + 6, y + max(2, (row_h - 12) // 2)), tag, fill=(255, 230, 140))
        canvas.paste(crop.convert("RGB"), (label_w + pad, y))
    return canvas


def scan_list_titles(
    count: int = 12,
    *,
    step_key: str = "down",
    crop_box_1024: tuple[int, int, int, int] = (512, 222, 905, 274),
    delay_s: float = 0.14,
    backend: str = "scan",
    remote_url: str | None = None,
) -> dict[str, Any]:
    """Balaye une liste UI au clavier sans appel LLM et retourne une planche-contact des titres."""
    drv = _facade()
    stop_path = getattr(drv, "STOP_REQUEST_PATH", STOP_REQUEST_PATH)
    n = max(1, min(20, int(count)))
    key = "up" if str(step_key).strip().lower() == "up" else "down"
    crops: list[Image.Image] = []
    last_img: Image.Image | None = None
    prev_crop_l: Image.Image | None = None

    def _crop_title(full_img: Image.Image) -> Image.Image:
        w, h = full_img.size
        sx, sy = w / 1024.0, h / 768.0
        l, t, r, b = crop_box_1024
        box = (
            max(0, int(round(l * sx))),
            max(0, int(round(t * sy))),
            min(w, int(round(r * sx))),
            min(h, int(round(b * sy))),
        )
        return full_img.convert("RGB").crop(box)

    stopped_mid_scan = False
    for idx in range(n):
        if stop_path.is_file():
            stopped_mid_scan = True
            break
        if idx > 0:
            press_res = drv.do_press(key, hold=0.05, backend=backend, remote_url=remote_url)
            if isinstance(press_res, dict) and press_res.get("stopped"):
                stopped_mid_scan = True
                break
            time.sleep(max(0.05, float(delay_s)))
        if stop_path.is_file():
            stopped_mid_scan = True
            break
        img = drv.do_capture(grid=False, focus=(idx == 0), remote_url=remote_url)
        last_img = img
        crop = _crop_title(img)
        crop_l = crop.convert("L")
        if prev_crop_l is not None:
            diff_mean = ImageStat.Stat(ImageChops.difference(prev_crop_l, crop_l)).mean[0]
            if diff_mean < 1.2:
                break
        crops.append(crop)
        prev_crop_l = crop_l

    if stopped_mid_scan or stop_path.is_file():
        return {
            "ok": False,
            "stopped": True,
            "stop_reason": "STOPPED_BY_USER",
            "scanned": len(crops),
            "step_key": key,
            "contact_sheet": None,
            "last_image": last_img,
        }

    sheet = build_list_contact_sheet(crops, step_key=key)
    return {
        "ok": True,
        "scanned": len(crops),
        "step_key": key,
        "contact_sheet": sheet,
        "last_image": last_img,
    }


def probe_key(
    key: str,
    *,
    hold: float = 0.08,
    settle_s: float = 0.6,
    backend: str = "scan",
    remote_url: str | None = None,
) -> dict[str, Any]:
    """Teste une touche : capture avant, appui, capture apres, mesure objective de la zone changee."""
    drv = _facade()
    stop_path = getattr(drv, "STOP_REQUEST_PATH", STOP_REQUEST_PATH)
    if stop_path.is_file():
        raise RuntimeError("STOPPED_BY_USER")
    if remote_url:
        r = requests.post(
            f"{remote_url}/probe",
            json={"key": key, "hold": hold, "settle": settle_s, "backend": backend, "include_after": True},
            timeout=30.0,
        )
        r.raise_for_status()
        res = r.json()
        for key_name in ("comparison", "after"):
            data = res.pop(f"{key_name}_png_b64", None)
            if data:
                res[f"{key_name}_image"] = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
        return res
    before_idle = drv.do_capture(focus=False, remote_url=None)
    if not drv.interruptible_sleep(NOISE_SAMPLE_S):
        raise drv.StoppedByUser(drv.get_stop_reason())
    before = drv.do_capture(focus=False, remote_url=None)
    noise = screen_change(before_idle, before)
    drv.do_press(key, hold=hold, backend=backend, remote_url=None)
    if not drv.interruptible_sleep(max(0.05, float(settle_s))):
        raise drv.StoppedByUser(drv.get_stop_reason())
    after = drv.do_capture(focus=False, remote_url=None)
    change = screen_change(before, after, noise=noise)
    change["noise_cells"] = noise.get("changed_cells", 0)
    return {
        "ok": True,
        "key": key,
        "change": change,
        "comparison_image": build_probe_comparison(before, after, key, change),
        "after_image": after,
        "game_state": drv.read_game_state(),
    }
