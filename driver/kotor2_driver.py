"""Façade publique du pilote KotOR 2 : pause-pas, télémétrie, vision & navigation (fenêtré 1024x768).

Découpé en quatre sous-modules internes sous `driver/` (`_win32_input`, `_vision_ui`,
`_telemetry`, `_macros_nav`) ré-exportés intégralement ici pour conserver 100 % de
compatibilité ascendante avec le serveur `:8081`, les nids et les tests.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import requests
from PIL import Image

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = Path(__file__).resolve().parent
for _p in (str(PROJECT_ROOT), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Unifier l'identité du module quel que soit le style d'import (`kotor2_driver` ou `driver.kotor2_driver`)
_SELF_MOD = sys.modules[__name__]
sys.modules.setdefault("kotor2_driver", _SELF_MOD)
sys.modules.setdefault("driver.kotor2_driver", _SELF_MOD)

try:
    from core.paths import CLOUDSAVES_DIR, DRIVER_URL, KOTOR2_DIR, KOTOR2_EXE, STOP_REQUEST_PATH
except ImportError:
    KOTOR2_DIR = Path(r"D:\SteamLibrary\steamapps\common\Knights of the Old Republic II")
    KOTOR2_EXE = KOTOR2_DIR / "swkotor2.exe"
    CLOUDSAVES_DIR = KOTOR2_DIR / "cloudsaves" / "50430446"
    DRIVER_URL = "http://127.0.0.1:8081"
    STOP_REQUEST_PATH = PROJECT_ROOT / "logs" / "runtime" / "stop.request"

import basalt_vision  # noqa: E402
import sector_map  # noqa: E402

from driver._win32_input import (  # noqa: E402, F401
    DEFAULT_SERVER_URL,
    HARDWAREINPUT,
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYBDINPUT,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_SCANCODE,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    MOUSEINPUT,
    SCANCODES,
    SM_CXVIRTUALSCREEN,
    SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN,
    StoppedByUser,
    _INPUT_UNION,
    _enable_dpi_awareness,
    _get_process_basename,
    _move_cursor_abs,
    _send_scan_key,
    do_capture,
    do_click,
    do_press,
    do_scroll,
    do_type_text,
    find_kotor2_window,
    focus_kotor2,
    get_stop_reason,
    interruptible_sleep,
    is_stop_requested,
    release_all_inputs,
    resolve_remote_url,
    send_click,
    send_key,
    send_scroll,
    send_text,
    user32,
)
from driver._vision_ui import (  # noqa: E402, F401
    CHANGE_CELL_PCT,
    CHANGE_GRID_COLS,
    CHANGE_GRID_ROWS,
    CROP_REGIONS_1024,
    NOISE_SAMPLE_S,
    _has_letterbox_bars,
    build_list_contact_sheet,
    build_probe_comparison,
    capture_client,
    capture_crop_hd,
    compute_screen_diff_pct,
    crop_image_region,
    detect_ui_mode,
    is_main_menu_image,
    locate_popup_ok_1024,
    probe_key,
    scan_list_titles,
    screen_change,
)
from driver._telemetry import (  # noqa: E402, F401
    COMBAT_LOG,
    FEEDBACK_LOG,
    GAME_STATE_FILE,
    MENU_STATE_FILE,
    STATE_FILE,
    _generic_log_diff,
    _generic_log_mark,
    _load_state,
    _parse_bool_val,
    _parse_float_or_scaled,
    _parse_pair_or_ints,
    _save_state,
    _snapshot_fields,
    _tick_ms,
    diff_all_logs,
    fblog_diff,
    fblog_mark,
    format_game_state_digest,
    log_diff,
    log_mark,
    mark_all_logs,
    read_game_state,
    read_menu_state,
)
from driver._macros_nav import (  # noqa: E402, F401
    EQUIP_LIST_ROWS_Y_1024,
    EQUIP_SLOTS_1024,
    _StopMotion,
    _angle_diff_rad,
    _bounce,
    _get_quicksave_mtime,
    _is_companion_blocking_ahead,
    _motion_key,
    _motion_state,
    _quicksave_snapshot,
    _set_pause,
    advance_and_scan,
    control_issue,
    heartbeat,
    navigate_to,
    read_save_last_module,
    run_combat_rounds,
    run_ui_macro,
    scale_coords_1024,
    smart_step,
)

KOTOR2_DIR = Path(KOTOR2_DIR)
KOTOR2_EXE = Path(KOTOR2_EXE)
CLOUDSAVES_DIR = Path(CLOUDSAVES_DIR)


# --- CLI commands ---

def cmd_health(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    if not url:
        print(json.dumps({"server": None, "status": "offline"}, indent=2))
        return 1
    r = requests.get(f"{url}/health", timeout=5.0)
    r.raise_for_status()
    data = r.json()
    data["feedback_log_exists"] = FEEDBACK_LOG.exists()
    data["game_state"] = read_game_state()
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0 if data.get("desktop_ok") else 2


def cmd_status(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    if url:
        r = requests.get(f"{url}/status", timeout=5.0)
        r.raise_for_status()
        data = r.json()
    else:
        win = find_kotor2_window()
        log_exists = COMBAT_LOG.exists()
        log_size = COMBAT_LOG.stat().st_size if log_exists else 0
        data = {
            "window": win,
            "combat_log_exists": log_exists,
            "combat_log_bytes": log_size,
        }
    data["feedback_log_exists"] = FEEDBACK_LOG.exists()
    data["feedback_log_bytes"] = FEEDBACK_LOG.stat().st_size if FEEDBACK_LOG.exists() else 0
    data["game_state"] = read_game_state()
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0 if data.get("window") is not None else 1


def cmd_state(_args: argparse.Namespace) -> int:
    gs = read_game_state()
    print(format_game_state_digest(gs))
    print(json.dumps(gs, ensure_ascii=False, indent=2))
    return 0 if gs.get("fresh") else 1


def cmd_launch(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    if url:
        r = requests.post(
            f"{url}/launch",
            json={"timeout": args.timeout, "min_width": 800},
            timeout=args.timeout + 10.0,
        )
        data = r.json()
        if r.status_code != 200:
            print(f"[FAIL] {data}", file=sys.stderr)
            return 1
        win = data["window"]
        print(f"[OK] KotOR 2 prêt via {url} : {win['title']} ({win['width']}x{win['height']})")
        return 0

    existing = find_kotor2_window()
    if existing is not None:
        print(f"[INFO] KotOR 2 déjà ouvert : {existing['title']} ({existing['width']}x{existing['height']})")
        return 0
    if not KOTOR2_EXE.exists():
        print(f"[FAIL] Exécutable introuvable : {KOTOR2_EXE}", file=sys.stderr)
        return 1
    subprocess.Popen([str(KOTOR2_EXE)], cwd=str(KOTOR2_DIR))
    t0 = time.time()
    while time.time() - t0 < args.timeout:
        win = find_kotor2_window()
        if win is not None:
            print(f"[OK] Fenêtre détectée en {time.time() - t0:.1f}s : {win['title']} ({win['width']}x{win['height']})")
            return 0
        time.sleep(0.5)
    print(f"[FAIL] Fenêtre non détectée après {args.timeout}s", file=sys.stderr)
    return 1


def cmd_capture(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    img = do_capture(grid=args.grid, focus=args.focus, remote_url=url)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    print(f"[OK] Capture client ({img.width}x{img.height}, grid={args.grid}) -> {out}")
    return 0


def cmd_capture_crop(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    img = capture_crop_hd(region=args.region, focus=args.focus, remote_url=url)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    print(f"[OK] Crop HD {args.region} ({img.width}x{img.height}) -> {out}")
    return 0


def cmd_press(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    do_press(
        args.key,
        hold=args.hold,
        repeat=args.repeat,
        delay=args.delay,
        backend=args.backend,
        remote_url=url,
    )
    print(f"[OK] Touche {args.key!r} x{args.repeat} (backend={args.backend}, hold={args.hold}s)")
    return 0


def cmd_click(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    d = do_click(
        args.x,
        args.y,
        norm=args.norm,
        button=args.button,
        hold=args.hold,
        double=args.double,
        backend=args.backend,
        remote_url=url,
    )
    print(
        f"[OK] Clic {d.get('button', args.button)} client={tuple(d['client'])} "
        f"screen={tuple(d['screen'])} (double={args.double}, backend={args.backend})"
    )
    return 0


def cmd_heartbeat(args: argparse.Namespace) -> int:
    result = heartbeat(
        args.seconds,
        repause=args.repause,
        backend=args.backend,
        remote_url=resolve_remote_url(args.remote),
    )
    print(f"[OK] Heartbeat Odyssey ({result['elapsed_s']} s hors pause).")
    return 0


def cmd_step(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    res = smart_step(
        duration=args.duration,
        no_unpause=args.no_unpause,
        no_repause=args.no_repause,
        want_paused_after=not args.no_repause,
        backend=args.backend,
        remote_url=url,
    )
    img: Image.Image | None = None
    if args.out or args.ask:
        img = do_capture(grid=args.grid, focus=False, remote_url=url)
    if args.out and img is not None:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out, format="PNG")
        print(f"[OK] Capture step -> {out}")

    print("=== combat_log.txt diff ===")
    print(res["combat_log_diff"].strip() or "(aucune nouvelle ligne)")
    if res["feedback_log_diff"].strip():
        print("=== feedback_log.txt diff ===")
        print(res["feedback_log_diff"].strip())

    if args.ask and img is not None:
        vres = basalt_vision.ask_vision(img, args.ask, effort=args.effort)
        print("=== Basalt Vision ===")
        print(vres["content"])
        print(f"[Basalt: {vres['model']} | {vres['elapsed_s']}s]")
    return 0


def cmd_log(args: argparse.Namespace) -> int:
    target_file = FEEDBACK_LOG if args.source == "feedback" else COMBAT_LOG
    mark_fn = fblog_mark if args.source == "feedback" else log_mark
    diff_fn = fblog_diff if args.source == "feedback" else log_diff
    label = target_file.name

    if args.action == "mark":
        if args.source == "both":
            offs = mark_all_logs()
            print(f"[OK] Offsets mémorisés : {offs}")
        else:
            off = mark_fn()
            print(f"[OK] Offset {label} mémorisé : {off} octets")
    elif args.action == "diff":
        if args.source == "both":
            d = diff_all_logs(advance=not args.peek)
            print("=== combat_log.txt ===")
            print(d["combat_log"].strip() or "(vide)")
            print("=== feedback_log.txt ===")
            print(d["feedback_log"].strip() or "(vide)")
        else:
            text = diff_fn(advance=not args.peek)
            print(text.strip() if text.strip() else "(aucune nouvelle ligne)")
    elif args.action == "tail":
        files = [COMBAT_LOG, FEEDBACK_LOG] if args.source == "both" else [target_file]
        for f in files:
            print(f"=== {f.name} ===")
            if not f.exists():
                print("(absent)")
                continue
            for ln in f.read_text(encoding="cp1252", errors="replace").splitlines()[-args.lines :]:
                print(ln)
    return 0


def cmd_camera(args: argparse.Namespace) -> int:
    from driver.camera import Camera
    camera = Camera(_SELF_MOD, resolve_remote_url(args.remote))
    try:
        if args.panorama:
            result = camera.panorama(Path(args.panorama))
        elif args.heading is not None:
            result = camera.face(args.heading)
        else:
            result = camera.rotate(args.steps)
        print(json.dumps({"ok": True, "yaw_deg": result, "trace": camera.log}))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc), "trace": camera.log}))
        return 1


def cmd_navigate(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    res = navigate_to(
        target=args.target,
        x=args.x,
        y=args.y,
        stop_dist=args.stop_dist,
        max_seconds=args.max_seconds,
        stop_on_combat=not args.ignore_combat,
        backend=args.backend,
        remote_url=url,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_advance_scan(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    res = advance_and_scan(
        max_seconds=args.seconds,
        try_interact=args.interact,
        backend=args.backend,
        remote_url=url,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_combat_rounds(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    res = run_combat_rounds(
        rounds=args.rounds,
        action_key=args.key,
        step_duration=args.step_duration,
        backend=args.backend,
        remote_url=url,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_macro(args: argparse.Namespace) -> int:
    url = resolve_remote_url(args.remote)
    extra = json.loads(args.args_json) if args.args_json else {}
    res = run_ui_macro(args.name, args=extra, backend=args.backend, remote_url=url)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Pilote pause-pas, télémétrie & navigation KotOR 2")
    p.add_argument("--backend", choices=("scan", "pyautogui"), default="scan", help="Backend d'injection")
    p.add_argument(
        "--remote",
        default="auto",
        help="URL du serveur bureau (défaut: auto -> 127.0.0.1:8081 si actif, ou 'none')",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    camera = sub.add_parser("camera", help="Rotation contrôlée ou panorama, HUD en exploration v5")
    command = camera.add_mutually_exclusive_group(required=True)
    command.add_argument("--steps", type=int, choices=range(-8, 9), help="Nombre signé de pas de 45 degrés")
    command.add_argument("--heading", type=float, help="Cap absolu en degrés dans le repère du monde")
    command.add_argument("--panorama", type=Path, help="Sortie PNG de la planche de huit vues")
    camera.set_defaults(func=cmd_camera)

    sp_h = sub.add_parser("health", help="Vérifie l'état du serveur bureau 127.0.0.1:8081 + télémétrie")
    sp_h.set_defaults(func=cmd_health)

    sp_st = sub.add_parser("status", help="État fenêtre KotOR 2, journaux et game_state.txt")
    sp_st.set_defaults(func=cmd_status)

    sp_gs = sub.add_parser("state", help="Lit et affiche game_state.txt en direct")
    sp_gs.set_defaults(func=cmd_state)

    sp_ln = sub.add_parser("launch", help="Lance swkotor2.exe via Steam si absent")
    sp_ln.add_argument("--timeout", type=float, default=30.0)
    sp_ln.set_defaults(func=cmd_launch)

    sp_cp = sub.add_parser("capture", help="Capture la zone cliente (1024x768)")
    sp_cp.add_argument("--out", required=True)
    sp_cp.add_argument("--grid", action="store_true", help="Superposer une grille 100px")
    sp_cp.add_argument("--focus", action="store_true", help="Mettre la fenêtre au premier plan avant capture")
    sp_cp.set_defaults(func=cmd_capture)

    sp_crp = sub.add_parser("capture-crop", help="Capture un crop HD natif (full_1024, dialogue_npc, dialogue_replies, center_modal)")
    sp_crp.add_argument("--region", default="full_1024", choices=sorted(CROP_REGIONS_1024))
    sp_crp.add_argument("--out", required=True)
    sp_crp.add_argument("--focus", action="store_true")
    sp_crp.set_defaults(func=cmd_capture_crop)

    sp_pr = sub.add_parser("press", help="Appuie sur une touche")
    sp_pr.add_argument("key")
    sp_pr.add_argument("--hold", type=float, default=0.08)
    sp_pr.add_argument("--repeat", type=int, default=1)
    sp_pr.add_argument("--delay", type=float, default=0.15)
    sp_pr.set_defaults(func=cmd_press)

    sp_cl = sub.add_parser("click", help="Clique aux coordonnées client (x, y)")
    sp_cl.add_argument("x", type=float)
    sp_cl.add_argument("y", type=float)
    sp_cl.add_argument("--norm", action="store_true", help="Coordonnées normalisées 0..1")
    sp_cl.add_argument("--button", choices=("left", "right"), default="left")
    sp_cl.add_argument("--hold", type=float, default=0.08)
    sp_cl.add_argument("--double", action="store_true")
    sp_cl.set_defaults(func=cmd_click)

    sp_hb = sub.add_parser("heartbeat", help="Attend le tick heartbeat Odyssey (6,8 s)")
    sp_hb.add_argument("--seconds", type=float, default=6.8)
    sp_hb.add_argument("--unpause", action="store_true", help="(Compatibilité CLI ; smart_step lève déjà la pause)")
    sp_hb.add_argument("--repause", action="store_true")
    sp_hb.set_defaults(func=cmd_heartbeat)

    sp_step = sub.add_parser("step", help="Pas pause-pas intelligent + diff combat_log & feedback_log")
    sp_step.add_argument("--duration", type=float, default=2.5)
    sp_step.add_argument("--no-unpause", action="store_true")
    sp_step.add_argument("--no-repause", action="store_true")
    sp_step.add_argument("--out", default=None)
    sp_step.add_argument("--grid", action="store_true")
    sp_step.add_argument("--ask", default=None)
    sp_step.add_argument("--effort", choices=("low", "high", "max"), default="low")
    sp_step.set_defaults(func=cmd_step)

    sp_log = sub.add_parser("log", help="Lit ou marque combat_log.txt / feedback_log.txt")
    sp_log.add_argument("action", choices=("mark", "diff", "tail"))
    sp_log.add_argument("--source", choices=("combat", "feedback", "both"), default="both")
    sp_log.add_argument("--peek", action="store_true")
    sp_log.add_argument("--lines", type=int, default=30)
    sp_log.set_defaults(func=cmd_log)

    sp_nav = sub.add_parser("navigate", help="Navigue vers un secteur (ex. J5), un POI (ex. workbench) ou X/Y")
    sp_nav.add_argument("target", nargs="?", default=None)
    sp_nav.add_argument("--x", type=float, default=None)
    sp_nav.add_argument("--y", type=float, default=None)
    sp_nav.add_argument("--stop-dist", type=float, default=2.2)
    sp_nav.add_argument("--max-seconds", type=float, default=18.0)
    sp_nav.add_argument("--ignore-combat", action="store_true")
    sp_nav.set_defaults(func=cmd_navigate)

    sp_adv = sub.add_parser("advance-scan", help="Avance en couloir avec rebond anti-mur automatique")
    sp_adv.add_argument("--seconds", type=float, default=6.0)
    sp_adv.add_argument("--interact", action="store_true")
    sp_adv.set_defaults(func=cmd_advance_scan)

    sp_cr = sub.add_parser("combat-rounds", help="Enchaîne N rounds de combat sans appel LLM")
    sp_cr.add_argument("--rounds", type=int, default=3)
    sp_cr.add_argument("--key", default="1")
    sp_cr.add_argument("--step-duration", type=float, default=4.2)
    sp_cr.set_defaults(func=cmd_combat_rounds)

    sp_mc = sub.add_parser(
        "macro",
        help=(
            "Exécute une macro UI calibrée (new_game, select_feat, recommended_feat, "
            "dismiss_popup, toggle_solo, equip_slot, calibrate_map, load_first_save, quicksave, quit_clean)"
        ),
    )
    sp_mc.add_argument("name")
    sp_mc.add_argument("--args-json", default=None)
    sp_mc.set_defaults(func=cmd_macro)

    return p


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
