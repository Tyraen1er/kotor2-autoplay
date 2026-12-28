"""Centralized paths, constants, and environment bootstrap for Kotor2-autoplay."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
NESTS_DIR: Path = PROJECT_ROOT / "nests"
DRIVER_DIR: Path = PROJECT_ROOT / "driver"
CONFIG_DIR: Path = PROJECT_ROOT / "config"
LOGS_DIR: Path = Path(os.environ.get("KOTOR2_LOGS_DIR", PROJECT_ROOT / "logs"))
RUNTIME_DIR: Path = LOGS_DIR / "runtime"
SESSIONS_DIR: Path = LOGS_DIR / "sessions"
LATEST_REPORT_PATH: Path = RUNTIME_DIR / "latest_report.md"
RELAY_STATUS_PATH: Path = RUNTIME_DIR / "relay_status.json"
LOCK_FILE_PATH: Path = RUNTIME_DIR / "active_mistral_agent.lock"
STOP_REQUEST_PATH: Path = RUNTIME_DIR / "stop.request"
TACTICS_MEMORY_PATH: Path = RUNTIME_DIR / "tactics_memory.json"
UI_KNOWLEDGE_PATH: Path = RUNTIME_DIR / "ui_knowledge.json"

KOTOR2_DIR: Path = Path(
    os.environ.get("KOTOR2_DIR", r"D:\SteamLibrary\steamapps\common\Knights of the Old Republic II")
)
KOTOR2_EXE: Path = Path(os.environ.get("KOTOR2_EXE", str(KOTOR2_DIR / "swkotor2.exe")))
CLOUDSAVES_DIR: Path = Path(
    os.environ.get("KOTOR2_CLOUDSAVES_DIR", str(KOTOR2_DIR / "cloudsaves" / "50430446"))
)
TEST_AUTO_SLOT: str = "000099 - TEST_AUTO"

BASALT_DIR: Path = Path(os.environ.get("BASALT_DIR", r"D:\Basalt"))
BASALT_EXE: Path = Path(
    os.environ.get("BASALT_EXE", str(BASALT_DIR / "basalt-v0.10.0-ampere.2-windows-x64" / "bin" / "basalt.exe"))
)
BASALT_MODEL_PATH: Path = Path(
    os.environ.get("BASALT_MODEL_PATH", str(BASALT_DIR / "models" / "Mistral-5-Nano-Preview-MXFP4.basalt"))
)
BASALT_CONFIG_PATH: Path = Path(
    os.environ.get("BASALT_CONFIG_PATH", str(CONFIG_DIR / "basalt_autoplay.json"))
)
BASALT_URL: str = os.environ.get("BASALT_URL", "http://127.0.0.1:8080")
DRIVER_URL: str = os.environ.get("KOTOR2_DRIVER_URL", "http://127.0.0.1:8081")

D20_REFERENCE_REPO: Path = Path(
    os.environ.get("D20_REFERENCE_REPO", r"C:\Users\emman\Desktop\dev\D20_Overhaul_KotOR_2")
)
D20_VENV_SITE_PACKAGES: Path = Path(
    os.environ.get("D20_VENV_SITE_PACKAGES", str(D20_REFERENCE_REPO / ".venv" / "Lib" / "site-packages"))
)

SPECIALIST_NESTS: tuple[str, ...] = (
    "Enigmes",
    "Regles-Jeu",
    "Equipement",
    "Navigation",
    "Dialogues-Quetes",
)
ALL_NESTS: tuple[str, ...] = (
    "Organisateur",
    "Joueur",
    "Resolveur",
    "Sondeur",
    *SPECIALIST_NESTS,
)
SUPPORT_NESTS: tuple[str, ...] = (
    "Pilote-Moteur",
    "Observabilite-Logs",
)

SAVE_ALIASES: dict[str, str] = {
    "avant-combat": "000007 - Game6",
    "etabli": "000008 - Game7",
    "quicksave": "000000 - QUICKSAVE",
    "autosave": "000001 - AUTOSAVE",
    "test_auto": TEST_AUTO_SLOT,
}


def ensure_pykotor_path() -> bool:
    """Inject D20_Overhaul_KotOR_2 venv site-packages into sys.path if pykotor is missing."""
    if importlib.util.find_spec("pykotor") is not None:
        return True
    if D20_VENV_SITE_PACKAGES.is_dir():
        site_str = str(D20_VENV_SITE_PACKAGES)
        if site_str not in sys.path:
            sys.path.append(site_str)
        return importlib.util.find_spec("pykotor") is not None
    return False


def ensure_runtime_dirs() -> None:
    """Create logs/runtime and logs/sessions directories if they do not exist."""
    for directory in (LOGS_DIR, RUNTIME_DIR, SESSIONS_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def resolve_save_dir(save_name: str = "avant-combat") -> Path:
    """Resolve a save alias, 'latest', slot name, or absolute path to a save directory."""
    raw = (save_name or "avant-combat").strip()
    key = raw.lower()

    if key in SAVE_ALIASES:
        return CLOUDSAVES_DIR / SAVE_ALIASES[key]

    if key == "latest":
        if not CLOUDSAVES_DIR.is_dir():
            raise FileNotFoundError(f"Cloudsaves directory not found: {CLOUDSAVES_DIR}")
        candidates = [
            p for p in CLOUDSAVES_DIR.iterdir()
            if p.is_dir() and ((p / "SAVEGAME.sav").is_file() or (p / "PARTYTABLE.res").is_file())
        ]
        if not candidates:
            raise FileNotFoundError(f"No save directories found in {CLOUDSAVES_DIR}")
        return max(candidates, key=lambda p: p.stat().st_mtime)

    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate

    cloud_candidate = CLOUDSAVES_DIR / raw
    if cloud_candidate.exists():
        return cloud_candidate

    if candidate.exists():
        return candidate.resolve()

    return cloud_candidate


ensure_pykotor_path()
