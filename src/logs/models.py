from __future__ import annotations

from typing import Any, Literal

from pydantic import fields, main

# Cloud Logging severity levels, ordered lowest to highest. Used as a tool
# input type so ``search_structured_logs`` only accepts a real severity floor;
# ``DEFAULT`` is the lowest and so matches every entry.
Severity = Literal["DEFAULT", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class ToolErrorBody(main.BaseModel):
    """Error body returned by a tool on failure.

    The ``code`` identifies the error category so clients can handle
    specific failures programmatically. ``message`` is a human-readable
    description. ``details`` carries additional context when available.
    """

    code: str
    message: str
    details: dict[str, str] = fields.Field(default_factory=dict)


class LogEntry(main.BaseModel):
    """A single Cloud Logging entry, normalised to a stable shape.

    The prj-apex services log structured JSON with a mandatory field set, so
    the same names (``message``, ``request_id``, ``video_id``, ``outcome``,
    ``audit``) are present regardless of which service produced the entry. This
    model maps those fields straight through; ``raw`` carries the full
    ``jsonPayload`` for anything not promoted to a named field, so callers can
    reach service-specific fields without a second query.

    Optional structured fields are ``None`` when the entry does not carry them
    (e.g. a ``textPayload`` line, or a service that omits ``video_id``).
    """

    timestamp: str
    severity: str
    service: str | None = None
    message: str
    request_id: str | None = None
    video_id: str | None = None
    user_id: str | None = None
    outcome: str | None = None
    audit: bool = False
    error: str | None = None
    raw: dict[str, Any] = fields.Field(default_factory=dict)
