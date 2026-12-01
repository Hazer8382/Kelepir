"""Entry point for ``python -m kelepir``; delegates to :func:`kelepir.cli.main`."""

from __future__ import annotations

import sys


def run() -> int:
    """Run the command line interface with the process arguments."""
    from kelepir.cli import main

    return main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(run())
