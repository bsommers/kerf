"""PyInstaller entry point for ``kerf-gui`` (same as the ``kerf-gui`` console script)."""

import sys

from kerf.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
