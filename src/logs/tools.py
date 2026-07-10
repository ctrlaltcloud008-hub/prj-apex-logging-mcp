from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from fastmcp import Context
from fastmcp.utilities import tasks
from google.api_core import exceptions as gcp_exceptions
from google.cloud import logging_v2
from mcp import types

import logs
from logs import _filters, _format, _resolve, models

_READONLY_ANNOTATIONS = types.ToolAnnotations(
    readOnlyHint=True,
    openWorldHint=True,
)

# Lookback windows are capped at 24 hours: the Data Collection Agent reads logs
# around a live incident, and a wider window mostly costs latency and quota.
_MAX_MINUTES = 1440

# Page size and result caps. The Cloud Logging API returns at most 1000 entries
# per page; we page through transparently but never return more than the hard
# max, regardless of the requested limit.
_DEFAULT_LIMIT = 100
_HARD_MAX_LIMIT = 500
_PAGE_SIZE = 100

# Widest window get_logs_around_time will center on a timestamp (one hour each
# side), so a single correlation query cannot fan out across a whole day.
_MAX_WINDOW_SECONDS = 3600

# Cloud Logging order_by values; we read newest-first for operational queries
# and oldest-first for an audit trail read as a timeline.
_DESCENDING = "timestamp desc"
_ASCENDING = "timestamp asc"


@logs.mcp.tool(
    annotations=_READONLY_ANNOTATIONS,
    tags=["logs"],
    timeout=120,
    task=tasks.TaskConfig(mode="optional"),
)
async def get_error_logs(
    service: str,
    ctx: Context,
    minutes: int = 60,
    limit: int = _DEFAULT_LIMIT,
) -> models.ToolErrorBody | list[models.LogEntry]:
    """Read a service's ERROR-and-above logs over a recent window.

    ``service`` is the Cloud Run service name (e.g. ``prj-apex-probe-service``).
    ``minutes`` is the lookback window, capped at 1440 (24 hours); ``limit`` is
    the maximum number of entries to return (default 100, hard max 500). Entries
    are returned newest first, normalised to the :class:`~logs.models.LogEntry`
    shape. The project is taken from Application Default Credentials.
    """
    await ctx.info(f"Reading error logs for {service!r} over {minutes}m")
    # The Cloud Logging client is blocking; run it off the event loop.
    result = await asyncio.to_thread(_collect_error_logs, service, minutes, limit)
    return await _report(ctx, "get_error_logs", result)


def _collect_error_logs(
    service: str, minutes: int, limit: int
) -> models.ToolErrorBody | list[models.LogEntry]:
    project = _resolve.resolve_project()
    if isinstance(project, models.ToolErrorBody):
        return project

    minutes = max(1, min(minutes, _MAX_MINUTES))
    limit = max(1, min(limit, _HARD_MAX_LIMIT))
    start = datetime.now(UTC) - timedelta(minutes=minutes)

    filter_str = _filters.error_logs_filter(project, service, start)
    return _query_entries(project, filter_str, _DESCENDING, limit)


@logs.mcp.tool(
    annotations=_READONLY_ANNOTATIONS,
    tags=["logs", "audit"],
    timeout=120,
    task=tasks.TaskConfig(mode="optional"),
)
async def get_audit_logs(
    video_id: str,
    ctx: Context,
    minutes: int = 60,
) -> models.ToolErrorBody | list[models.LogEntry]:
    """Read the audit trail for one video, oldest entry first.

    Selects only entries the services mark ``audit=true`` for ``video_id`` — the
    significant state transitions and business events — over the last
    ``minutes`` (default 60, capped at 1440). Returned in ascending timestamp
    order so the entries read as a timeline, which is the more reliable basis
    for "what happened to video X?" than the operational logs.
    """
    await ctx.info(f"Reading audit trail for video {video_id!r} over {minutes}m")
    # The Cloud Logging client is blocking; run it off the event loop.
    result = await asyncio.to_thread(_collect_audit_logs, video_id, minutes)
    return await _report(ctx, "get_audit_logs", result)


def _collect_audit_logs(
    video_id: str, minutes: int
) -> models.ToolErrorBody | list[models.LogEntry]:
    project = _resolve.resolve_project()
    if isinstance(project, models.ToolErrorBody):
        return project

    minutes = max(1, min(minutes, _MAX_MINUTES))
    start = datetime.now(UTC) - timedelta(minutes=minutes)

    filter_str = _filters.audit_logs_filter(video_id, start)
    # The full trail in timestamp order; capped at the hard max as a safety net.
    return _query_entries(project, filter_str, _ASCENDING, _HARD_MAX_LIMIT)


@logs.mcp.tool(
    annotations=_READONLY_ANNOTATIONS,
    tags=["logs", "search"],
    timeout=120,
    task=tasks.TaskConfig(mode="optional"),
)
async def search_structured_logs(
    service: str,
    filter: str,
    ctx: Context,
    minutes: int = 60,
    severity: models.Severity = "DEFAULT",
    limit: int = _DEFAULT_LIMIT,
) -> models.ToolErrorBody | list[models.LogEntry]:
    """Search a service's structured logs with a caller-supplied filter.

    ``filter`` is a Cloud Logging filter expression appended to the tool's own
    service, severity, and time scoping. For safety it may only reference
    ``jsonPayload.*`` and ``httpRequest.*`` fields — never ``logName``,
    ``resource``, or ``timestamp`` — and is rejected otherwise. ``severity`` is
    a floor (default ``DEFAULT``, i.e. everything); ``minutes`` is the lookback
    (capped at 1440) and ``limit`` the max entries (default 100, hard max 500).
    Entries are returned newest first.
    """
    await ctx.info(f"Searching {service!r} logs over {minutes}m: {filter!r}")
    # The Cloud Logging client is blocking; run it off the event loop.
    result = await asyncio.to_thread(
        _collect_structured_logs, service, filter, minutes, severity, limit
    )
    return await _report(ctx, "search_structured_logs", result)


