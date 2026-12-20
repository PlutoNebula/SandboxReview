"""Workflow entry points for static and dynamic checks."""

from agent_platform.workflows.combined import resolve_scan_target, run_full_check

__all__ = ["resolve_scan_target", "run_full_check"]
