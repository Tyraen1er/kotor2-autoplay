"""launch_all.bat entry points. Keep the game CLI and its exit codes intact."""
import os
import subprocess
import sys
import time
from uuid import uuid4

from core.live_state import LAUNCH, RUNTIME_DIR, alive, publish, read, stamp


def begin():
    lock = read(RUNTIME_DIR / "active_campaign.lock")
    old = read(LAUNCH)
    if (alive(lock.get("pid"), stamp(lock.get("acquired_at"))) or
            (old.get("phase") in ("begin", "handover", "run", "new-game") and
             (old["phase"] != "handover" or time.time() - old["at"] < 30) and
             alive(old.get("pid"), old.get("at", 0)))):
        print("[INFO] Une campagne ou un lancement est deja en cours.")
        return 2
    now = time.time()
    data = dict(run=uuid4().hex, phase="begin", started=now, at=now, pid=os.getppid())
    if not publish(LAUNCH, data):
        print("[ATTENTION] Suivi indisponible.")
        return 0
    try:
        from core.window_layout import place
        place()
    except Exception as exc:
        print(f"[ATTENTION] Disposition indisponible : {exc}")
    try:
        with (RUNTIME_DIR / "monitor.log").open("a", encoding="utf-8") as log:
            subprocess.Popen([sys.executable, "-B", "-m", "core.live_view"],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    except Exception as exc:
        print(f"[ATTENTION] Suivi indisponible : {exc}")
    return 0


def main(args):
    command = args[0]
    if command == "begin":
        return begin()
    data = read(LAUNCH)
    track = data.get("pid") == os.getppid() and data.get("phase") in ("begin", "handover")
    if command in ("driver_fail", "basalt_fail"):
        if track:
            publish(LAUNCH, dict(data, phase=command, at=time.time(), code=1))
        return 1
    if track:
        os.environ["KOTOR2_MONITOR"] = data["run"]
        publish(LAUNCH, dict(data, phase=command, at=time.time(), pid=os.getpid()))
    code, outcome = 1, {}
    try:
        import autoplay
        code = autoplay.main(args, outcome=outcome)
        return code
    except Exception as exc:
        outcome.update(status=type(exc).__name__, reason=str(exc).split("\n")[0][:160])
        raise
    finally:
        if track and read(LAUNCH).get("run") == data["run"]:
            phase = "handover" if command == "new-game" and code == 0 else "end"
            publish(LAUNCH, dict(data, phase=phase, at=time.time(), code=code, outcome=outcome))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
