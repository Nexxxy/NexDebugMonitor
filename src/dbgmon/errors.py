"""Fehler der Projekt- und Verbindungsverwaltung mit API-Fehlercode (``ProjectError``)."""

from __future__ import annotations

from typing import Any


class ProjectError(Exception):
    """Fehler der Projekt- bzw. Verbindungsverwaltung mit API-Fehlercode.

    ``code`` ist u. a. ``invalid_param``, ``not_found``, ``name_taken``, ``id_taken``,
    ``system_project``, ``no_port_configured``, ``port_not_connected``,
    ``port_released`` oder ``device_owned``. ``details`` sind zusätzliche Felder des
    Fehlerobjekts (``mac``, ``projects`` und ``held_by`` bei ``device_owned``).
    """

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


__all__ = ["ProjectError"]
