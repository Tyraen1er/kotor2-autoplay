"""Isolate imports and child processes before core.paths binds any path."""
import os
import sys
import tempfile
from pathlib import Path

_workspace = tempfile.TemporaryDirectory(prefix="k2_tests_")
_base = Path(_workspace.name)
_logs = _base / "logs"
os.environ.update(
    TEMP=str(_base),
    TMP=str(_base),
    KOTOR2_LOGS_DIR=str(_logs),
    KOTOR2_AREA_MAP_PATH=str(_base / "kotor2_area_map.json"),
)
tempfile.tempdir = str(_base)

from core import paths as _paths

if not _paths.LOGS_DIR.is_relative_to(_base):
    _paths.LOGS_DIR = _logs
    _paths.RUNTIME_DIR = _logs / "runtime"
    _paths.SESSIONS_DIR = _logs / "sessions"
    _paths.LATEST_REPORT_PATH = _paths.RUNTIME_DIR / "latest_report.md"
    _paths.RELAY_STATUS_PATH = _paths.RUNTIME_DIR / "relay_status.json"
    _paths.LOCK_FILE_PATH = _paths.RUNTIME_DIR / "active_mistral_agent.lock"
    _paths.STOP_REQUEST_PATH = _paths.RUNTIME_DIR / "stop.request"
    _paths.TACTICS_MEMORY_PATH = _paths.RUNTIME_DIR / "tactics_memory.json"
    _paths.UI_KNOWLEDGE_PATH = _paths.RUNTIME_DIR / "ui_knowledge.json"

_paths.ensure_runtime_dirs()
