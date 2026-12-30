"""Serveur HTTP local (127.0.0.1:8081) sur le bureau interactif Windows pour KotOR 2 autoplay.

Permet aux agents (`nests/Joueur`, `nests/Resolveur`) et à `kotor2_driver.py` de capturer
la fenêtre KotOR 2 (`1024x768`, incluant `/capture_crop` HD) et d'envoyer des entrées
clavier/souris DirectInput sans être bloqués par l'isolation UI.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import io
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import win32gui

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = Path(__file__).resolve().parent
for _p in (str(PROJECT_ROOT), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.paths import STOP_REQUEST_PATH, ensure_runtime_dirs  # noqa: E402
import kotor2_driver as drv  # noqa: E402

# The server also runs as a script. Share its stop state with the input module.
sys.modules.setdefault("kotor2_driver_server", sys.modules[__name__])

STEAM_APP_URI = "steam://rungameid/208580"
VK_PAUSE = 0x13
VK_F12 = 0x7B

_STOP_LOCK = threading.Lock()
_STOP_STATE: dict[str, Any] = {
    "stopped": False,
    "reason": "",
    "triggered_at": "",
    "finalize": None,
}
_ACTIVE_INPUTS = {"count": 0, "lock": threading.Lock()}
_HOTKEY_WATCHER_STATE: dict[str, Any] = {"running": False, "hotkeys": ["F12", "Pause"]}
# Delai maximal d'attente de fin d'une injection en cours (macro, serie de touches...) avant la mise en securite.
FINALIZE_WAIT_S = 4.0
_INPUT_ROUTES = {
    "/launch",
    "/focus",
    "/press",
    "/type_text",
    "/click",
    "/move",
    "/scroll",
    "/heartbeat",
    "/step",
    "/navigate",
    "/advance_scan",
    "/combat_rounds",
    "/macro",
    "/probe",
}


def trigger_emergency_stop(reason: str = "manual", finalize: bool = True) -> dict[str, Any]:
    """Declenche l'arret propre immediat (stop.request + blocage des injections).

    `finalize=True` lance en arriere-plan la mise en securite du jeu (voir `_finalize_stop`).
    """
    ensure_runtime_dirs()
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    with _STOP_LOCK:
        if finalize and _STOP_STATE["stopped"] and _STOP_STATE["finalize"] is None:
            return {"ok": True, **_STOP_STATE}
        _STOP_STATE["stopped"] = True
        _STOP_STATE["reason"] = str(reason)
        _STOP_STATE["triggered_at"] = ts
        _STOP_STATE["finalize"] = None if finalize else {"skipped": True}
        try:
            STOP_REQUEST_PATH.write_text(f"{reason}\n{ts}\n", encoding="utf-8")
        except OSError:
            pass
    print(f"\n[STOP] Arret propre declenche ({reason}) — injections clavier/souris bloquees.", flush=True)
    if finalize:
        threading.Thread(
            target=_finalize_stop,
            args=(str(reason),),
            daemon=True,
            name="k2-stop-finalize",
        ).start()
    return {"ok": True, "stopped": True, "reason": str(reason), "triggered_at": ts}


def _active_inputs() -> int:
    with _ACTIVE_INPUTS["lock"]:
        return int(_ACTIVE_INPUTS["count"])


def _finalize_stop(reason: str) -> None:
    """Mise en securite du jeu apres un arret : attend la fin de l'injection en cours, relache les touches, met en pause.

    Ces entrees sont emises directement par le serveur pilote (elles ne passent pas par les routes HTTP
    bloquees en arret). Un arrete rearme (`/resume`) pendant l'attente annule la mise en securite.
    """
    result: dict[str, Any] = {"reason": reason}
    try:
        deadline = time.monotonic() + FINALIZE_WAIT_S
        while time.monotonic() < deadline:
            with _STOP_LOCK:
                if not _STOP_STATE["stopped"]:
                    result["cancelled"] = True
                    return
            if _active_inputs() == 0:
                break
            time.sleep(0.05)
        result["waited_active_inputs"] = _active_inputs()
        try:
            result["released_events"] = drv.release_all_inputs()
        except Exception as exc:
            result["release_error"] = str(exc)

        # Derniere securite : ne pas laisser le jeu tourner sans surveillance. Une seule tentative de pause,
        # uniquement en jeu, HUD visible, hors pause moteur ; jamais de second appui.
        try:
            gs = drv.read_game_state()
            if gs.get("paused") is False and drv.control_issue(gs) is None:
                new = drv._set_pause(gs, True, "scan", None, finalize_stop=True)
                result["repause"] = "paused" if new.get("paused") else "unconfirmed"
            else:
                result["repause"] = "not_needed"
        except Exception as exc:
            result["repause"] = f"error: {exc}"
    except Exception as exc:
        result["error"] = str(exc)
    finally:
        with _STOP_LOCK:
            if _STOP_STATE["stopped"]:
                _STOP_STATE["finalize"] = result
        print(f"[STOP] Mise en securite : {result}", flush=True)


def clear_emergency_stop() -> dict[str, Any]:
    """Rearme le serveur pilote pour une nouvelle session."""
    with _STOP_LOCK:
        if _active_inputs() or (_STOP_STATE["stopped"] and _STOP_STATE["finalize"] is None):
            return {"ok": False, "error": "Arrêt en cours, réarmement refusé."}
        try:
            STOP_REQUEST_PATH.unlink(missing_ok=True)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        _STOP_STATE["stopped"] = False
        _STOP_STATE["reason"] = ""
        _STOP_STATE["triggered_at"] = ""
        _STOP_STATE["finalize"] = None
    return {"ok": True, "stopped": False}


def is_stop_requested() -> bool:
    with _STOP_LOCK:
        if _STOP_STATE["stopped"]:
            return True
    return STOP_REQUEST_PATH.is_file()


def _get_stop_snapshot() -> dict[str, Any]:
    with _STOP_LOCK:
        return {
            "stopped": bool(_STOP_STATE["stopped"]),
            "reason": str(_STOP_STATE.get("reason", "")),
            "finalize": _STOP_STATE.get("finalize"),
        }


def _hotkey_watcher_loop(stop_event: threading.Event) -> None:
    """Surveille F12 et Pause globalement via GetAsyncKeyState (meme sous focus DirectInput)."""
    user32 = ctypes.windll.user32
    prev_f12 = False
    prev_pause = False
    _HOTKEY_WATCHER_STATE["running"] = True
    try:
        while not stop_event.is_set():
            try:
                f12_down = bool(user32.GetAsyncKeyState(VK_F12) & 0x8000)
                pause_down = bool(user32.GetAsyncKeyState(VK_PAUSE) & 0x8000)
                if f12_down and not prev_f12:
                    trigger_emergency_stop("hotkey:F12")
                elif pause_down and not prev_pause:
                    trigger_emergency_stop("hotkey:Pause")
                prev_f12 = f12_down
                prev_pause = pause_down
            except Exception:
                pass
            stop_event.wait(0.05)
    finally:
        _HOTKEY_WATCHER_STATE["running"] = False


def check_desktop_access() -> dict[str, Any]:
    fg = win32gui.GetForegroundWindow()
    fg_title = win32gui.GetWindowText(fg) if fg else ""
    try:
        import mss

        with mss.mss() as sct:
            mon = sct.monitors[1]
            raw = sct.grab({"left": mon["left"], "top": mon["top"], "width": 64, "height": 64})
            nonzero = any(b != 0 for b in raw.rgb)
    except Exception as exc:
        return {"desktop_ok": False, "foreground_hwnd": fg, "error": str(exc)}
    return {
        "desktop_ok": bool(fg) or nonzero,
        "foreground_hwnd": fg,
        "foreground_title": fg_title,
        "sample_nonzero": nonzero,
    }


def _encode_probe_images(res: dict[str, Any], *, include_after: bool) -> None:
    """Réutiliser la capture exacte ayant servi à la mesure. Ancien client compatible."""
    for name in ("comparison", "after"):
        img = res.pop(f"{name}_image", None)
        if img is not None and (name == "comparison" or include_after):
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            res[f"{name}_png_b64"] = base64.b64encode(buf.getvalue()).decode("ascii")


def _json_response(handler: BaseHTTPRequestHandler, code: int, payload: dict[str, Any]) -> None:
    # Un arrêt peut arriver pendant la dernière attente d'une requête déjà admise.
    if code == 200 and handler.command == "POST" and urlparse(handler.path).path in _INPUT_ROUTES and is_stop_requested():
        code = 423
        payload = {"ok": False, "stopped": True, "stop_reason": drv.get_stop_reason()}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type")
    handler.end_headers()
    handler.wfile.write(body)


def _png_response(handler: BaseHTTPRequestHandler, img: Any) -> None:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = buf.getvalue()
    handler.send_response(200)
    handler.send_header("Content-Type", "image/png")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def _read_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length", "0") or "0")
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    return json.loads(raw.decode("utf-8"))


class DriverHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}] {self.address_string()} {fmt % args}", flush=True)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        try:
            if parsed.path == "/health":
                win = drv.find_kotor2_window()
                log_exists = drv.COMBAT_LOG.exists()
                log_size = drv.COMBAT_LOG.stat().st_size if log_exists else 0
                fblog_exists = drv.FEEDBACK_LOG.exists()
                fblog_size = drv.FEEDBACK_LOG.stat().st_size if fblog_exists else 0
                desk = check_desktop_access()
                stop_snap = _get_stop_snapshot()
                _json_response(
                    self,
                    200,
                    {
                        "status": "ok",
                        "service": "kotor2-driver",
                        "version": "2.3",
                        "stopped": stop_snap["stopped"] or STOP_REQUEST_PATH.is_file(),
                        "stop_reason": stop_snap["reason"],
                        "stop_hotkeys": ["F12", "Pause"],
                        "hotkey_watcher_active": bool(_HOTKEY_WATCHER_STATE["running"]),
                        "stop_finalize": stop_snap["finalize"],
                        "active_inputs": _active_inputs(),
                        **desk,
                        "window": win,
                        "combat_log_exists": log_exists,
                        "combat_log_bytes": log_size,
                        "feedback_log_exists": fblog_exists,
                        "feedback_log_bytes": fblog_size,
                        "game_state": drv.read_game_state(),
                    },
                )
                return

            if parsed.path == "/status":
                win = drv.find_kotor2_window()
                log_exists = drv.COMBAT_LOG.exists()
                log_size = drv.COMBAT_LOG.stat().st_size if log_exists else 0
                fblog_exists = drv.FEEDBACK_LOG.exists()
                fblog_size = drv.FEEDBACK_LOG.stat().st_size if fblog_exists else 0
                _json_response(
                    self,
                    200,
                    {
                        "window": win,
                        "combat_log_exists": log_exists,
                        "combat_log_bytes": log_size,
                        "feedback_log_exists": fblog_exists,
                        "feedback_log_bytes": fblog_size,
                        "game_state": drv.read_game_state(),
                    },
                )
                return

            if parsed.path == "/state":
                _json_response(self, 200, drv.read_game_state())
                return

            if parsed.path == "/capture":
                win = drv.find_kotor2_window()
                if win is None:
                    _json_response(self, 404, {"error": "Fenêtre KotOR 2 introuvable."})
                    return
                if qs.get("focus", ["0"])[0] in ("1", "true", "True"):
                    drv.focus_kotor2(win)
                grid = qs.get("grid", ["0"])[0] in ("1", "true", "True")
                img = drv.capture_client(win, grid=grid)
                _png_response(self, img)
                return

            if parsed.path == "/capture_crop":
                win = drv.find_kotor2_window()
                if win is None:
                    _json_response(self, 404, {"error": "Fenêtre KotOR 2 introuvable."})
                    return
                region = qs.get("region", ["full_1024"])[0]
                if region.strip().lower() not in drv.CROP_REGIONS_1024:
                    _json_response(
                        self,
                        400,
                        {
                            "error": f"Région inconnue: {region!r}",
                            "valid_regions": sorted(drv.CROP_REGIONS_1024),
                        },
                    )
                    return
                if qs.get("focus", ["0"])[0] in ("1", "true", "True"):
                    drv.focus_kotor2(win)
                img = drv.capture_client(win, grid=False)
                cropped = drv.crop_image_region(img, region)
                _png_response(self, cropped)
                return

            _json_response(self, 404, {"error": f"Route inconnue: {parsed.path}"})
        except drv.StoppedByUser as exc:
            _json_response(
                self,
                423,
                {
                    "ok": False,
                    "stopped": True,
                    "stop_reason": _get_stop_snapshot()["reason"] or str(exc) or "STOPPED_BY_USER",
                    "error": str(exc),
                },
            )
        except Exception as exc:
            if "STOPPED_BY_USER" in str(exc):
                _json_response(
                    self,
                    423,
                    {
                        "ok": False,
                        "stopped": True,
                        "stop_reason": _get_stop_snapshot()["reason"] or "STOPPED_BY_USER",
                        "error": str(exc),
                    },
                )
                return
            _json_response(self, 500, {"error": str(exc)})

    def do_POST(self) -> None:
        is_input = urlparse(self.path).path in _INPUT_ROUTES
        if is_input:
            with _ACTIVE_INPUTS["lock"]:
                _ACTIVE_INPUTS["count"] += 1
        try:
            self._do_post_impl()
        finally:
            if is_input:
                with _ACTIVE_INPUTS["lock"]:
                    _ACTIVE_INPUTS["count"] -= 1

    def _do_post_impl(self) -> None:
        parsed = urlparse(self.path)
        try:
            body = _read_json(self)

            if parsed.path == "/stop":
                res = trigger_emergency_stop(str(body.get("reason") or "http:/stop"))
                _json_response(self, 200, res)
                return

            if parsed.path == "/resume":
                res = clear_emergency_stop()
                _json_response(self, 200, res)
                return

            if parsed.path in _INPUT_ROUTES and is_stop_requested():
                stop_snap = _get_stop_snapshot()
                _json_response(
                    self,
                    423,
                    {
                        "ok": False,
                        "stopped": True,
                        "stop_reason": stop_snap["reason"] or "stop.request",
                        "error": "Arret propre actif (F12 / Pause) : injection bloquee.",
                    },
                )
                return

            if parsed.path == "/launch":
                timeout = float(body.get("timeout", 35.0))
                min_width = int(body.get("min_width", 800))
                win = drv.find_kotor2_window()
                if win is not None and win["width"] >= min_width:
                    _json_response(self, 200, {"already_running": True, "window": win})
                    return

                os.startfile(STEAM_APP_URI)  # type: ignore[attr-defined]
                t0 = time.time()
                last_win = None
                while time.time() - t0 < timeout:
                    win = drv.find_kotor2_window()
                    if win is not None:
                        last_win = win
                        if win["width"] >= min_width:
                            _json_response(
                                self,
                                200,
                                {
                                    "already_running": False,
                                    "elapsed_s": round(time.time() - t0, 2),
                                    "window": win,
                                },
                            )
                            return
                    if not drv.interruptible_sleep(0.5):
                        raise drv.StoppedByUser(drv.get_stop_reason())
                _json_response(
                    self,
                    504,
                    {
                        "error": f"Fenêtre KotOR 2 (>={min_width}px) non prête après {timeout}s",
                        "last_window": last_win,
                    },
                )
                return

            if parsed.path == "/focus":
                win = drv.focus_kotor2()
                _json_response(self, 200, {"ok": True, "window": win})
                return

            if parsed.path == "/press":
                key = str(body["key"])
                hold = float(body.get("hold", 0.08))
                repeat = int(body.get("repeat", 1))
                delay = float(body.get("delay", 0.15))
                backend = str(body.get("backend", "scan"))
                drv.focus_kotor2()
                sent = 0
                for i in range(repeat):
                    if is_stop_requested():
                        _json_response(
                            self,
                            423,
                            {
                                "ok": False,
                                "stopped": True,
                                "stop_reason": _get_stop_snapshot()["reason"] or "stop.request",
                                "key": key,
                                "sent": sent,
                                "error": "Arret propre actif (F12 / Pause) : serie de touches interrompue.",
                            },
                        )
                        return
                    drv.send_key(key, duration=hold, backend=backend)
                    sent += 1
                    if i + 1 < repeat and not drv.interruptible_sleep(delay):
                        _json_response(
                            self,
                            423,
                            {
                                "ok": False,
                                "stopped": True,
                                "stop_reason": _get_stop_snapshot()["reason"] or "stop.request",
                                "key": key,
                                "sent": sent,
                                "error": "Arret propre actif (F12 / Pause) : serie de touches interrompue.",
                            },
                        )
                        return
                _json_response(
                    self,
                    200,
                    {"ok": True, "key": key, "repeat": repeat, "hold": hold, "backend": backend},
                )
                return

            if parsed.path == "/type_text":
                text = str(body.get("text", ""))
                delay = float(body.get("delay", 0.05))
                clear_first = bool(body.get("clear_first", False))
                backend = str(body.get("backend", "scan"))
                res = drv.do_type_text(
                    text,
                    delay=delay,
                    clear_first=clear_first,
                    backend=backend,
                    remote_url=None,
                )
                _json_response(self, 423 if res.get("stopped") else 200, res)
                return

            if parsed.path == "/click":
                norm = bool(body.get("norm", False))
                x = float(body["x"])
                y = float(body["y"])
                button = str(body.get("button", "left"))
                hold = float(body.get("hold", 0.08))
                double = bool(body.get("double", False))
                backend = str(body.get("backend", "scan"))
                res = drv.do_click(
                    x,
                    y,
                    norm=norm,
                    button=button,
                    hold=hold,
                    double=double,
                    backend=backend,
                    remote_url=None,
                )
                res.setdefault("backend", backend)
                _json_response(self, 423 if res.get("stopped") else 200, res)
                return

            if parsed.path == "/move":
                win = drv.focus_kotor2()
                norm = bool(body.get("norm", False))
                x = float(body["x"])
                y = float(body["y"])
                cx = int(round(x * win["width"])) if norm else int(round(x))
                cy = int(round(y * win["height"])) if norm else int(round(y))
                sx = win["left"] + cx
                sy = win["top"] + cy
                drv._move_cursor_abs(sx, sy)
                _json_response(self, 200, {"ok": True, "client": [cx, cy], "screen": [sx, sy]})
                return

            if parsed.path == "/scroll":
                clicks = int(body.get("clicks", -3))
                x = body.get("x")
                y = body.get("y")
                norm = bool(body.get("norm", False))
                backend = str(body.get("backend", "scan"))
                res = drv.do_scroll(
                    clicks,
                    x=float(x) if x is not None else None,
                    y=float(y) if y is not None else None,
                    backend=backend,
                    remote_url=None,
                    norm=norm,
                )
                _json_response(self, 423 if res.get("stopped") else 200, res)
                return

            if parsed.path == "/heartbeat":
                result = drv.heartbeat(
                    float(body.get("seconds", 6.8)),
                    repause=bool(body.get("repause", False)),
                    backend=str(body.get("backend", "scan")),
                )
                _json_response(self, 200, {**result, "seconds": result["elapsed_s"]})
                return

            if parsed.path == "/step":
                duration = float(body.get("duration", 2.5))
                no_unpause = bool(body.get("no_unpause", False))
                no_repause = bool(body.get("no_repause", False))
                grid = bool(body.get("grid", False))
                backend = str(body.get("backend", "scan"))
                win = drv.focus_kotor2()
                st = drv.smart_step(
                    duration=duration,
                    no_unpause=no_unpause,
                    no_repause=no_repause,
                    want_paused_after=not no_repause,
                    backend=backend,
                    remote_url=None,
                )
                img = drv.capture_client(win, grid=grid)
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                _json_response(
                    self,
                    200,
                    {
                        **st,
                        "duration": duration,
                        "image_png_b64": b64,
                    },
                )
                return

            if parsed.path == "/navigate":
                res = drv.navigate_to(
                    target=body.get("target"),
                    x=body.get("x"),
                    y=body.get("y"),
                    stop_dist=float(body.get("stop_dist", 2.2)),
                    exclude_keys=body.get("exclude_keys"),
                    max_seconds=float(body.get("max_seconds", 18.0)),
                    stop_on_combat=bool(body.get("stop_on_combat", True)),
                    backend=str(body.get("backend", "scan")),
                    remote_url=None,
                )
                _json_response(self, 423 if res.get("stopped") else 200, res)
                return

            if parsed.path == "/advance_scan":
                res = drv.advance_and_scan(
                    max_seconds=float(body.get("seconds", 6.0)),
                    try_interact=bool(body.get("interact", False)),
                    backend=str(body.get("backend", "scan")),
                    remote_url=None,
                )
                _json_response(self, 423 if res.get("stopped") else 200, res)
                return

            if parsed.path == "/combat_rounds":
                res = drv.run_combat_rounds(
                    rounds=int(body.get("rounds", 3)),
                    action_key=str(body.get("key", "1")),
                    step_duration=float(body.get("step_duration", 4.2)),
                    backend=str(body.get("backend", "scan")),
                    remote_url=None,
                )
                _json_response(self, 200, res)
                return

            if parsed.path == "/macro":
                res = drv.run_ui_macro(
                    str(body["name"]),
                    args=body.get("args") if isinstance(body.get("args"), dict) else {},
                    backend=str(body.get("backend", "scan")),
                    remote_url=None,
                )
                _json_response(self, 423 if res.get("stopped") else 200, res)
                return

            if parsed.path == "/probe":
                # Sonde d'interface (nid Sondeur) : capture avant, touche, capture apres, zone changee.
                key = str(body["key"]).strip().lower()
                if key not in drv.SCANCODES:
                    _json_response(self, 400, {"ok": False, "error": f"Touche inconnue: {key!r}"})
                    return
                res = drv.probe_key(
                    key,
                    hold=float(body.get("hold", 0.08)),
                    settle_s=float(body.get("settle", 0.6)),
                    backend=str(body.get("backend", "scan")),
                    remote_url=None,
                )
                _encode_probe_images(res, include_after=body.get("include_after") is True)
                _json_response(self, 200, res)
                return

            if parsed.path == "/log":
                action = str(body.get("action", "diff"))
                source = str(body.get("source", "combat"))
                if action == "mark":
                    if source == "both":
                        _json_response(self, 200, drv.mark_all_logs())
                    elif source == "feedback":
                        _json_response(self, 200, {"offset": drv.fblog_mark()})
                    else:
                        _json_response(self, 200, {"offset": drv.log_mark()})
                    return
                if action == "diff":
                    peek = bool(body.get("peek", False))
                    if source == "both":
                        _json_response(self, 200, drv.diff_all_logs(advance=not peek))
                    elif source == "feedback":
                        _json_response(self, 200, {"diff": drv.fblog_diff(advance=not peek)})
                    else:
                        _json_response(self, 200, {"diff": drv.log_diff(advance=not peek)})
                    return
                if action == "tail":
                    lines = int(body.get("lines", 30))
                    target_f = drv.FEEDBACK_LOG if source == "feedback" else drv.COMBAT_LOG
                    if not target_f.exists():
                        _json_response(self, 200, {"lines": []})
                        return
                    all_lines = target_f.read_text(encoding="cp1252", errors="replace").splitlines()
                    _json_response(self, 200, {"lines": all_lines[-lines:]})
                    return
                _json_response(self, 400, {"error": f"Action log inconnue: {action}"})
                return

            _json_response(self, 404, {"error": f"Route inconnue: {parsed.path}"})
        except drv.StoppedByUser as exc:
            _json_response(
                self,
                423,
                {
                    "ok": False,
                    "stopped": True,
                    "stop_reason": _get_stop_snapshot()["reason"] or str(exc) or "STOPPED_BY_USER",
                    "error": str(exc),
                },
            )
        except Exception as exc:
            if "STOPPED_BY_USER" in str(exc):
                _json_response(
                    self,
                    423,
                    {
                        "ok": False,
                        "stopped": True,
                        "stop_reason": _get_stop_snapshot()["reason"] or "STOPPED_BY_USER",
                        "error": str(exc),
                    },
                )
                return
            _json_response(self, 500, {"error": str(exc)})


def main() -> int:
    p = argparse.ArgumentParser(description="Serveur HTTP local bureau pour KotOR 2 driver")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8081)
    args = p.parse_args()

    desk = check_desktop_access()
    print("=" * 60, flush=True)
    print(f"KotOR 2 Desktop Driver Server v2.3 -> http://{args.host}:{args.port}", flush=True)
    print(f"Accès bureau interactif : {desk}", flush=True)
    print("Raccourcis d'arrêt propre immédiat : F12 ou Pause/Attn (injections bloquées, touches relâchées, jeu remis en pause)", flush=True)
    print("Laisser cette fenêtre ouverte pendant les sessions KotOR 2 autoplay.", flush=True)
    print("Ctrl+C pour arrêter le serveur.", flush=True)
    print("=" * 60, flush=True)

    stop_evt = threading.Event()
    watcher = threading.Thread(target=_hotkey_watcher_loop, args=(stop_evt,), daemon=True, name="k2-stop-hotkeys")
    watcher.start()

    server = ThreadingHTTPServer((args.host, args.port), DriverHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt demandé.", flush=True)
    finally:
        stop_evt.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
