"""Camera controls for the pilot. Use measured yaw, never substitute the actor's heading."""
from __future__ import annotations

from contextlib import contextmanager
import math
from pathlib import Path
import time

from PIL import Image, ImageDraw, ImageFont

from core.objectives import controlled


class CameraUnavailable(RuntimeError):
    pass


def delta(target, yaw):
    return (target - yaw + 180.) % 360. - 180.


def contact_sheet(frames):
    page = Image.new("RGB", (1024, 448), "#0d1826")
    draw = ImageDraw.Draw(page)
    font = ImageFont.load_default(size=17)
    for i, (heading, image) in enumerate(frames):
        x, y = 256 * (i % 4), 224 * (i // 4)
        shot = image.copy()
        shot.thumbnail((256, 192))
        page.paste(shot, (x + (256 - shot.width) // 2, y))
        draw.text((x+8, y+195), f"{i+1}   {heading % 360:.0f}°", font=font, fill="#7ae9cb")
    return page


class Camera:
    """Relative and absolute yaw in world degrees. A positive angle turns left."""
    def __init__(self, driver, remote_url=None):
        self.driver = driver
        self.remote_url = remote_url
        self.origin = None
        self.responses = []
        self.sign = 1
        self.log = []

    @staticmethod
    def safe(s):
        return (s.get("telemetry_version") == "5" and controlled(s)
                and (s.get("gui_panels") or 0) < 4 and s.get("tick") is not None)

    @contextmanager
    def session(self):
        drv = self.driver
        if drv.is_stop_requested():
            raise CameraUnavailable("STOPPED_BY_USER")
        start = drv.read_game_state()
        if not self.safe(start):
            raise CameraUnavailable("CAMERA_UNSAFE_CONTEXT")
        self.require_focus()
        self.origin = start
        lifted = False
        try:
            if start["paused"]:
                frame = drv.do_capture(focus=False, remote_url=self.remote_url)
                if (drv.detect_ui_mode(start, frame) != "HUD_INGAME"
                        or drv.locate_popup_ok_1024(frame) is not None):
                    raise CameraUnavailable("CAMERA_UNSAFE_CONTEXT")
                current = drv.read_game_state()
                if (not self.safe(current) or not current["paused"] or current["module"] != start["module"]
                        or drv.is_stop_requested()):
                    raise CameraUnavailable("CAMERA_SCENE_CHANGED")
                self.require_focus()
                drv._set_pause(current, False, "scan", self.remote_url)
                lifted = True
            yield
        finally:
            if lifted and not drv.is_stop_requested():
                end = drv.read_game_state()
                if self.safe(end) and not end["paused"] and end["module"] == start["module"]:
                    self.require_focus()
                    drv._set_pause(end, True, "scan", self.remote_url)

    def observe(self):
        drv = self.driver
        if drv.is_stop_requested():
            raise CameraUnavailable("STOPPED_BY_USER")
        s = drv.read_game_state()
        if not self.safe(s) or s["pause_mask"] != 0:
            raise CameraUnavailable("CAMERA_UNSAFE_CONTEXT")
        if s.get("camera_yaw_deg") is None or s.get("tick") is None:
            raise CameraUnavailable("CAMERA_UNAVAILABLE")
        if any(s.get(k) is None or not math.isfinite(s[k]) for k in ("x", "y", "camera_yaw_deg")):
            raise CameraUnavailable("CAMERA_BAD_READING")
        if any(self.origin.get(k) is None for k in ("x", "y")):
            raise CameraUnavailable("CAMERA_BAD_READING")
        if (s["module"] != self.origin["module"]
                or math.hypot(s["x"] - self.origin["x"], s["y"] - self.origin["y"]) > .12):
            raise CameraUnavailable("CAMERA_SCENE_CHANGED")
        return s

    def require_focus(self):
        if self.remote_url:
            import requests
            response = requests.get(self.remote_url.rstrip("/") + "/status", timeout=1.5)
            response.raise_for_status()
            win = response.json().get("window")
        else:
            win = self.driver.find_kotor2_window()
        if not win or win.get("foreground") is not True:
            raise CameraUnavailable("CAMERA_FOCUS_LOST")

    def settled(self, previous):
        drv = self.driver
        deadline = time.monotonic() + 1.8
        last = None
        while time.monotonic() < deadline:
            if not drv.interruptible_sleep(.06):
                raise CameraUnavailable("STOPPED_BY_USER")
            gs = self.observe()
            if 0 < (gs["tick"] - previous) % 2**32 < 2**31:
                previous = gs["tick"]
                if last is not None and abs(delta(gs["camera_yaw_deg"], last)) <= 1.5:
                    return gs
                last = gs["camera_yaw_deg"]
        raise CameraUnavailable("CAMERA_UNSTABLE")

    def face(self, target):
        if not math.isfinite(target):
            raise ValueError("Invalid heading")
        with self.session():
            return self._face(target)

    def _pulse(self, angle):
        # A tap can stay entirely in the acceleration phase. Reuse measured
        # pulses of similar amplitude across views instead of the last speed.
        hold = angle / 155.
        if self.responses:
            nearby = sorted(self.responses, key=lambda pair: abs(math.log(angle / pair[0])))
            first, seconds = nearby[0]
            slope = .7
            for other, duration in nearby[1:]:
                if abs(math.log(other / first)) > .35:
                    slope = min(1., max(.5, math.log(duration / seconds) / math.log(other / first)))
                    break
            hold = seconds * (angle / first) ** slope
        return min(.55, max(.035, hold))

    def _face(self, target):
        gs = self.observe()
        for attempt in range(7):
            yaw = gs["camera_yaw_deg"]
            diff = delta(target, yaw)
            if abs(diff) <= 4.:
                return yaw
            if attempt == 6:
                break
            key = "a" if diff * self.sign > 0 else "d"
            hold = self._pulse(abs(diff))
            self.require_focus()
            self.driver.do_press(key, hold=hold, remote_url=self.remote_url)
            gs = self.settled(gs["tick"])
            change = delta(gs["camera_yaw_deg"], yaw)
            self.log.append(dict(key=key, hold=round(hold, 3), target=round(target, 1),
                                 before=yaw, after=gs["camera_yaw_deg"]))
            if abs(change) >= .3:
                self.sign = 1 if (change > 0) == (key == "a") else -1
                self.responses.append((abs(change), hold))
            elif abs(delta(target, gs["camera_yaw_deg"])) > 4.:
                raise CameraUnavailable("CAMERA_NO_ROTATION")
        raise CameraUnavailable("CAMERA_NOT_ALIGNED")

    def rotate(self, steps):
        if type(steps) is not int or not -8 <= steps <= 8:
            raise ValueError("Expected -8 to 8 steps of 45 degrees")
        with self.session():
            start = self.observe()["camera_yaw_deg"]
            yaw = start
            for n in range(1, abs(steps)+1):
                yaw = self._face(start + math.copysign(n * 45, steps))
            return yaw

    def panorama(self, output: Path):
        """Collect eight views in one image under a single pause guard."""
        with self.session():
            return self._sweep(output)

    def _sweep(self, output):
        frames = []
        start = self.observe()["camera_yaw_deg"]
        restore = True
        try:
            for i in range(8):
                if i:
                    self._face(start + 45 * i)
                before = self.observe()
                self.require_focus()
                frame = self.driver.do_capture(focus=False, remote_url=self.remote_url)
                if (self.driver.detect_ui_mode(before, frame) != "HUD_INGAME"
                        or self.driver.locate_popup_ok_1024(frame) is not None):
                    raise CameraUnavailable("CAMERA_UNSAFE_CONTEXT")
                after = self.observe()
                if (abs(delta(after["camera_yaw_deg"], before["camera_yaw_deg"])) > 2
                        or abs(delta(start+45*i, after["camera_yaw_deg"])) > 4):
                    raise CameraUnavailable("CAMERA_DRIFT")
                frames.append((after["camera_yaw_deg"], frame))
        except CameraUnavailable as exc:
            restore = str(exc) in ("CAMERA_DRIFT", "CAMERA_NOT_ALIGNED")
            raise
        except Exception:
            restore = False
            raise
        finally:
            # Do not override a loss of control, even to restore the previous angle.
            if restore and frames and self.log and not self.driver.is_stop_requested():
                self._face(start)
        output.parent.mkdir(exist_ok=True, parents=True)
        contact_sheet(frames).save(output)
        return [heading for heading, _ in frames]
