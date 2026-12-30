"""Sous-module interne : injection Win32/DirectInput, fenêtres et client HTTP :8081."""

from __future__ import annotations

import ctypes
import io
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

import pyautogui
import requests
import win32con
import win32gui
import win32process
from PIL import Image

sys.dont_write_bytecode = True

try:
    from core.paths import DRIVER_URL, STOP_REQUEST_PATH
except ImportError:
    DRIVER_URL = "http://127.0.0.1:8081"
    STOP_REQUEST_PATH = Path(__file__).resolve().parents[1] / "logs" / "runtime" / "stop.request"

DEFAULT_SERVER_URL = DRIVER_URL

pyautogui.FAILSAFE = False


class StoppedByUser(RuntimeError):
    """Levée lorsqu'une séquence d'entrées est interrompue par F12 / Pause / stop.request."""


def _facade() -> Any:
    return sys.modules.get("driver.kotor2_driver") or sys.modules.get("kotor2_driver")


def is_stop_requested() -> bool:
    """Vérifie l'arrêt d'urgence (stop.request sur disque OU état en mémoire du serveur :8081)."""
    stop_path = getattr(_facade(), "STOP_REQUEST_PATH", STOP_REQUEST_PATH)
    if Path(stop_path).is_file():
        return True
    srv = sys.modules.get("driver.kotor2_driver_server") or sys.modules.get("kotor2_driver_server")
    if srv is not None and hasattr(srv, "is_stop_requested"):
        try:
            if srv.is_stop_requested():
                return True
        except Exception:
            pass
    return False


def get_stop_reason() -> str:
    """Retourne le motif d'arrêt actif (F12, Pause, stop.request ou STOPPED_BY_USER)."""
    srv = sys.modules.get("driver.kotor2_driver_server") or sys.modules.get("kotor2_driver_server")
    if srv is not None and hasattr(srv, "_get_stop_snapshot"):
        try:
            reason = str(srv._get_stop_snapshot().get("reason") or "").strip()
            if reason:
                return reason
        except Exception:
            pass
    stop_path = getattr(_facade(), "STOP_REQUEST_PATH", STOP_REQUEST_PATH)
    try:
        if Path(stop_path).is_file():
            first = Path(stop_path).read_text(encoding="utf-8", errors="replace").splitlines()
            if first and first[0].strip():
                return first[0].strip()
    except OSError:
        pass
    return "STOPPED_BY_USER"


def interruptible_sleep(duration: float, step: float = 0.05) -> bool:
    """Attend `duration` secondes par pas courts ; retourne False dès qu'un arrêt est demandé."""
    if is_stop_requested():
        return False
    remaining = max(0.0, float(duration))
    while remaining > 0.0:
        chunk = min(step, remaining)
        time.sleep(chunk)
        remaining -= chunk
        if is_stop_requested():
            return False
    return True

# --- Win32 SendInput (DirectInput-compatible hardware scan codes) ---

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


