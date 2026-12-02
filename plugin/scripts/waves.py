#!/usr/bin/env python3
"""Thin CLI shim delegating directly to `core/waves.py`."""

from __future__ import annotations

from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.waves import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
