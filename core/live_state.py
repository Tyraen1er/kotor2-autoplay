"""Read-only view of the relay. The monitor has a separate launch and heartbeat file."""
from datetime import datetime, UTC
import json
import os
from pathlib import Path
import time

from core.paths import LOGS_DIR, RUNTIME_DIR

LAUNCH = RUNTIME_DIR / "monitor_launch.json"
SNAPSHOT = RUNTIME_DIR / "monitor.json"
REQUEST = RUNTIME_DIR / "monitor_request.json"


def publish(path, data):
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        for attempt in range(4):
            try:
                tmp.replace(path)
                return True
            except PermissionError:
                time.sleep(.015)
    except OSError:
        pass
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return False


def read(path):
    try:
        result = json.loads(path.read_text(encoding="utf-8-sig"))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def stamp(value):
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (ValueError, OSError, OverflowError):
        return 0


def alive(pid, since):
    import psutil
    try:
        return bool(pid and psutil.Process(int(pid)).create_time() <= since + 1)
    except (psutil.Error, ValueError, TypeError):
        return False


def mark_request(agent, active):
    # Only the campaign explicitly launched with the dashboard publishes this.
    publish(REQUEST, dict(run=os.environ.get("KOTOR2_MONITOR"), pid=os.getpid(),
                          agent=agent, active=active, at=time.time()))


def last_decision(path):
    try:
        with path.open("rb") as f:
            f.seek(max(0, f.seek(0, 2) - 32768))
            for line in reversed(f.read().splitlines()):
                try:
                    row = json.loads(line)
                    if row.get("type") == "decision":
                        return str(row.get("intent") or "")[:250]
                except (ValueError, AttributeError):
                    continue
    except OSError:
        pass
    return ""


def report(path, sid):
    try:
        body = path.read_text(encoding="utf-8-sig").split("```json", 1)[-1]
        data = json.JSONDecoder().raw_decode(body.lstrip())[0]
        if data.get("session_id") == sid:
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def ending(phase, code, stopped, last):
    status = last.get("status", "")
    if phase == "driver_fail":
        return "error", "Pilote du jeu indisponible sur le port 8081"
    if phase == "basalt_fail":
        return "error", "Le chargement de Mistral a échoué"
    if phase == "lost":
        return "error", "Le processus de campagne ou le lanceur a disparu"
    if code == 3:
        return "error", "Partie déjà ouverte · utiliser le choix 2"
    if code == 4:
        return "error", str(last.get("reason") or "Échec de la reprise du jeu")[:255]
    if code == 2:
        return "error", "Pilote indisponible ou campagne déjà en cours"
    if stopped or status == "STOPPED_BY_USER":
        return "stopped", "Arrêt demandé par l’utilisateur"
    if status == "MAX_HOPS_REACHED":
        return "error", "Limite du nombre de relais atteinte"
    if code or status in ("BLOCKED", "FAILED", "STUCK_FINAL", "ERROR", "ESCALATE_USER",
                          "BACKEND_ERROR", "ACTION_ERROR", "ABORT", "ABORTED", "GAME_NOT_RUNNING"):
        reason = str(last.get("reason") or last.get("summary_md") or "")
        prefix = status if status and status not in ("CONSULT", "CONTINUE", "OUT_OF_SCOPE") else ""
        return "error", " · ".join(filter(None, (prefix, reason)))[:255] or f"Échec du lancement · code {code}"
    if status in ("DONE", "COMPLETED", "FINISHED"):
        return "done", "Campagne terminée"
    return "stopped", status or "Fin de la campagne"


def snapshot(launch, logs=LOGS_DIR):
    runtime = logs / "runtime"
    now = time.time()
    since = launch["started"]
    phase = launch["phase"]
    relay = read(runtime / "relay_status.json")
    sid = relay.get("session_id", "")
    try:
        session_start = datetime.strptime(sid, "%Y%m%d_%H%M%S_%f").replace(tzinfo=UTC).timestamp()
    except (ValueError, TypeError, OSError):
        session_start = 0
    if session_start < since or stamp(relay.get("updated_at")) < since:
        sid = ""
    events = []
    objectives, last, intent = {}, {}, ""
    if sid:
        folder = logs / "sessions" / sid
        objectives = read(folder / "objectives.json")
        last = report(runtime / "latest_report.md", sid)
        intent = last_decision(folder / "player_actions.jsonl")
        for item in relay.get("events", []):
            if sid in Path(item.get("report_path") or "").parts:
                events.append({key: item.get(key) for key in
                               ("seq", "from_nest", "to_nest", "status", "created_at")})

    lock = read(runtime / "active_mistral_agent.lock")
    started = stamp(lock.get("acquired_at"))
    owner = lock.get("pid")
    agent = ""
    if started >= since and alive(owner, started):
        agent = lock.get("agent", "").split(":")[0]
    req = read(runtime / "monitor_request.json")
    thinking = bool(agent and req.get("active") and req.get("run") == launch["run"]
                    and req.get("pid") == owner and req.get("at", 0) >= started)
    try:
        stopped = (runtime / "stop.request").stat().st_mtime >= since
    except OSError:
        stopped = False

    if phase in ("begin", "handover", "new-game", "run"):
        if not alive(launch["pid"], launch["at"]) or (phase == "handover" and now - launch["at"] > 30):
            phase = "lost"
    if phase == "begin":
        state, reason = "starting", "Vérification du pilote et chargement de Mistral"
    elif phase == "handover":
        state, reason = "starting", "Personnage créé · lancement de la campagne"
    elif phase in ("new-game", "run"):
        if stopped:
            state, reason = "stopping", "Arrêt demandé · fin de l’action en cours"
        elif phase == "run" and launch.get("startup") and not sid:
            state, reason = "starting", launch["startup"]
        else:
            state, reason = "active", ""
    else:
        outcome = launch.get("outcome") or {}
        if outcome.get("status") and outcome["status"] != last.get("status"):
            last = outcome
        state, reason = ending(phase, launch.get("code"), stopped, last)
    if state != "active":
        agent, thinking = "", False
    return dict(at=now, run=launch["run"], state=state, reason=reason, phase=phase,
                agent=agent, thinking=thinking, since=req["at"] if thinking else started or launch["at"],
                session=sid, events=events[-6:], memory=relay.get("memory", {}) if sid else {},
                mission=objectives.get("mission", ""), goals=objectives.get("stack", [])[:4],
                question=str(last.get("question") or last.get("directive") or "")[:330], intent=intent)