def _enable_dpi_awareness() -> None:
    """Aligne Win32 (GetSystemMetrics, ClientToScreen, SetCursorPos) sur les pixels physiques comme mss."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_enable_dpi_awareness()

SCANCODES: dict[str, tuple[int, bool]] = {
    "esc": (0x01, False),
    "escape": (0x01, False),
    "1": (0x02, False),
    "2": (0x03, False),
    "3": (0x04, False),
    "4": (0x05, False),
    "5": (0x06, False),
    "6": (0x07, False),
    "7": (0x08, False),
    "8": (0x09, False),
    "9": (0x0A, False),
    "0": (0x0B, False),
    "minus": (0x0C, False),
    "backspace": (0x0E, False),
    "tab": (0x0F, False),
    "q": (0x10, False),
    "w": (0x11, False),
    "e": (0x12, False),
    "r": (0x13, False),
    "t": (0x14, False),
    "y": (0x15, False),
    "u": (0x16, False),
    "i": (0x17, False),
    "o": (0x18, False),
    "p": (0x19, False),
    "enter": (0x1C, False),
    "return": (0x1C, False),
    "a": (0x1E, False),
    "s": (0x1F, False),
    "d": (0x20, False),
    "f": (0x21, False),
    "g": (0x22, False),
    "h": (0x23, False),
    "j": (0x24, False),
    "k": (0x25, False),
    "l": (0x26, False),
    "m": (0x32, False),
    "z": (0x2C, False),
    "x": (0x2D, False),
    "c": (0x2E, False),
    "v": (0x2F, False),
    "b": (0x30, False),
    "n": (0x31, False),
    "space": (0x39, False),
    "lshift": (0x2A, False),
    "f1": (0x3B, False),
    "f2": (0x3C, False),
    "f3": (0x3D, False),
    "f4": (0x3E, False),
    "f5": (0x3F, False),
    "f6": (0x40, False),
    "f7": (0x41, False),
    "f8": (0x42, False),
    "up": (0x48, True),
    "left": (0x4B, True),
    "right": (0x4D, True),
    "down": (0x50, True),
}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


user32 = ctypes.WinDLL("user32", use_last_error=True)


def _send_scan_key(scancode: int, extended: bool, key_up: bool) -> None:
    u32 = getattr(_facade(), "user32", user32)
    flags = KEYEVENTF_SCANCODE
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP
    inp = INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=KEYBDINPUT(0, scancode, flags, 0, None)),
    )
    u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def send_key(key: str, duration: float = 0.08, backend: str = "scan") -> None:
    if is_stop_requested():
        raise StoppedByUser(get_stop_reason())
    k = key.strip().lower()
    if backend == "pyautogui":
        pyautogui.keyDown(k)
        try:
            if not interruptible_sleep(duration):
                raise StoppedByUser(get_stop_reason())
        finally:
            pyautogui.keyUp(k)
        return

    if k not in SCANCODES:
        raise ValueError(f"Touche inconnue pour backend scan: {key!r}. Connues: {sorted(SCANCODES)}")
    sc, ext = SCANCODES[k]
    _send_scan_key(sc, ext, key_up=False)
    try:
        if not interruptible_sleep(duration):
            raise StoppedByUser(get_stop_reason())
    finally:
        _send_scan_key(sc, ext, key_up=True)


def send_text(text: str, delay: float = 0.05, backend: str = "scan") -> None:
    """Frappe une chaine alphanumerique (ex: nom du personnage en creation), interruptible."""
    drv = _facade()
    send_k = drv.send_key if drv else send_key
    for ch in str(text):
        if is_stop_requested():
            raise StoppedByUser(get_stop_reason())
        if ch == " ":
            send_k("space", duration=0.04, backend=backend)
        elif ch == "-":
            send_k("minus", duration=0.04, backend=backend)
        elif ch.isalnum():
            low = ch.lower()
            if low not in SCANCODES:
                continue
            if ch.isupper() and backend != "pyautogui":
                sc_shift, _ = SCANCODES["lshift"]
                sc_key, ext = SCANCODES[low]
                _send_scan_key(sc_shift, False, key_up=False)
                try:
                    time.sleep(0.02)
                    if is_stop_requested():
                        raise StoppedByUser(get_stop_reason())
                    _send_scan_key(sc_key, ext, key_up=False)
                    try:
                        time.sleep(0.04)
                    finally:
                        _send_scan_key(sc_key, ext, key_up=True)
                    time.sleep(0.02)
                finally:
                    _send_scan_key(sc_shift, False, key_up=True)
            elif backend == "pyautogui":
                pyautogui.write(ch)
            else:
                send_k(low, duration=0.04, backend=backend)
        if not interruptible_sleep(max(0.01, float(delay))):
            raise StoppedByUser(get_stop_reason())


def _move_cursor_abs(screen_x: int, screen_y: int) -> None:
    if is_stop_requested():
        raise StoppedByUser(get_stop_reason())
    u32 = getattr(_facade(), "user32", user32)
    vx = u32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = u32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = u32.GetSystemMetrics(SM_CXVIRTUALSCREEN) or u32.GetSystemMetrics(0)
    vh = u32.GetSystemMetrics(SM_CYVIRTUALSCREEN) or u32.GetSystemMetrics(1)
    sx = int(screen_x)
    sy = int(screen_y)
    u32.SetCursorPos(sx, sy)
    ax = max(0, min(65535, int((sx - vx) * 65535 / max(1, vw - 1))))
    ay = max(0, min(65535, int((sy - vy) * 65535 / max(1, vh - 1))))
    inp = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=MOUSEINPUT(
                ax,
                ay,
                0,
                MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                0,
                None,
            )
        ),
    )
    u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def send_click(
    screen_x: int,
    screen_y: int,
    *,
    button: str = "left",
    hold: float = 0.08,
    double: bool = False,
    backend: str = "scan",
) -> None:
    if is_stop_requested():
        raise StoppedByUser(get_stop_reason())
    if backend == "pyautogui":
        pyautogui.moveTo(screen_x, screen_y)
        if not interruptible_sleep(0.06):
            raise StoppedByUser(get_stop_reason())
        for _ in range(2 if double else 1):
            if is_stop_requested():
                raise StoppedByUser(get_stop_reason())
            pyautogui.mouseDown(screen_x, screen_y, button=button)
            try:
                if not interruptible_sleep(hold):
                    raise StoppedByUser(get_stop_reason())
            finally:
                pyautogui.mouseUp(button=button)
        return

    u32 = getattr(_facade(), "user32", user32)
    _move_cursor_abs(screen_x, screen_y)
    if not interruptible_sleep(0.08):
        raise StoppedByUser(get_stop_reason())
    # Micro-mouvement relatif (dx=+1/-1) pour reveiller l'acquisition DirectInput8 en mode fenetre
    for rdx in (1, -1):
        if is_stop_requested():
            raise StoppedByUser(get_stop_reason())
        inp_rel = INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(rdx, 0, 0, MOUSEEVENTF_MOVE, 0, None)))
        u32.SendInput(1, ctypes.byref(inp_rel), ctypes.sizeof(INPUT))
        if not interruptible_sleep(0.015):
            raise StoppedByUser(get_stop_reason())
    down_flag = MOUSEEVENTF_LEFTDOWN if button == "left" else MOUSEEVENTF_RIGHTDOWN
    up_flag = MOUSEEVENTF_LEFTUP if button == "left" else MOUSEEVENTF_RIGHTUP

    clicks = 2 if double else 1
    for i in range(clicks):
        if is_stop_requested():
            raise StoppedByUser(get_stop_reason())
        inp_down = INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, down_flag, 0, None)))
        inp_up = INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, up_flag, 0, None)))
        u32.SendInput(1, ctypes.byref(inp_down), ctypes.sizeof(INPUT))
        try:
            if not interruptible_sleep(hold):
                raise StoppedByUser(get_stop_reason())
        finally:
            u32.SendInput(1, ctypes.byref(inp_up), ctypes.sizeof(INPUT))
        if i + 1 < clicks and not interruptible_sleep(0.08):
            raise StoppedByUser(get_stop_reason())


def send_scroll(
    clicks: int,
    screen_x: int | None = None,
    screen_y: int | None = None,
    backend: str = "scan",
) -> None:
    """Envoie un defilement molette souris (positif = haut, negatif = bas)."""
    if is_stop_requested():
        raise StoppedByUser(get_stop_reason())
    wheel_delta = 120
    delta = int(clicks) * wheel_delta
    if backend == "pyautogui":
        if screen_x is not None and screen_y is not None:
            pyautogui.moveTo(screen_x, screen_y)
            if not interruptible_sleep(0.06):
                raise StoppedByUser(get_stop_reason())
        pyautogui.scroll(delta)
        return

    u32 = getattr(_facade(), "user32", user32)
    if screen_x is not None and screen_y is not None:
        _move_cursor_abs(screen_x, screen_y)
        if not interruptible_sleep(0.06):
            raise StoppedByUser(get_stop_reason())
    mouse_data = wintypes.DWORD(delta & 0xFFFFFFFF)
    inp = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, mouse_data, MOUSEEVENTF_WHEEL, 0, None)),
    )
    u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def release_all_inputs() -> int:
    """Relache toutes les touches connues et les boutons souris (securite apres arret d'urgence)."""
    u32 = getattr(_facade(), "user32", user32)
    events = 0
    for sc, ext in sorted(set(SCANCODES.values())):
        _send_scan_key(sc, ext, key_up=True)
        events += 1
    for up_flag in (MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTUP):
        inp = INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, up_flag, 0, None)))
        u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        events += 1
    return events


