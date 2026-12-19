#!/usr/bin/env python3
"""PATH-free CLI entrypoint for the unified pluggable code-graph interface."""
from __future__ import annotations

import sys
from pathlib import Path

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("ae_graph.py requires Python 3.12+")

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from ae_graph.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
