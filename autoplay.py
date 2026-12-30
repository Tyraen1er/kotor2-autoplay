"""Main CLI entrypoint for Kotor2-autoplay."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from core.basalt_manager import (
    SingleAgentLock,
    get_memory_telemetry,
    start_basalt_server,
    stop_basalt_server,
)
from core.paths import (
    ALL_NESTS,
    BASALT_CONFIG_PATH,
    BASALT_EXE,
    CLOUDSAVES_DIR,
    DRIVER_URL,
    KOTOR2_EXE,
    NESTS_DIR,
    SPECIALIST_NESTS,
    STOP_REQUEST_PATH,
    SUPPORT_NESTS,
    ensure_pykotor_path,
    ensure_runtime_dirs,
)
from core.relay import SequentialRelayOrchestrator
from core.specialist_runner import load_nest_tools

V5_SWKOTOR2_SHA256 = "F0652A42B30A9AA21F7B4FE3D1F73CCBD305977C772BE998E583B13AF1970420"
V4_SWKOTOR2_SHA256 = "8CFAD5A33707E344744D0AE305E30AF7F2F6D5580DBDEF593709E6BE519D3864"
EXPECTED_SWKOTOR2_SHA256 = "8773379564F223F433909E5A763BE19C6AAA3E49EDFDD57ABEFD12E90FE2FE35"
LEGACY_V2_SWKOTOR2_SHA256 = "23494378F3BC3C8B36261DD87A79F1BE54667F1805DFBB0D30750BC46F1A821E"


def _has_ovpatch_section(path: Path) -> bool:
    try:
        head = path.read_bytes()[:4096]
        return b".ovpatch" in head
    except OSError:
        return False


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def cmd_doctor(_args: argparse.Namespace) -> int:
    ensure_runtime_dirs()
    ensure_pykotor_path()
    all_ok = True

    def report_check(label: str, ok: bool, detail: str = "") -> None:
        nonlocal all_ok
        if not ok:
            all_ok = False
        tag = "OK" if ok else "FAIL"
        suffix = f" — {detail}" if detail else ""
        print(f"[{tag}] {label}{suffix}")

    py_ok = sys.version_info >= (3, 11)
    report_check(
        "Python >= 3.11",
        py_ok,
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
    )

    for pkg in ("requests", "mss", "win32gui", "PIL", "pyautogui", "pykotor", "shapely", "psutil", "playwright.sync_api"):
        try:
            importlib.import_module(pkg)
            report_check(f"Import {pkg}", True)
        except Exception as exc:
            report_check(f"Import {pkg}", False, str(exc))

    if KOTOR2_EXE.is_file():
        actual_sha = _sha256_file(KOTOR2_EXE)
        has_ov = _has_ovpatch_section(KOTOR2_EXE)
        broken_v5 = actual_sha == "5E4ACFB97EF2F9A6BF773E8BA9746DAB318C99A72FAFAA263479BE91BCF4B34D"
        sha_ok = not broken_v5 and (actual_sha in (V5_SWKOTOR2_SHA256, V4_SWKOTOR2_SHA256,
                                                  EXPECTED_SWKOTOR2_SHA256, LEGACY_V2_SWKOTOR2_SHA256) or has_ov)
        if actual_sha == V5_SWKOTOR2_SHA256:
            variant = "telemetry_dev v5 + combat_log_all (cap caméra)"
        elif actual_sha == V4_SWKOTOR2_SHA256:
            variant = "telemetry_dev v4 + combat_log_all"
        elif actual_sha == EXPECTED_SWKOTOR2_SHA256:
            variant = "telemetry_dev v3 match"
        elif actual_sha == LEGACY_V2_SWKOTOR2_SHA256:
            variant = "telemetry_dev v2 match"
        elif broken_v5:
            variant = "ancienne v5 à remplacer, relevés figés sans saisie"
        elif has_ov:
            variant = ".ovpatch present"
        else:
            variant = "MISMATCH"
        report_check(
            "swkotor2.exe + .ovpatch",
            sha_ok,
            f"{actual_sha[:16]}... ({variant})",
        )
    else:
        report_check("swkotor2.exe + SHA-256", False, f"introuvable: {KOTOR2_EXE}")

    report_check(
        "Cloudsaves 50430446",
        CLOUDSAVES_DIR.is_dir(),
        str(CLOUDSAVES_DIR),
    )

    if BASALT_EXE.is_file() and BASALT_CONFIG_PATH.is_file():
        proc = subprocess.run(
            [str(BASALT_EXE), "config", "check", str(BASALT_CONFIG_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        detail = proc.stderr.strip() or proc.stdout.strip() or "config valide"
        report_check("basalt.exe config check", proc.returncode == 0, detail)
    else:
        report_check(
            "basalt.exe config check",
            False,
            f"exe={BASALT_EXE.is_file()} cfg={BASALT_CONFIG_PATH.is_file()}",
        )

    mem = get_memory_telemetry()
    mem_ok = mem.get("ram_total_mib") is not None
    report_check(
        "Telemetrie RAM/VRAM",
        mem_ok,
        (
            f"RAM {mem.get('ram_free_mib')}/{mem.get('ram_total_mib')} MiB libre | "
            f"VRAM {mem.get('vram_free_mib')}/{mem.get('vram_total_mib')} MiB libre"
        ),
    )

    for nest in ALL_NESTS:
        nest_dir = NESTS_DIR / nest
        report_check(f"Nid {nest}", nest_dir.is_dir(), str(nest_dir))

    for sup_nest in SUPPORT_NESTS:
        sup_dir = NESTS_DIR / sup_nest
        report_check(f"Nid support {sup_nest}", sup_dir.is_dir(), str(sup_dir))

    for spec_nest in SPECIALIST_NESTS:
        try:
            tools = load_nest_tools(spec_nest)
            report_check(
                f"TOOLS_REGISTRY {spec_nest}",
                len(tools) > 0,
                f"{len(tools)} outils: {', '.join(sorted(tools))}",
            )
        except Exception as exc:
            report_check(f"TOOLS_REGISTRY {spec_nest}", False, str(exc))

    print("-" * 60)
    if all_ok:
        print("STATUS: READY (OK)")
        return 0
    print("STATUS: NOT READY")
    return 1


_RUN_FAILURE_STATUSES = {
    "BACKEND_ERROR",
    "ACTION_ERROR",
    "ERROR",
    "FAILED",
    "ABORT",
    "ABORTED",
    "BLOCKED",
    "STUCK_FINAL",
    "ESCALATE_USER",
    "GAME_NOT_RUNNING",
}


def _notify_driver_stop_state(endpoint: str, payload: dict | None = None) -> bool:
    try:
        import requests

        r = requests.post(f"{DRIVER_URL.rstrip('/')}/{endpoint.lstrip('/')}", json=payload or {}, timeout=1.5)
        if r.status_code != 200:
            return False
        body = r.json()
        if not isinstance(body, dict) or body.get("ok") is not True:
            return False
        return endpoint != "resume" or body.get("stopped") is False
    except Exception:
        return False


def _check_driver_server_ready() -> tuple[bool, str]:
    try:
        import requests

        r = requests.get(f"{DRIVER_URL.rstrip('/')}/health", timeout=2.0)
        if r.status_code != 200:
            return False, f"HTTP {r.status_code}"
        body = r.json()
        if not isinstance(body, dict) or body.get("service") != "kotor2-driver":
            return False, "Réponse inattendue du pilote"
        if body.get("desktop_ok") is not True:
            return False, "Bureau interactif indisponible"
        if body.get("hotkey_watcher_active") is not True:
            return False, "Surveillance F12/Pause inactive"
        return True, "ok"
    except Exception as exc:
        return False, str(exc)


def _rearm_live_session_under_lock(allow_local_driver: bool) -> tuple[bool, str]:
    """Verifie le serveur pilote :8081 (sauf opt-in local) et rearme stop.request + /resume sous verrou."""
    srv_ok, srv_detail = _check_driver_server_ready()
    if not srv_ok and not allow_local_driver:
        return (
            False,
            f"Serveur pilote ({DRIVER_URL}) indisponible ({srv_detail}) : la surveillance F12/Pause est requise "
            "pour une session live (lancer start_driver_server.bat ou passer --allow-local-driver).",
        )
    if srv_ok:
        # Le serveur retire lui-même le signal après la fin des entrées en cours.
        if not _notify_driver_stop_state("resume") or STOP_REQUEST_PATH.is_file():
            return False, f"Echec du rearmement POST {DRIVER_URL}/resume."
    else:
        try:
            STOP_REQUEST_PATH.unlink(missing_ok=True)
        except OSError as exc:
            return False, f"Impossible de retirer {STOP_REQUEST_PATH}: {exc}"
    return True, "ok"


def _check_game_window_running(allow_local_driver: bool) -> tuple[bool, str]:
    """Verifie que la fenetre swkotor2.exe est ouverte avant de demarrer la boucle de jeu live."""
    try:
        import requests

        r = requests.get(f"{DRIVER_URL.rstrip('/')}/status", timeout=2.0)
        if r.status_code == 200:
            body = r.json()
            if isinstance(body, dict) and body.get("window"):
                return True, "ok"
            return (
                False,
                "Fenetre KotOR 2 introuvable : lancez le jeu et chargez une partie avant 'autoplay.py run' (ou utilisez 'autoplay.py new-game').",
            )
    except Exception as exc:
        if not allow_local_driver:
            return False, f"Impossible de verifier la fenetre KotOR 2 via {DRIVER_URL}/status : {exc}"
    if allow_local_driver:
        try:
            import driver.kotor2_driver as drv

            if drv.find_kotor2_window() is not None:
                return True, "ok"
            return (
                False,
                "Fenetre KotOR 2 introuvable en mode local : lancez le jeu avant 'autoplay.py run'.",
            )
        except Exception as exc:
            return False, str(exc)
    return False, "Fenetre KotOR 2 introuvable."


def _ensure_game_running_for_continue(allow_local_driver: bool) -> tuple[bool, str]:
    """Distinguer la fenêtre Steam, le menu et l'arrivée en partie."""
    import requests
    import driver.kotor2_driver as drv
    from driver.startup import resume, trace

    trace("begin", message="Vérification de la fenêtre KotOR 2.")
    stage = "DRIVER_UNAVAILABLE"
    try:
        if drv.is_stop_requested():
            return False, "STOPPED_BY_USER"
        remote_url = drv.resolve_remote_url("local" if allow_local_driver else "auto",
                                            require_server=not allow_local_driver)
        if remote_url:
            response = requests.get(f"{remote_url.rstrip('/')}/status", timeout=3.)
            response.raise_for_status()
            window = response.json()["window"]
        else:
            window = drv.find_kotor2_window()
        cold = not window
        if cold:
            stage = "LAUNCH_FAILED"
            trace("launch", message="Démarrage de KotOR 2 via Steam.")
            if drv.is_stop_requested():
                return False, "STOPPED_BY_USER"
            if remote_url:
                response = requests.post(f"{remote_url.rstrip('/')}/launch",
                                         json={"timeout": 60., "min_width": 800}, timeout=70)
                if response.status_code == 423:
                    return False, "STOPPED_BY_USER"
                if response.status_code == 504:
                    return False, "WINDOW_TIMEOUT · Steam lancé, fenêtre de jeu non détectée après 60 s."
                response.raise_for_status()
                result = response.json()
                window = result.get("window")
                cold = not result.get("already_running")
                if not window:
                    return False, "WINDOW_TIMEOUT · Le pilote n’a pas confirmé la fenêtre de jeu."
            else:
                os.startfile("steam://rungameid/208580")  # type: ignore[attr-defined]
                for _ in range(120):
                    if not drv.interruptible_sleep(.5):
                        return False, "STOPPED_BY_USER"
                    window = drv.find_kotor2_window()
                    if window and window.get("width", 0) >= 800:
                        break
                else:
                    return False, "WINDOW_TIMEOUT · Steam lancé, fenêtre de jeu non détectée après 60 s."
        trace("window", window={k: window.get(k) for k in ("pid", "width", "height", "foreground")}, cold=cold)
        stage = "RESUME_FAILED"
        return resume(drv, remote_url, cold=cold)
    except drv.StoppedByUser:
        return False, "STOPPED_BY_USER"
    except Exception as exc:
        if drv.is_stop_requested():
            return False, "STOPPED_BY_USER"
        message = {"DRIVER_UNAVAILABLE": "Pilote indisponible",
                   "LAUNCH_FAILED": "Échec du lancement Steam",
                   "RESUME_FAILED": "Fenêtre détectée, reprise interrompue"}[stage]
        return False, f"{stage} · {message} ({type(exc).__name__} {str(exc)[:155]})."