# --- Fenêtres Windows ---

def _get_process_basename(pid: int) -> str:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name.lower()
        return ""
    finally:
        kernel32.CloseHandle(hproc)


def find_kotor2_window() -> dict[str, Any] | None:
    matches: list[dict[str, Any]] = []

    def _cb(hwnd: int, _extra: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd) or ""
            if not title:
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            exe = _get_process_basename(pid)
            if exe != "swkotor2.exe":
                return True
            c_left, c_top, c_right, c_bottom = win32gui.GetClientRect(hwnd)
            w = c_right - c_left
            h = c_bottom - c_top
            if w > 100 and h > 100:
                sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
                matches.append(
                    {
                        "hwnd": hwnd,
                        "foreground": win32gui.GetForegroundWindow() == hwnd,
                        "pid": pid,
                        "exe": exe,
                        "title": title,
                        "left": sx,
                        "top": sy,
                        "width": w,
                        "height": h,
                    }
                )
        except Exception:
            pass
        finally:
            ctypes.windll.kernel32.SetLastError(0)
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return matches[0] if matches else None


def focus_kotor2(win: dict[str, Any] | None = None) -> dict[str, Any]:
    find_fn = getattr(_facade(), "find_kotor2_window", find_kotor2_window)
    w = win or find_fn()
    if w is None:
        raise RuntimeError("Fenêtre KotOR 2 introuvable. Lancer le jeu d'abord.")
    hwnd = w["hwnd"]
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    if win32gui.GetForegroundWindow() == hwnd:
        return w
    try:
        win32gui.BringWindowToTop(hwnd)
    except Exception:
        pass
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        if is_stop_requested():
            raise StoppedByUser(get_stop_reason())
        _send_scan_key(0x38, False, False)
        _send_scan_key(0x38, False, True)
        time.sleep(0.05)
        win32gui.SetForegroundWindow(hwnd)
    time.sleep(0.25)
    if win32gui.GetForegroundWindow() != hwnd:
        raise RuntimeError("KotOR 2 n'a pas le focus. Entrée annulée.")
    return w


