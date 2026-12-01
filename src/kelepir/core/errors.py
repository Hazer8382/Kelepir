"""Shared exception hierarchy.

Module-specific errors subclass :class:`KelepirError` (e.g. ``kelepir.net.http.ForbiddenDomainError``,
``kelepir.db.migrate.MigrationError``, ``kelepir.ai.claude_cli.ClaudeError``).
"""

from __future__ import annotations


class KelepirError(Exception):
    """Base class of all application errors."""


class ConfigError(KelepirError):
    """A configuration file is missing, unreadable or fails validation."""


class NotReadyError(KelepirError):
    """A required resource (DB, binary, data file) is not available yet."""
