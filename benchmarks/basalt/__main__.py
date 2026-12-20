"""Entrypoint for `python3 -m benchmarks.basalt`."""

import sys

from benchmarks.basalt.harness import main

if __name__ == "__main__":
    sys.exit(main())