# --- Routage bas niveau compatible avec une instance active de kotor2_driver_server (:8081) ---

def resolve_remote_url(remote_arg: str = "auto", *, require_server: bool = False) -> str | None:
    # Inherited by every relay subprocess, including specialist controllers.
    require_server = require_server or os.environ.get("KOTOR2_REQUIRE_DRIVER") == "1"
    val = (remote_arg or "auto").strip()
    if val.lower() in ("none", "local", "off", "0"):
        if require_server:
            raise RuntimeError("Serveur pilote :8081 requis (mode local non autorisé).")
        return None
    default_url = getattr(_facade(), "DEFAULT_SERVER_URL", DEFAULT_SERVER_URL)
    url = default_url if val.lower() == "auto" else val.rstrip("/")
    try:
        r = requests.get(f"{url}/health", timeout=1.0)
        if r.status_code == 200:
            if require_server:
                data = r.json() if r.content else {}
                if not isinstance(data, dict) or data.get("service") != "kotor2-driver":
                    raise RuntimeError(f"Réponse inattendue du pilote sur {url}")
                if data.get("desktop_ok") is not True:
                    raise RuntimeError(f"Serveur KotOR 2 Driver sur {url} joignable mais desktop_ok=False")
                if data.get("hotkey_watcher_active") is not True:
                    raise RuntimeError(f"Surveillance F12/Pause inactive sur {url}")
            return url
        if require_server or val.lower() != "auto":
            raise RuntimeError(f"Serveur KotOR 2 Driver sur {url} a répondu HTTP {r.status_code}")
    except RuntimeError:
        raise
    except Exception:
        if require_server or val.lower() != "auto":
            raise RuntimeError(f"Serveur KotOR 2 Driver injoignable sur {url}")
    return None


