"""Compatibility entry point for the single-file regression runner."""

import sys

from agent_platform.regression.cli import main

if __name__ == "__main__":
    sys.exit(main())