def cmd_run(args: argparse.Namespace) -> int:
    ensure_runtime_dirs()
    # Un --dry-run ne doit jamais effacer un vrai signal d'arret F12 ni toucher au serveur :8081 !
    if not args.dry_run:
        allow_local = bool(getattr(args, "allow_local_driver", False))
        with SingleAgentLock(agent_name="Organisateur:rearm"):
            ok_rearm, err_rearm = _rearm_live_session_under_lock(allow_local)
        if not ok_rearm:
            print(json.dumps({"ok": False, "status": "DRIVER_UNAVAILABLE", "error": err_rearm}, indent=2, ensure_ascii=False))
            return 2
        if getattr(args, "auto_launch", False):
            ok_win, err_win = _ensure_game_running_for_continue(allow_local)
        else:
            ok_win, err_win = _check_game_window_running(allow_local)
        if not ok_win:
            from driver.startup import trace
            status, sep, reason = err_win.partition(" · ")
            if err_win == "STOPPED_BY_USER":
                reason = "Arrêt demandé par l’utilisateur."
            elif not sep:
                status, reason = "GAME_NOT_RUNNING", err_win
            trace("end", status=status, message=reason)
            if getattr(args, "_outcome", None) is not None:
                args._outcome.update(status=status, reason=reason)
            print(json.dumps({"ok": False, "status": status, "error": reason}, indent=2, ensure_ascii=False))
            return 0 if status == "STOPPED_BY_USER" else 4
        if getattr(args, "auto_launch", False):
            from driver.startup import trace
            trace("ready", status=err_win)

    orch = SequentialRelayOrchestrator(
        backend_mode=args.backend,
        isolate_processes=not args.in_process,
        max_relay_hops=args.max_hops,
        max_player_steps=args.max_steps,
        dry_run=args.dry_run,
        continuous=args.continuous,
        mock_script_path=args.mock_script,
    )
    summary = orch.run(start_nest="Joueur", goal=args.goal or "")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    final_status = str(summary.get("status") or "").strip().upper()
    if getattr(args, "_outcome", None) is not None:
        args._outcome["status"] = final_status
    return 1 if final_status in _RUN_FAILURE_STATUSES else 0


