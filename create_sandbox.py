"""Compatibility entry point for sandbox creation."""

import sys

from agent_platform.sandbox.lifecycle import create_sandbox, main

__all__ = ["create_sandbox", "main"]

if __name__ == "__main__":
    sys.exit(main())
