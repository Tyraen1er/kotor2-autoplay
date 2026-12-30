"""Reprise depuis le menu principal, une partie ouverte ou un chargement en cours."""
from __future__ import annotations

from datetime import datetime
import json
import os
import time

from core.live_state import LAUNCH, publish, read
from core.paths import RUNTIME_DIR


def trace(event, state=None, *, message="", **fields):
    """Diagnostic antérieur au premier relais. Ne pas journaliser de texte de partie."""
    gs = state or {}
    record = dict(at=datetime.now().astimezone().isoformat(timespec="milliseconds"),
                  pid=os.getpid(), run=os.environ.get("KOTOR2_MONITOR", ""),
                  event=event, message=message, **fields)
    if gs:
        record.update({k: gs.get(k) for k in ("tick", "fresh", "age_s", "ingame", "leader_valid",
                                               "hud_visible", "module", "pause_mask", "telemetry_version",
                                               "menu_tick", "unpaused_samples")})
        record["panel"] = (gs.get("menu") or {}).get("screen_id")
    try:
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        with (RUNTIME_DIR / "startup.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"[CONTINUE] Journal indisponible ({exc})", flush=True)
    if message or event == "ready":
        if message:
            print(f"[CONTINUE] {message}", flush=True)
        launch = read(LAUNCH)
        if record["run"] and launch.get("run") == record["run"] and launch.get("pid") == os.getpid():
            publish(LAUNCH, dict(launch, startup=message))


def wait_for_start(drv, remote_url, *, cold, timeout=75.0):
    """Observe sans appuyer sur Entrée. Une fenêtre seule ne confirme aucune partie."""
    deadline = time.monotonic() + timeout
    last, since, first_tick = "", 0., None
    last_error = ""
    seen_v5 = False
    next_log = next_capture = 0.
    gs = {}
    while time.monotonic() < deadline:
        if drv.is_stop_requested():
            return False, "STOPPED_BY_USER"
        now = time.monotonic()
        gs = drv.read_game_state(max_age_s=.8)
        seen_v5 |= gs.get("telemetry_version") == "5"
        panel = (gs.get("menu") or {}).get("screen_id")
        live = gs.get("fresh") and gs.get("ingame") and gs.get("leader_valid")
        tick = gs.get("menu_tick") if panel else gs.get("tick")
        if panel == "loadscreen_p":
            mode = "loading"
        elif live:
            # Laisser le Joueur interpréter un dialogue, une pause ou un menu en partie.
            mode = "in_game"
            tick = gs.get("tick")
        elif panel == "mainmenu_p" and (not seen_v5 or (
                gs.get("fresh") and gs.get("ingame") is False and gs.get("tick") == tick)):
            mode = "main_menu"
        elif panel == "saveload_p" and seen_v5 and gs.get("fresh") and gs.get("ingame") is False:
            mode = "save_list"
        elif seen_v5 and (not gs.get("fresh") or panel == "mainmenu_p"):
            # Ne jamais envoyer une séquence de clics héritée si la v5 se fige.
            mode = "stalled"
        elif panel:
            mode = panel
        elif gs.get("fresh") and gs.get("ingame"):
            mode = "loading"
        elif seen_v5:
            mode = "unknown"
        else:
            mode = "unknown"
            if now >= next_capture:
                next_capture = now + .65
                try:
                    img = drv.do_capture(grid=False, focus=True, remote_url=remote_url)
                    last_error = ""
                    if drv.is_main_menu_image(img):
                        mode = "visual_menu"
                except drv.StoppedByUser:
                    return False, "STOPPED_BY_USER"
                except Exception as exc:
                    detail = f"{type(exc).__name__} {exc}"[:180]
                    if detail != last_error:
                        trace("capture_error", gs, error=detail)
                    last_error = detail
            elif last == "visual_menu":
                # Seule une nouvelle image peut confirmer le premier résultat.
                if not drv.interruptible_sleep(.15):
                    return False, "STOPPED_BY_USER"
                continue
        if mode != last:
            last, since, first_tick = mode, now, tick
            next_log = 0.
        if now >= next_log:
            trace("observe", gs, mode=mode)
            next_log = now + 5.
        # Écarter un état résiduel, y compris au retour d'une transition Steam.
        advanced = tick is not None and first_tick is not None and 0 < (tick-first_tick) % 2**32 < 2**31
        if mode == "in_game" and (advanced or (tick is None and now - since >= .5)):
            return True, "already_in_game"
        if mode in ("main_menu", "visual_menu", "save_list"):
            stable = 3. if cold and mode != "save_list" else .45
            if now - since >= stable and (advanced or mode == "visual_menu"):
                trace("confirmed", gs, mode=mode)
                if mode == "visual_menu" or gs.get("telemetry_version") != "5":
                    return True, "legacy_menu"
                return True, mode
        elif mode not in ("loading", "unknown", "in_game", "stalled") and now - since >= 2.:
            return False, f"OTHER_MENU · Jeu ouvert sur {mode}. Revenir au menu principal ou à la partie."
        if not drv.interruptible_sleep(.2):
            return False, "STOPPED_BY_USER"
    if last_error and last == "unknown" and not seen_v5:
        return False, f"CAPTURE_FAILED · Fenêtre détectée, capture impossible ({last_error})."
    if last == "loading":
        return False, "LOAD_TIMEOUT · Jeu ouvert, chargement toujours en cours."
    if last in ("in_game", "main_menu", "save_list", "stalled"):
        return False, "TELEMETRY_STALLED · Jeu ouvert, les mesures du moteur restent figées."
    return False, "MENU_TIMEOUT · Fenêtre détectée, menu principal et partie non reconnus."


def resume(drv, remote_url, *, cold):
    trace("waiting", message="Fenêtre détectée, vérification du menu ou de la partie en cours.")
    ok, entry = wait_for_start(drv, remote_url, cold=cold)
    if not ok or entry == "already_in_game":
        return ok, entry
    if drv.is_stop_requested():
        return False, "STOPPED_BY_USER"
    trace("load", entry=entry, message="Jeu ouvert, chargement de la première sauvegarde.")
    result = drv.run_ui_macro("load_first_save", args={"from_ingame": False, "startup": entry},
                              remote_url=remote_url)
    if result.get("stopped") or drv.is_stop_requested():
        return False, "STOPPED_BY_USER"
    if result.get("ok"):
        return True, "loaded_first_save"
    reason = str(result.get("error") or "État de partie non confirmé")[:160]
    trace("load_failed", result.get("game_state"), error=reason)
    return False, f"LOAD_FAILED · Jeu ouvert, échec de la reprise ({reason})."


def load_native(drv, entry, click, wait):
    """Sélectionner la première sauvegarde depuis un menu hors partie v5."""
    def panel(gs):
        return (gs.get("menu") or {}).get("screen_id")

    def fail(gs, error):
        return {"ok": False, "macro": "load_first_save", "error": error, "game_state": gs}

    def shown(gs, name):
        return (gs.get("telemetry_version") == "5" and gs.get("fresh")
                and gs.get("ingame") is False and panel(gs) == name
                and gs.get("menu_tick") == gs.get("tick") and gs.get("tick") is not None)

    def poll(timeout, accept):
        deadline = time.monotonic() + timeout
        previous = None
        next_log = 0.
        while True:
            if drv.is_stop_requested():
                raise drv.StoppedByUser("STOPPED_BY_USER")
            gs = drv.read_game_state(max_age_s=.8)
            current = (panel(gs), gs.get("fresh"), gs.get("ingame"), gs.get("leader_valid"))
            if current != previous or time.monotonic() >= next_log:
                trace("load_state", gs)
                previous = current
                next_log = time.monotonic() + 5.
            if accept(gs) or time.monotonic() >= deadline:
                return gs
            wait(.15)

    def list_ready(gs):
        return shown(gs, "saveload_p")

    if entry == "main_menu":
        gs = poll(1.5, lambda s: shown(s, "mainmenu_p"))
        if not shown(gs, "mainmenu_p"):
            return fail(gs, "Menu principal non confirmé avant le clic")
        click(620, 390)
        wait(.7)
    gs = poll(8., list_ready)
    if not list_ready(gs):
        return fail(gs, "Liste des sauvegardes non confirmée")
    click(300, 195)
    wait(.4)
    check = poll(1.5, lambda s: list_ready(s) and s["tick"] != gs["tick"])
    if not list_ready(check) or check["tick"] == gs["tick"]:
        return fail(check, "Liste des sauvegardes figée ou fermée avant validation")
    click(340, 678)
    trace("selected", check, message="Sauvegarde sélectionnée, attente du personnage en jeu.")

    def loaded(s):
        return (s.get("fresh") and s.get("ingame") and s.get("leader_valid") and s.get("module")
                and panel(s) not in ("loadscreen_p", "mainmenu_p", "saveload_p")
                and (drv.control_issue(s) is None or s.get("dlg_active") or panel(s) == "message_box"))

    gs = poll(55., loaded)
    if not loaded(gs):
        detail = panel(gs) or drv.control_issue(gs) or "personnage absent"
        return fail(gs, f"Chargement non confirmé, dernier état {detail}")
    # Attendre une deuxième trame avant de céder la main ou de faire avancer le monde.
    check = poll(3., lambda s: loaded(s) and s.get("tick") != gs["tick"])
    if not loaded(check) or check.get("tick") == gs["tick"]:
        return fail(check, "Le moteur ne confirme pas une deuxième mesure en jeu")
    if check.get("dlg_active") or panel(check) == "message_box":
        return {"ok": True, "macro": "load_first_save", "game_state": check}
    return None  # Le battement Odyssey habituel suit dans la macro.
