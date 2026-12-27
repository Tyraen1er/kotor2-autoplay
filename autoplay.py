"""Main CLI entrypoint for Kotor2-autoplay."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from core.basalt_manager import (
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
    ensure_pykotor_path,
    ensure_runtime_dirs,
)
from core.relay import SequentialRelayOrchestrator
from core.specialist_runner import load_nest_tools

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

    for pkg in ("requests", "mss", "win32gui", "PIL", "pykotor"):
        try:
            importlib.import_module(pkg)
            report_check(f"Import {pkg}", True)
        except Exception as exc:
            report_check(f"Import {pkg}", False, str(exc))

    if KOTOR2_EXE.is_file():
        actual_sha = _sha256_file(KOTOR2_EXE)
        has_ov = _has_ovpatch_section(KOTOR2_EXE)
        sha_ok = actual_sha in (EXPECTED_SWKOTOR2_SHA256, LEGACY_V2_SWKOTOR2_SHA256) or has_ov
        if actual_sha == EXPECTED_SWKOTOR2_SHA256:
            variant = "telemetry_dev v3 match"
        elif actual_sha == LEGACY_V2_SWKOTOR2_SHA256:
            variant = "telemetry_dev v2 match"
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


def _notify_driver_stop_state(endpoint: str, payload: dict | None = None) -> bool:
    try:
        import requests

        r = requests.post(f"{DRIVER_URL.rstrip('/')}/{endpoint.lstrip('/')}", json=payload or {}, timeout=1.5)
        return r.status_code == 200
    except Exception:
        return False


def cmd_run(args: argparse.Namespace) -> int:
    ensure_runtime_dirs()
    try:
        STOP_REQUEST_PATH.unlink(missing_ok=True)
    except OSError:
        pass
    if not args.dry_run:
        _notify_driver_stop_state("resume")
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
    return 0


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
    from core.basalt_manager import SingleAgentLock, build_backend
    from core.specialist_runner import load_nest_module

    ensure_runtime_dirs()
    try:
        STOP_REQUEST_PATH.unlink(missing_ok=True)
    except OSError:
        pass
    if not args.dry_run:
        _notify_driver_stop_state("resume")

    chargen_mod = load_nest_module("Joueur", "content/chargen_controller.py")
    backend = build_backend(
        backend_mode=args.backend,
        mock_script_path=args.mock_script,
        default_nest="Joueur",
    )
    with SingleAgentLock(agent_name="Joueur:chargen"):
        controller = chargen_mod.CharacterCreationController(
            backend=backend,
            archetype=args.archetype,
            name=args.name,
            max_steps=args.max_steps,
            dry_run=args.dry_run,
        )
        result = controller.run()
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def cmd_start_basalt(args: argparse.Namespace) -> int:
    result = start_basalt_server(
        config_path=Path(args.config) if args.config else BASALT_CONFIG_PATH,
        wait_ready_s=args.wait_s,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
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
    p_run.add_argument("--continuous", action="store_true", help="Mode campagne longue sans reveil Resolveur entre tranches saines.")
    p_run.add_argument("--max-hops", type=int, default=20)
    p_run.add_argument("--max-steps", type=int, default=8)
    p_run.add_argument("--in-process", action="store_true")
    p_run.add_argument("--mock-script", default=None)
    p_run.add_argument("--goal", default="")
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
    p_new.set_defaults(func=cmd_new_game)

    p_start = sub.add_parser("start-basalt", help="Demarre le serveur Basalt en arriere-plan.")
    p_start.add_argument("--config", default=None)
    p_start.add_argument("--wait-s", type=float, default=60.0)
    p_start.set_defaults(func=cmd_start_basalt)

    p_stop = sub.add_parser("stop-basalt", help="Arrete le serveur Basalt lance par autoplay.")
    p_stop.set_defaults(func=cmd_stop_basalt)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