def do_press(
    key: str,
    *,
    hold: float = 0.08,
    repeat: int = 1,
    delay: float = 0.12,
    backend: str = "scan",
    remote_url: str | None = None,
) -> None:
    if is_stop_requested():
        raise StoppedByUser(get_stop_reason())
    if remote_url:
        r = requests.post(
            f"{remote_url}/press",
            json={"key": key, "hold": hold, "repeat": repeat, "delay": delay, "backend": backend},
            timeout=max(15.0, hold * repeat + 10.0),
        )
        if r.status_code == 423:
            raise StoppedByUser(get_stop_reason())
        r.raise_for_status()
        return
    drv = _facade()
    (drv.focus_kotor2 if drv else focus_kotor2)()
    send_fn = drv.send_key if drv else send_key
    for i in range(repeat):
        if is_stop_requested():
            raise StoppedByUser(get_stop_reason())
        send_fn(key, duration=hold, backend=backend)
        if i + 1 < repeat and not interruptible_sleep(delay):
            raise StoppedByUser(get_stop_reason())


def do_type_text(
    text: str,
    *,
    delay: float = 0.05,
    clear_first: bool = False,
    backend: str = "scan",
    remote_url: str | None = None,
) -> dict[str, Any]:
    """Saisit du texte (ex: nom du personnage) dans la fenetre KotOR 2, interruptible a chaque touche."""
    if is_stop_requested():
        return {"ok": False, "stopped": True, "stop_reason": get_stop_reason(), "typed": "", "length": 0, "backend": backend}
    drv = _facade()
    press_fn = drv.do_press if drv else do_press
    if remote_url:
        r = requests.post(
            f"{remote_url}/type_text",
            json={"text": text, "delay": delay, "clear_first": clear_first, "backend": backend},
            timeout=max(15.0, len(text) * (delay + 0.1) + 10.0),
        )
        if r.status_code == 423:
            data = r.json() if r.content else {}
            data.setdefault("ok", False)
            data.setdefault("stopped", True)
            data.setdefault("stop_reason", get_stop_reason())
            return data
        if r.status_code == 404:
            cleared = 0
            typed_chars: list[str] = []
            try:
                if clear_first:
                    for _ in range(24):
                        if is_stop_requested():
                            raise StoppedByUser(get_stop_reason())
                        press_fn("backspace", hold=0.03, repeat=1, delay=0.02, backend=backend, remote_url=remote_url)
                        cleared += 1
                        if not interruptible_sleep(0.02):
                            raise StoppedByUser(get_stop_reason())
                for ch in str(text):
                    if is_stop_requested():
                        raise StoppedByUser(get_stop_reason())
                    if ch == " ":
                        key = "space"
                    elif ch == "-":
                        key = "minus"
                    elif ch.isalnum() and ch.lower() in SCANCODES:
                        key = ch.lower()
                    else:
                        continue
                    press_fn(key, hold=0.04, backend=backend, remote_url=remote_url)
                    typed_chars.append(ch)
                    if not interruptible_sleep(max(0.01, float(delay))):
                        raise StoppedByUser(get_stop_reason())
            except StoppedByUser as exc:
                return {
                    "ok": False,
                    "stopped": True,
                    "stop_reason": str(exc) or get_stop_reason(),
                    "cleared": cleared,
                    "typed": "".join(typed_chars),
                    "length": len(typed_chars),
                    "backend": backend,
                    "fallback": "press",
                }
            return {"ok": True, "typed": text, "length": len(text), "backend": backend, "fallback": "press"}
        r.raise_for_status()
        return r.json()

    (drv.focus_kotor2 if drv else focus_kotor2)()
    send_k = drv.send_key if drv else send_key
    cleared = 0
    typed_chars_local: list[str] = []
    try:
        if clear_first:
            for _ in range(24):
                if is_stop_requested():
                    raise StoppedByUser(get_stop_reason())
                send_k("backspace", duration=0.03, backend=backend)
                cleared += 1
                if not interruptible_sleep(0.02):
                    raise StoppedByUser(get_stop_reason())
        for ch in str(text):
            if is_stop_requested():
                raise StoppedByUser(get_stop_reason())
            if ch == " ":
                send_k("space", duration=0.04, backend=backend)
                typed_chars_local.append(ch)
            elif ch == "-":
                send_k("minus", duration=0.04, backend=backend)
                typed_chars_local.append(ch)
            elif ch.isalnum():
                low = ch.lower()
                if low not in SCANCODES:
                    continue
                if ch.isupper() and backend != "pyautogui":
                    sc_shift, _ = SCANCODES["lshift"]
                    sc_key, ext = SCANCODES[low]
                    _send_scan_key(sc_shift, False, key_up=False)
                    try:
                        time.sleep(0.02)
                        if is_stop_requested():
                            raise StoppedByUser(get_stop_reason())
                        _send_scan_key(sc_key, ext, key_up=False)
                        try:
                            time.sleep(0.04)
                        finally:
                            _send_scan_key(sc_key, ext, key_up=True)
                        time.sleep(0.02)
                    finally:
                        _send_scan_key(sc_shift, False, key_up=True)
                elif backend == "pyautogui":
                    pyautogui.write(ch)
                else:
                    send_k(low, duration=0.04, backend=backend)
                typed_chars_local.append(ch)
            if not interruptible_sleep(max(0.01, float(delay))):
                raise StoppedByUser(get_stop_reason())
    except StoppedByUser as exc:
        return {
            "ok": False,
            "stopped": True,
            "stop_reason": str(exc) or get_stop_reason(),
            "cleared": cleared,
            "typed": "".join(typed_chars_local),
            "length": len(typed_chars_local),
            "backend": backend,
        }
    return {"ok": True, "typed": text, "length": len(text), "backend": backend}