def _collect_structured_logs(
    service: str,
    user_filter: str,
    minutes: int,
    severity: str,
    limit: int,
) -> models.ToolErrorBody | list[models.LogEntry]:
    project = _resolve.resolve_project()
    if isinstance(project, models.ToolErrorBody):
        return project

    invalid = _filters.validate_user_filter(user_filter)
    if invalid is not None:
        return invalid

    minutes = max(1, min(minutes, _MAX_MINUTES))
    limit = max(1, min(limit, _HARD_MAX_LIMIT))
    start = datetime.now(UTC) - timedelta(minutes=minutes)

    filter_str = _filters.structured_logs_filter(service, user_filter, severity, start)
    return _query_entries(project, filter_str, _DESCENDING, limit)


@logs.mcp.tool(
    annotations=_READONLY_ANNOTATIONS,
    tags=["logs", "correlation"],
    timeout=120,
    task=tasks.TaskConfig(mode="optional"),
)
async def get_logs_around_time(
    service: str,
    timestamp: str,
    ctx: Context,
    window_seconds: int = 300,
    limit: int = _DEFAULT_LIMIT,
) -> models.ToolErrorBody | list[models.LogEntry]:
    """Read a service's logs in a window centered on a moment.

    ``timestamp`` is an ISO 8601 instant (a naive value is read as UTC);
    ``window_seconds`` (default 300, capped at 3600) sets the half-width, so the
    query covers ``[timestamp - window, timestamp + window]``. Useful for
    correlating what a service was doing around a known incident moment.
    Entries are returned newest first, up to ``limit`` (default 100, hard max
    500).
    """
    await ctx.info(
        f"Reading {service!r} logs within {window_seconds}s of {timestamp!r}"
    )
    # The Cloud Logging client is blocking; run it off the event loop.
    result = await asyncio.to_thread(
        _collect_logs_around_time, service, timestamp, window_seconds, limit
    )
    return await _report(ctx, "get_logs_around_time", result)


def _collect_logs_around_time(
    service: str,
    timestamp: str,
    window_seconds: int,
    limit: int,
) -> models.ToolErrorBody | list[models.LogEntry]:
    project = _resolve.resolve_project()
    if isinstance(project, models.ToolErrorBody):
        return project

    center = _parse_iso8601(timestamp)
    if isinstance(center, models.ToolErrorBody):
        return center

    window_seconds = max(1, min(window_seconds, _MAX_WINDOW_SECONDS))
    limit = max(1, min(limit, _HARD_MAX_LIMIT))
    start = center - timedelta(seconds=window_seconds)
    end = center + timedelta(seconds=window_seconds)

    filter_str = _filters.around_time_filter(service, start, end)
    return _query_entries(project, filter_str, _DESCENDING, limit)


def _query_entries(
    project: str,
    filter_str: str,
    order_by: str,
    limit: int,
) -> models.ToolErrorBody | list[models.LogEntry]:
    """Run an ``entries.list`` query and normalise the results.

    Pages through the Cloud Logging API transparently (the client follows
    ``pageToken``), stopping at ``limit`` entries. GCP call failures are caught
    and returned as a :class:`~logs.models.ToolErrorBody` rather than raised.
    """
    try:
        client = logging_v2.Client()
        iterator = client.list_entries(
            resource_names=[f"projects/{project}"],
            filter_=filter_str,
            order_by=order_by,
            page_size=min(limit, _PAGE_SIZE),
            max_results=limit,
        )
        entries: list[models.LogEntry] = []
        for entry in iterator:
            entries.append(_format.normalize_entry(entry))
            if len(entries) >= limit:
                break
        return entries
    except gcp_exceptions.GoogleAPICallError as exc:
        return models.ToolErrorBody(
            code=type(exc).__name__,
            message=str(exc),
            details={"filter": filter_str},
        )


def _parse_iso8601(value: str) -> datetime | models.ToolErrorBody:
    """Parse an ISO 8601 timestamp, treating a naive value as UTC."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        return models.ToolErrorBody(
            code="invalid_argument",
            message=f"could not parse timestamp {value!r} as ISO 8601: {exc}",
            details={"timestamp": value},
        )
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


async def _report(
    ctx: Context,
    tool_name: str,
    result: models.ToolErrorBody | list[models.LogEntry],
) -> models.ToolErrorBody | list[models.LogEntry]:
    """Emit a closing Context message for a tool and pass the result through."""
    if isinstance(result, models.ToolErrorBody):
        await ctx.warning(f"{tool_name} failed: {result.message}")
    else:
        await ctx.info(f"{tool_name} returned {len(result)} entr(y/ies)")
    return result
