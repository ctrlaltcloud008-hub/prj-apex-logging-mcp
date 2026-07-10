"""Build and validate Cloud Logging filter expressions.

The tools translate structured query parameters into ``entries.list`` filter
strings here. These functions make no network calls; they only assemble and
vet filter text. Every value interpolated from a caller (service, video_id) is
quoted through :func:`_quote`, and the raw filter accepted by
``search_structured_logs`` is checked by :func:`validate_user_filter` before it
is ever combined with the tool's own service- and time-scoping clauses.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from logs import models

# Cloud Run writes container logs to these two log streams; operational logs
# (including error logs) land in one or the other. The ``%2F`` is the
# URL-encoded ``/`` Cloud Logging uses inside a logName path.
_STDERR_LOG = "run.googleapis.com%2Fstderr"
_STDOUT_LOG = "run.googleapis.com%2Fstdout"

# Field paths a caller-supplied filter may reference. Anything else is rejected
# so the caller cannot widen the query past the service and time scope the tool
# pins around their expression.
_ALLOWED_FILTER_PREFIXES = ("jsonPayload.", "httpRequest.")

# String literals are stripped before a filter is inspected, so a forbidden
# word appearing inside a value (e.g. searching a message for "timestamp")
# is not mistaken for a field reference.
_STRING_LITERAL_RE = re.compile(r'"(?:\\.|[^"\\])*"')

# A caller filter may not steer logName, resource, or timestamp: those are how
# the tool enforces service scoping and the lookback window, and letting a
# caller touch them would defeat both. Matched only as a bare field token (not
# preceded by ``.``), so ``jsonPayload.resource_id`` is still allowed.
_FORBIDDEN_FILTER_RE = re.compile(
    r"(?<![\w.])(logName|resource|timestamp)\b",
    re.IGNORECASE,
)

# The left-hand side of each comparison in a caller filter: an identifier
# immediately followed by a Cloud Logging comparison operator.
_COMPARISON_LHS_RE = re.compile(r"([A-Za-z_][\w.]*)\s*(?:<=|>=|!=|=|<|>|:)")


def _quote(value: str) -> str:
    """Wrap a string value for a filter, escaping quotes and backslashes."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _rfc3339(moment: datetime) -> str:
    """Render a timezone-aware datetime as the RFC 3339 form filters expect."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _log_name(project: str, log: str) -> str:
    """Return a quoted ``logName=`` clause for a project's Cloud Run stream."""
    return f'logName="projects/{project}/logs/{log}"'


def error_logs_filter(project: str, service: str, start: datetime) -> str:
    """Filter for a service's ERROR+ operational logs since ``start``.

    Scopes to the two Cloud Run log streams and the service, at severity
    ``ERROR`` and above, within the lookback window.
    """
    return " AND ".join(
        [
            f"({_log_name(project, _STDERR_LOG)} OR {_log_name(project, _STDOUT_LOG)})",
            f"resource.labels.service_name={_quote(service)}",
            "severity >= ERROR",
            f"timestamp >= {_quote(_rfc3339(start))}",
        ]
    )


def audit_logs_filter(video_id: str, start: datetime) -> str:
    """Filter for the audit trail of one video since ``start``.

    Selects only entries the services mark with ``jsonPayload.audit=true`` for
    the given ``video_id`` — the significant state transitions and business
    events, not the operational chatter.
    """
    return " AND ".join(
        [
            "jsonPayload.audit=true",
            f"jsonPayload.video_id={_quote(video_id)}",
            f"timestamp >= {_quote(_rfc3339(start))}",
        ]
    )


def structured_logs_filter(
    service: str,
    user_filter: str,
    severity: str,
    start: datetime,
) -> str:
    """Combine the tool's scoping clauses with a vetted caller filter.

    ``user_filter`` must already have passed :func:`validate_user_filter`, and
    ``severity`` must be one of :data:`~logs.models.Severity`; both are
    interpolated as-is. The service, severity floor, and time bound are pinned
    by the tool and cannot be loosened by the caller filter.
    """
    return " AND ".join(
        [
            f"resource.labels.service_name={_quote(service)}",
            f"severity >= {severity}",
            f"timestamp >= {_quote(_rfc3339(start))}",
            f"({user_filter})",
        ]
    )


def around_time_filter(service: str, start: datetime, end: datetime) -> str:
    """Filter for a service's logs within the ``[start, end]`` window."""
    return " AND ".join(
        [
            f"resource.labels.service_name={_quote(service)}",
            f"timestamp >= {_quote(_rfc3339(start))}",
            f"timestamp <= {_quote(_rfc3339(end))}",
        ]
    )


def validate_user_filter(user_filter: str) -> models.ToolErrorBody | None:
    """Vet a caller-supplied filter expression, returning an error or ``None``.

    Guards ``search_structured_logs`` against filter injection: every field a
    caller compares against must be a ``jsonPayload.*`` or ``httpRequest.*``
    path, and the expression may not reference ``logName``, ``resource``, or
    ``timestamp`` — the fields through which the tool enforces service scoping
    and the lookback window. String literals are ignored, so the restriction is
    on fields filtered, not on values searched for. Returns ``None`` when the
    filter is safe to combine, or a :class:`~logs.models.ToolErrorBody` naming
    the offending construct otherwise.
    """
    stripped = user_filter.strip()
    if not stripped:
        return models.ToolErrorBody(
            code="invalid_argument",
            message="filter expression is empty",
            details={"filter": user_filter},
        )

    bare = _STRING_LITERAL_RE.sub('""', stripped)

    forbidden = _FORBIDDEN_FILTER_RE.search(bare)
    if forbidden is not None:
        field = forbidden.group(1)
        return models.ToolErrorBody(
            code="invalid_argument",
            message=(
                f"filter may not reference {field!r}; it could bypass the "
                "service or time scoping the tool enforces"
            ),
            details={"filter": user_filter},
        )

    fields_used = _COMPARISON_LHS_RE.findall(bare)
    if not fields_used:
        return models.ToolErrorBody(
            code="invalid_argument",
            message=(
                "filter expression has no recognisable field comparison; only "
                "jsonPayload.* and httpRequest.* fields may be filtered"
            ),
            details={"filter": user_filter},
        )

    for field in fields_used:
        if not field.startswith(_ALLOWED_FILTER_PREFIXES):
            return models.ToolErrorBody(
                code="invalid_argument",
                message=(
                    "filter may only reference jsonPayload.* or httpRequest.* "
                    f"fields; got {field!r}"
                ),
                details={"filter": user_filter},
            )

    return None
