"""Windowed PyInstaller entry point that selects the desktop CLI mode."""

import os
import sys

# Ensure UTF-8 mode across all standard streams and encodings
os.environ["PYTHONUTF8"] = "1"
os.environ["PYTHONIOENCODING"] = "utf-8"

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from divyaraj.__main__ import main

sys.argv = [sys.argv[0], "--gui", *sys.argv[1:]]
main()