def do_click(
    x: float,
    y: float,
    *,
    norm: bool = False,
    button: str = "left",
    hold: float = 0.08,
    double: bool = False,
    backend: str = "scan",
    remote_url: str | None = None,
) -> dict[str, Any]:
    if is_stop_requested():
        return {"ok": False, "stopped": True, "stop_reason": get_stop_reason()}
    if remote_url:
        r = requests.post(
            f"{remote_url}/click",
            json={
                "x": x,
                "y": y,
                "norm": norm,
                "button": button,
                "hold": hold,
                "double": double,
                "backend": backend,
            },
            timeout=15.0,
        )
        if r.status_code == 423:
            data = r.json() if r.content else {}
            data.setdefault("ok", False)
            data.setdefault("stopped", True)
            data.setdefault("stop_reason", get_stop_reason())
            return data
        r.raise_for_status()
        return r.json()
    drv = _facade()
    win = (drv.focus_kotor2 if drv else focus_kotor2)()
    w_px = int(win.get("width") or 0)
    h_px = int(win.get("height") or 0)
    cx = int(round(x * w_px)) if norm else int(round(x))
    cy = int(round(y * h_px)) if norm else int(round(y))
    if w_px <= 0 or h_px <= 0 or cx < 0 or cy < 0 or cx >= w_px or cy >= h_px:
        return {
            "ok": False,
            "error": "OUT_OF_WINDOW_BOUNDS",
            "client": [cx, cy],
            "window": [w_px, h_px],
        }
    sx, sy = win["left"] + cx, win["top"] + cy
    try:
        (drv.send_click if drv else send_click)(sx, sy, button=button, hold=hold, double=double, backend=backend)
    except StoppedByUser as exc:
        return {"ok": False, "stopped": True, "stop_reason": str(exc) or get_stop_reason()}
    return {"ok": True, "client": [cx, cy], "screen": [sx, sy], "button": button, "double": double}


