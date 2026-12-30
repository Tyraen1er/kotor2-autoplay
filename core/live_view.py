"""Independent local viewer. No network bridge, input events or model requests."""
from functools import lru_cache
import base64
import ctypes
import io
import tempfile
import time
import traceback

from core.live_state import LAUNCH, RUNTIME_DIR, SNAPSHOT, publish, read, snapshot
from core.paths import PROJECT_ROOT
from core.window_layout import TITLE, choose_screens, desktop, place

PAGE = PROJECT_ROOT / "nests/Organisateur/app/live.html"
SHOT = RUNTIME_DIR / "latest_shot.png"
TERMINAL = {"error", "stopped", "done"}


@lru_cache(maxsize=1)
def thumbnail(mtime):
    from PIL import Image
    with Image.open(SHOT) as image:
        image.thumbnail((600, 348))
        out = io.BytesIO()
        image.convert("RGB").save(out, "JPEG", quality=78)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def view(browser, profile, area):
    # Chromium uses logical pixels at creation. Win32 then applies the exact work area.
    scale = ctypes.windll.user32.GetDpiForSystem() / 96
    x, y, w, h = [round(n / scale) for n in area]
    url = PAGE.as_uri() + "?desktop=1"
    context = browser.launch_persistent_context(
        profile, headless=False, no_viewport=True, ignore_default_args=["--enable-automation"],
        args=["--app=" + url, "--disable-gpu", "--disable-background-timer-throttling",
              "--disable-renderer-backgrounding", "--no-first-run",
              f"--window-position={x+10},{y+10}", f"--window-size={w-20},{h-20}"])
    try:
        # Some Chromium versions also open a blank tab with the persistent context.
        for _ in range(50):
            for page in context.pages:
                if page.url == url:
                    page.wait_for_function("() => typeof window.render === 'function'", timeout=5000)
                    page.evaluate("title => document.title = title", TITLE)
                    # Ensure the correct monitor even if the native frame title is delayed.
                    client = context.new_cdp_session(page)
                    wid = client.send("Browser.getWindowForTarget")["windowId"]
                    client.send("Browser.setWindowBounds", dict(windowId=wid, bounds=dict(
                        left=x, top=y, width=w, height=h)))
                    for other in context.pages:
                        if other != page and other.url == "about:blank":
                            other.close()
                    return page
            if context.pages:
                context.pages[0].wait_for_timeout(100)
            else:
                time.sleep(.1)
        raise RuntimeError("Fenêtre de suivi introuvable")
    except Exception:
        context.close()
        raise


def follow(page=None):
    run, placed, final, last_shot = None, set(), None, None
    while True:
        try:
            launch = read(LAUNCH)
            if launch and run != launch["run"]:
                run, placed, final, last_shot = launch["run"], set(), None, None
                if page:
                    page.evaluate("() => window.shot('')")
            if launch and not final and (time.time() - launch["started"] < 20 or launch["phase"] == "begin"):
                try:
                    place(viewer=bool(page), placed=placed)
                except (OSError, ValueError, KeyError):
                    traceback.print_exc()
            if launch and not final:
                data = snapshot(launch)
                publish(SNAPSHOT, data)
                if page:
                    page.evaluate("s => window.render(s)", data)
                    try:
                        changed = SHOT.stat().st_mtime
                        if changed >= launch["started"] and changed != last_shot:
                            page.evaluate("src => window.shot(src)", thumbnail(changed))
                            last_shot = changed
                    except (OSError, ImportError):
                        pass
                if data["state"] in TERMINAL:
                    final = data
                    if page:
                        place(viewer=True, alert=True)
            if final and page is None:
                return
        except Exception:
            traceback.print_exc()
        if page:
            if page.is_closed():
                page = None
                continue
            try:
                page.wait_for_timeout(1200)
            except Exception:
                page = None
        else:
            time.sleep(1.2)


def main():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    # Keep one observer between consecutive tests on this Windows desktop.
    ctypes.set_last_error(0)
    mutex = kernel.CreateMutexW(None, False, r"Local\Kotor2AutoplayMonitor")
    if not mutex or ctypes.get_last_error() == 183:
        return
    try:
        screens, windows = desktop()
        other = choose_screens(screens, windows)[1] if screens else None
        if other:
            from playwright.sync_api import sync_playwright
            with tempfile.TemporaryDirectory(prefix="k2_view_", ignore_cleanup_errors=True) as profile:
                with sync_playwright() as pw:
                    page = view(pw.chromium, profile, other)
                    try:
                        follow(page)
                    finally:
                        page.context.close()
            return
    except Exception:
        traceback.print_exc()
    # With one screen (or no Chromium), Trieste can still read the heartbeat.
    follow()


if __name__ == "__main__":
    main()
