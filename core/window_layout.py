"""Position Windows Terminal and the read-only dashboard in physical pixels."""
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / "config/window_layout.json"
TITLE = "KotOR II · Réseau des nids"
TERMINALS = ("CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass")
GAME = "Star Wars: Knights of the Old Republic II: The Sith Lords"


class Monitor(c.Structure):
    _fields_ = [("size", w.DWORD), ("box", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]


def coords(r):
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def desktop():
    user = c.WinDLL("user32", use_last_error=True)
    # This process is independent of the driver, including its DPI settings.
    user.SetThreadDpiAwarenessContext(c.c_void_p(-4))
    screens, windows = [], []

    @c.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, c.POINTER(w.RECT), w.LPARAM)
    def screen(handle, _, rect, data):
        m = Monitor()
        m.size = c.sizeof(m)
        if user.GetMonitorInfoW(w.HANDLE(handle), c.byref(m)):
            screens.append((not (m.flags & 1), coords(m.work)))
        return 1

    @c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def window(handle, _):
        h = w.HWND(handle)
        if not user.IsWindowVisible(h) or user.IsIconic(h):
            return 1
        buf = c.create_unicode_buffer(256)
        user.GetClassNameW(h, buf, len(buf))
        cls = buf.value
        if cls in (*TERMINALS, "Render Window", "Chrome_WidgetWin_1"):
            user.GetWindowTextW(h, buf, len(buf))
            rect = w.RECT()
            if user.GetWindowRect(h, c.byref(rect)):
                windows.append((cls, buf.value, coords(rect), handle))
        return 1

    user.EnumDisplayMonitors(None, None, screen, 0)
    user.EnumWindows(window, 0)
    return [area for _, area in sorted(screens)], windows


def choose_screens(screens, windows):
    """Use the game as anchor. A missing second display must not obscure the game."""
    play = screens[0]
    for cls, title, (x, y, width, height), _ in windows:
        if cls == "Render Window" and title == GAME:
            for left, top, w_, h_ in screens:
                if left <= x + width / 2 < left + w_ and top <= y + height / 2 < top + h_:
                    play = (left, top, w_, h_)
    other = next((s for s in screens if s != play), None)
    return play, other


def scale(rect, reference, work):
    x, y, width, height = rect
    left, top, w_, h_ = work
    sx, sy = w_ / reference[0], h_ / reference[1]
    width, height = min(w_, round(width * sx)), min(h_, round(height * sy))
    return (left + max(0, min(w_ - width, round(x * sx))),
            top + max(0, min(h_ - height, round(y * sy))), width, height)


def targets(cfg, screens, windows, viewer=False):
    if not screens:
        return
    play, other = choose_screens(screens, windows)
    for name, rect in cfg["terminals"].items():
        matches = [h for cls, title, _, h in windows if cls in TERMINALS and title == name]
        if len(matches) == 1:
            yield name, matches[0], scale(rect, cfg["work_area"], play)
    if viewer and other:
        matches = [h for cls, title, _, h in windows
                   if cls == "Chrome_WidgetWin_1" and title.startswith(TITLE)]
        if len(matches) == 1:
            yield TITLE, matches[0], other


def place(*, viewer=False, placed=None, alert=False):
    """Move each unambiguous window once. Never activate, resize or move the game."""
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    screens, windows = desktop()
    user = c.windll.user32
    if placed is None:
        placed = set()
    for name, handle, rect in targets(cfg, screens, windows, viewer):
        if (alert and name != TITLE) or handle in placed:
            continue
        h = w.HWND(handle)
        if user.IsZoomed(h):
            user.ShowWindow(h, 4)  # SW_SHOWNOACTIVATE
        # Only the dashboard may come to the front, always without taking focus.
        flags = 0x0010 | 0x0200  # SWP_NOACTIVATE | SWP_NOOWNERZORDER
        if name != TITLE:
            flags |= 0x0004  # SWP_NOZORDER
        if user.SetWindowPos(h, None, *rect, flags):
            placed.add(handle)
    return placed