def do_scroll(
    clicks: int,
    x: float | None = None,
    y: float | None = None,
    backend: str = "scan",
    remote_url: str | None = None,
    *,
    norm: bool = False,
) -> dict[str, Any]:
    """Defile la molette souris dans la fenetre KotOR 2 (listes equipement/dons/pouvoirs)."""
    if is_stop_requested():
        return {"ok": False, "stopped": True, "stop_reason": get_stop_reason(), "clicks": int(clicks)}
    if remote_url:
        r = requests.post(
            f"{remote_url}/scroll",
            json={
                "clicks": int(clicks),
                "x": x,
                "y": y,
                "norm": norm,
                "backend": backend,
            },
            timeout=15.0,
        )
        if r.status_code == 423:
            data = r.json() if r.content else {}
            data.setdefault("ok", False)
            data.setdefault("stopped", True)
            data.setdefault("stop_reason", get_stop_reason())
            return data
        if r.status_code == 404:
            return {
                "ok": False,
                "skipped": True,
                "status_code": 404,
                "clicks": int(clicks),
                "error": "Endpoint /scroll indisponible sur serveur v2.0",
            }
        r.raise_for_status()
        return r.json()
    drv = _facade()
    win = (drv.focus_kotor2 if drv else focus_kotor2)()
    w_px = int(win.get("width") or 0)
    h_px = int(win.get("height") or 0)
    cx: int | None = None
    cy: int | None = None
    sx: int | None = None
    sy: int | None = None
    if x is not None and y is not None:
        cx = int(round(x * w_px)) if norm else int(round(x))
        cy = int(round(y * h_px)) if norm else int(round(y))
        if w_px <= 0 or h_px <= 0 or cx < 0 or cy < 0 or cx >= w_px or cy >= h_px:
            return {
                "ok": False,
                "error": "OUT_OF_WINDOW_BOUNDS",
                "clicks": int(clicks),
                "client": [cx, cy],
                "window": [w_px, h_px],
            }
        sx, sy = win["left"] + cx, win["top"] + cy
    if is_stop_requested():
        return {"ok": False, "stopped": True, "stop_reason": get_stop_reason(), "clicks": int(clicks)}
    (drv.send_scroll if drv else send_scroll)(int(clicks), sx, sy, backend=backend)
    return {
        "ok": True,
        "clicks": int(clicks),
        "client": [cx, cy] if cx is not None and cy is not None else None,
        "screen": [sx, sy] if sx is not None and sy is not None else None,
        "backend": backend,
    }


def do_capture(
    *,
    grid: bool = False,
    focus: bool = False,
    remote_url: str | None = None,
) -> Image.Image:
    if remote_url:
        r = requests.get(
            f"{remote_url}/capture",
            params={"grid": "1" if grid else "0", "focus": "1" if focus else "0"},
            timeout=15.0,
        )
        if r.status_code == 404:
            detail = ""
            try:
                body = r.json() if r.content else {}
                if isinstance(body, dict):
                    detail = str(body.get("error") or "").strip()
            except Exception:
                detail = ""
            if detail:
                raise RuntimeError(f"{detail} (HTTP 404 sur {remote_url}/capture)")
            raise RuntimeError(f"Fenêtre KotOR 2 introuvable (HTTP 404 sur {remote_url}/capture)")
        r.raise_for_status()
        return Image.open(io.BytesIO(r.content)).convert("RGB")
    drv = _facade()
    find_fn = drv.find_kotor2_window if drv else find_kotor2_window
    focus_fn = drv.focus_kotor2 if drv else focus_kotor2
    win = find_fn()
    if win is None:
        raise RuntimeError("Fenêtre KotOR 2 introuvable.")
    if focus:
        focus_fn(win)
    if drv is not None and hasattr(drv, "capture_client"):
        return drv.capture_client(win, grid=grid)
    from driver._vision_ui import capture_client

    return capture_client(win, grid=grid)
