"""Core orchestration package for Kotor2-autoplay."""

import sys

sys.dont_write_bytecode = True

from core.paths import ensure_pykotor_path, ensure_runtime_dirs

ensure_pykotor_path()

__all__ = ["ensure_pykotor_path", "ensure_runtime_dirs"]
