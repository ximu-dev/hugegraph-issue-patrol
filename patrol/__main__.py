"""Module entrypoint enabling `python -m patrol`."""

from __future__ import annotations

import sys

from patrol.cli import main

if __name__ == "__main__":
    sys.exit(main())