def cmd_stop(_args: argparse.Namespace) -> int:
    ensure_runtime_dirs()
    STOP_REQUEST_PATH.write_text("cli:autoplay.py stop\n", encoding="utf-8")
    driver_notified = _notify_driver_stop_state("stop", {"reason": "cli:autoplay.py stop"})
    print(
        json.dumps(
            {
                "ok": True,
                "stop_request_path": str(STOP_REQUEST_PATH),
                "driver_locked": driver_notified,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def cmd_ask_nest(args: argparse.Namespace) -> int:
    orch = SequentialRelayOrchestrator(
        backend_mode=args.backend,
        isolate_processes=not args.in_process,
        max_relay_hops=1,
        dry_run=True,
        mock_script_path=args.mock_script,
    )
    summary = orch.run(
        start_nest=args.nest,
        question=args.question,
        single_turn=True,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def cmd_new_game(args: argparse.Namespace) -> int:
    from core.basalt_manager import build_backend
    from core.specialist_runner import load_nest_module

    ensure_runtime_dirs()
    chargen_mod = load_nest_module("Joueur", "content/chargen_controller.py")
    backend = build_backend(
        backend_mode=args.backend,
        mock_script_path=args.mock_script,
        default_nest="Joueur",
    )
    with SingleAgentLock(agent_name="Joueur:chargen"):
        if not args.dry_run:
            ok_rearm, err_rearm = _rearm_live_session_under_lock(bool(getattr(args, "allow_local_driver", False)))
            if not ok_rearm:
                print(json.dumps({"ok": False, "status": "DRIVER_UNAVAILABLE", "error": err_rearm}, indent=2, ensure_ascii=False))
                return 2
        controller = chargen_mod.CharacterCreationController(
            backend=backend,
            archetype=args.archetype,
            name=args.name,
            max_steps=args.max_steps,
            dry_run=args.dry_run,
        )
        result = controller.run()
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if getattr(args, "_outcome", None) is not None:
        args._outcome.update(status=result.get("status"), reason=str(result.get("error") or "")[:220])
    if result.get("status") == "ALREADY_IN_GAME":
        return 3
    return 0 if result.get("ok") else 1


def cmd_start_basalt(args: argparse.Namespace) -> int:
    result = start_basalt_server(
        config_path=Path(args.config) if args.config else BASALT_CONFIG_PATH,
        wait_ready_s=args.wait_s,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if "ready" in result:
        return 0 if result.get("ready") else 1
    return 0 if result.get("started") or result.get("already_running") else 1


def cmd_stop_basalt(_args: argparse.Namespace) -> int:
    result = stop_basalt_server()
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if not result.get("still_running") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autoplay.py",
        description="Orchestrateur sequentiel KotOR 2 Autoplay (Mistral-5-Nano / Basalt).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Verifie l'environnement, Basalt, KotOR 2 et les 9 nids.")
    p_doc.set_defaults(func=cmd_doctor)

    p_run = sub.add_parser("run", help="Lance la boucle de relais sequentielle a partir de Joueur.")
    p_run.add_argument("--backend", choices=["http", "mock", "opencode"], default="http")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--continuous", action="store_true", help="Campagne avec objectifs planifiés par le Resolveur et vérification après chaque étape.")
    p_run.add_argument("--max-hops", type=int, default=20)
    p_run.add_argument("--max-steps", type=int, default=8)
    p_run.add_argument("--in-process", action="store_true")
    p_run.add_argument("--mock-script", default=None)
    p_run.add_argument("--goal", default="")
    p_run.add_argument(
        "--allow-local-driver",
        action="store_true",
        help="Autorise explicitement le mode pilote local sans serveur :8081 (sans surveillance F12).",
    )
    p_run.add_argument(
        "--auto-launch",
        action="store_true",
        help="Si KotOR 2 est ferme, lance le jeu via Steam, passe les intros et charge la 1re sauvegarde.",
    )
    p_run.set_defaults(func=cmd_run)

    p_stop = sub.add_parser("stop", help="Demande l'arret propre a la fin du pas en cours via logs/runtime/stop.request.")
    p_stop.set_defaults(func=cmd_stop)

    p_ask = sub.add_parser("ask-nest", help="Interroge directement un nid (ex. un specialiste).")
    p_ask.add_argument("nest", choices=list(ALL_NESTS))
    p_ask.add_argument("--question", required=True)
    p_ask.add_argument("--backend", choices=["http", "mock", "opencode"], default="http")
    p_ask.add_argument("--mock-script", default=None)
    p_ask.add_argument("--in-process", action="store_true")
    p_ask.set_defaults(func=cmd_ask_nest)

    p_new = sub.add_parser("new-game", help="Lance une nouvelle partie et cree le personnage automatiquement.")
    p_new.add_argument(
        "--archetype",
        choices=["sentinel_balanced", "guardian_melee", "consular_force"],
        default="sentinel_balanced",
    )
    p_new.add_argument("--name", default="Exile")
    p_new.add_argument("--backend", choices=["http", "mock", "opencode"], default="http")
    p_new.add_argument("--mock-script", default=None)
    p_new.add_argument("--max-steps", type=int, default=0, help="0 = illimite tant que l'ecran progresse.")
    p_new.add_argument("--dry-run", action="store_true")
    p_new.add_argument(
        "--allow-local-driver",
        action="store_true",
        help="Autorise explicitement le mode pilote local sans serveur :8081 (sans surveillance F12).",
    )
    p_new.set_defaults(func=cmd_new_game)

    p_start = sub.add_parser("start-basalt", help="Demarre le serveur Basalt en arriere-plan.")
    p_start.add_argument("--config", default=None)
    p_start.add_argument("--wait-s", type=float, default=60.0)
    p_start.set_defaults(func=cmd_start_basalt)

    p_stop = sub.add_parser("stop-basalt", help="Arrete le serveur Basalt lance par autoplay.")
    p_stop.set_defaults(func=cmd_stop_basalt)

    return parser


def main(argv: list[str] | None = None, *, outcome: dict | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args._outcome = outcome
    if args.command not in ("run", "new-game") or args.dry_run:
        return int(args.func(args))

    # Le verrou de chaque agent est libéré entre deux relais. Un deuxième
    # lanceur ne doit pas profiter de cet intervalle pour réarmer le pilote.
    campaign = SingleAgentLock(
        lock_path=STOP_REQUEST_PATH.with_name("active_campaign.lock"),
        agent_name=f"Organisateur:{args.command}",
        timeout_s=0,
    )
    try:
        campaign.acquire()
    except RuntimeError as exc:
        print(json.dumps({"ok": False, "status": "CAMPAIGN_BUSY", "error": str(exc)}, ensure_ascii=False))
        return 2

    # Les relais démarrés en sous-processus héritent aussi de cette exigence.
    previous = os.environ.get("KOTOR2_REQUIRE_DRIVER")
    try:
        if not args.allow_local_driver:
            os.environ["KOTOR2_REQUIRE_DRIVER"] = "1"
        return int(args.func(args))
    finally:
        campaign.release()
        if previous is None:
            os.environ.pop("KOTOR2_REQUIRE_DRIVER", None)
        else:
            os.environ["KOTOR2_REQUIRE_DRIVER"] = previous


if __name__ == "__main__":
    raise SystemExit(main())
