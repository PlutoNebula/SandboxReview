"""Compatibility entry point for the workspace Agent."""

import sys

from agent_platform.cli import execute, main
from agent_platform.memory import Memory
from agent_platform.workspace import FileAgent

__all__ = ["FileAgent", "Memory", "execute", "main"]

if __name__ == "__main__":
    sys.exit(main())
