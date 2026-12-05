"""PyInstaller entry point for the ``kerf`` command (same as the ``kerf`` console script)."""

import sys

from kerf.cli import main

if __name__ == "__main__":
    sys.exit(main())
