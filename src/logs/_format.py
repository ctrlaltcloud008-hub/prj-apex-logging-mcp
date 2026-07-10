"""Normalise Cloud Logging entries into the stable ``LogEntry`` shape.

These functions take an entry object as returned by the Cloud Logging client
and map it onto :class:`~logs.models.LogEntry`. They make no network calls. The
prj-apex services log structured JSON with a mandatory field set, so the named
fields are read straight from ``jsonPayload`` rather than parsed out of free
text; the full payload is preserved under ``raw`` for anything not promoted.
"""

from __future__ import annotations

from typing import Any

from logs import models


def normalize_entry(entry: Any) -> models.LogEntry:
    """Map one Cloud Logging entry onto a :class:`~logs.models.LogEntry`.

    Handles both ``jsonPayload`` (structured) and ``textPayload`` (plain text)
    entries: for the former the mandatory fields are read by name and the whole
    payload is kept in ``raw``; for the latter the text becomes ``message`` and
    ``raw`` is empty. Structured fields absent from an entry come back ``None``.
    """
    payload = getattr(entry, "payload", None)
    if isinstance(payload, dict):
        struct: dict[str, Any] = dict(payload)
        message = _coerce_optional_str(struct.get("message")) or ""
    else:
        struct = {}
        message = "" if payload is None else str(payload)

    service = None
    resource = getattr(entry, "resource", None)
    if resource is not None:
        labels = getattr(resource, "labels", None) or {}
        service = labels.get("service_name")

    timestamp = getattr(entry, "timestamp", None)

    return models.LogEntry(
        timestamp=timestamp.isoformat() if timestamp is not None else "",
        severity=str(getattr(entry, "severity", None) or "DEFAULT"),
        service=service,
        message=message,
        request_id=_coerce_optional_str(struct.get("request_id")),
        video_id=_coerce_optional_str(struct.get("video_id")),
        user_id=_coerce_optional_str(struct.get("user_id")),
        outcome=_coerce_optional_str(struct.get("outcome")),
        audit=_coerce_bool(struct.get("audit")),
        error=_coerce_optional_str(struct.get("error")),
        raw=struct,
    )


def _coerce_optional_str(value: Any) -> str | None:
    """Return ``value`` as a string, or ``None`` when it is absent."""
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _coerce_bool(value: Any) -> bool:
    """Interpret a payload value as a boolean, tolerating string ``"true"``."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)
