"""Unit tests for the logging-mcp tool helpers.

The Cloud Logging client is never contacted: tests patch
``tools.logging_v2.Client`` so the query path runs offline, and patch
``_resolve.google.auth.default`` so project resolution needs no credentials.
The guarantees under test are that filter injection is rejected and that the
tools' service/time scoping is always applied.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock

from google.api_core import exceptions as gcp_exceptions

from logs import _filters, _format, _resolve, models, prompts, tools

START = datetime(2026, 6, 14, 0, 0, 0, tzinfo=UTC)

# --- filter construction ---------------------------------------------------


def test_error_logs_filter_scopes_service_severity_and_streams():
    f = _filters.error_logs_filter("proj", "prj-apex-probe-service", START)
    assert "run.googleapis.com%2Fstderr" in f
    assert "run.googleapis.com%2Fstdout" in f
    assert 'resource.labels.service_name="prj-apex-probe-service"' in f
    assert "severity >= ERROR" in f
    assert 'timestamp >= "2026-06-14T00:00:00Z"' in f


def test_audit_logs_filter_pins_audit_flag_and_video():
    f = _filters.audit_logs_filter("vid-42", START)
    assert "jsonPayload.audit=true" in f
    assert 'jsonPayload.video_id="vid-42"' in f


def test_around_time_filter_bounds_both_sides():
    end = datetime(2026, 6, 14, 0, 10, 0, tzinfo=UTC)
    f = _filters.around_time_filter("svc", START, end)
    assert 'timestamp >= "2026-06-14T00:00:00Z"' in f
    assert 'timestamp <= "2026-06-14T00:10:00Z"' in f


def test_structured_logs_filter_wraps_user_filter_and_keeps_scope():
    f = _filters.structured_logs_filter(
        "svc", 'jsonPayload.outcome="failure"', "WARNING", START
    )
    assert 'resource.labels.service_name="svc"' in f
    assert "severity >= WARNING" in f
    assert '(jsonPayload.outcome="failure")' in f


def test_quote_escapes_injection_attempt():
    # A service name carrying a quote cannot break out of the string literal.
    f = _filters.error_logs_filter("proj", 'svc" OR severity>=DEFAULT', START)
    assert 'service_name="svc\\" OR severity>=DEFAULT"' in f


# --- filter validation (injection prevention) ------------------------------


def test_validate_user_filter_accepts_whitelisted_fields():
    assert _filters.validate_user_filter('jsonPayload.outcome="failure"') is None
    assert (
        _filters.validate_user_filter(
            'jsonPayload.request_id="r1" AND httpRequest.status>=500'
        )
        is None
    )


def test_validate_user_filter_rejects_logname_resource_timestamp():
    for bad in (
        'logName="projects/p/logs/x"',
        'resource.labels.service_name="other"',
        'timestamp >= "2026-01-01T00:00:00Z"',
    ):
        result = _filters.validate_user_filter(bad)
        assert isinstance(result, models.ToolErrorBody)
        assert result.code == "invalid_argument"


def test_validate_user_filter_rejects_non_whitelisted_field():
    result = _filters.validate_user_filter('labels.foo="bar"')
    assert isinstance(result, models.ToolErrorBody)
    assert "jsonPayload" in result.message


def test_validate_user_filter_rejects_empty():
    result = _filters.validate_user_filter("   ")
    assert isinstance(result, models.ToolErrorBody)


def test_validate_user_filter_allows_forbidden_word_inside_a_value():
    # "timestamp" appears only inside a string value, not as a field reference.
    assert (
        _filters.validate_user_filter('jsonPayload.message="timestamp expired"') is None
    )


# --- entry normalisation ---------------------------------------------------


def _struct_entry(payload, severity="ERROR", service="prj-apex-probe-service"):
    return SimpleNamespace(
        payload=payload,
        severity=severity,
        resource=SimpleNamespace(labels={"service_name": service}),
        timestamp=SimpleNamespace(isoformat=lambda: "2026-06-14T00:00:00+00:00"),
    )


def test_normalize_struct_entry_maps_mandatory_fields():
    entry = _struct_entry(
        {
            "message": "probe failed",
            "request_id": "req-1",
            "video_id": "vid-1",
            "user_id": "user-1",
            "outcome": "failure",
            "audit": True,
            "error": "boom",
            "extra": "kept",
        }
    )
    log = _format.normalize_entry(entry)
    assert log.message == "probe failed"
    assert log.request_id == "req-1"
    assert log.video_id == "vid-1"
    assert log.user_id == "user-1"
    assert log.outcome == "failure"
    assert log.audit is True
    assert log.error == "boom"
    assert log.service == "prj-apex-probe-service"
    assert log.raw["extra"] == "kept"


def test_normalize_text_entry_uses_text_as_message_and_empty_raw():
    log = _format.normalize_entry(_struct_entry("plain text line"))
    assert log.message == "plain text line"
    assert log.raw == {}
    assert log.video_id is None
    assert log.audit is False


def test_normalize_coerces_string_audit_flag():
    log = _format.normalize_entry(_struct_entry({"message": "m", "audit": "true"}))
    assert log.audit is True


# --- timestamp parsing -----------------------------------------------------


def test_parse_iso8601_handles_zulu_and_naive():
    assert tools._parse_iso8601("2026-06-14T00:00:00Z") == START
    # A naive timestamp is read as UTC.
    assert tools._parse_iso8601("2026-06-14T00:00:00") == START


def test_parse_iso8601_rejects_garbage():
    result = tools._parse_iso8601("not-a-time")
    assert isinstance(result, models.ToolErrorBody)
    assert result.code == "invalid_argument"


# --- query path ------------------------------------------------------------


def _patched_client(entries):
    """Patch ``logging_v2.Client`` so ``list_entries`` yields ``entries``."""
    client_cls = mock.MagicMock()
    client_cls.return_value.list_entries.return_value = entries
    return client_cls


def test_query_entries_truncates_to_limit_and_passes_scope():
    entries = [_struct_entry({"message": f"m{i}"}) for i in range(5)]
    client_cls = _patched_client(entries)

    with mock.patch.object(tools.logging_v2, "Client", client_cls):
        result = tools._query_entries("proj", "FILTER", tools._DESCENDING, limit=3)

    assert isinstance(result, list)
    assert [e.message for e in result] == ["m0", "m1", "m2"]
    kwargs = client_cls.return_value.list_entries.call_args.kwargs
    assert kwargs["resource_names"] == ["projects/proj"]
    assert kwargs["filter_"] == "FILTER"
    assert kwargs["order_by"] == tools._DESCENDING
    assert kwargs["max_results"] == 3


def test_query_entries_wraps_api_error():
    client_cls = mock.MagicMock()
    client_cls.return_value.list_entries.side_effect = gcp_exceptions.PermissionDenied(
        "nope"
    )

    with mock.patch.object(tools.logging_v2, "Client", client_cls):
        result = tools._query_entries("proj", "FILTER", tools._DESCENDING, limit=10)

    assert isinstance(result, models.ToolErrorBody)
    assert result.code == "PermissionDenied"


# --- collectors ------------------------------------------------------------


def _patched_auth():
    """Patch ADC so project resolution returns ``proj`` without credentials."""
    return mock.patch.object(
        _resolve.google.auth, "default", return_value=(None, "proj")
    )


def test_collect_audit_logs_reads_ascending():
    client_cls = _patched_client([_struct_entry({"message": "m", "audit": True})])

    with _patched_auth(), mock.patch.object(tools.logging_v2, "Client", client_cls):
        result = tools._collect_audit_logs("vid-1", minutes=60)

    assert isinstance(result, list)
    kwargs = client_cls.return_value.list_entries.call_args.kwargs
    assert kwargs["order_by"] == tools._ASCENDING
    assert 'jsonPayload.video_id="vid-1"' in kwargs["filter_"]


def test_collect_structured_logs_rejects_bad_filter_without_querying():
    client_cls = _patched_client([])

    with _patched_auth(), mock.patch.object(tools.logging_v2, "Client", client_cls):
        result = tools._collect_structured_logs(
            "svc", 'logName="x"', minutes=60, severity="DEFAULT", limit=10
        )

    assert isinstance(result, models.ToolErrorBody)
    assert result.code == "invalid_argument"
    client_cls.return_value.list_entries.assert_not_called()


def test_collect_error_logs_clamps_limit_to_hard_max():
    client_cls = _patched_client([])

    with _patched_auth(), mock.patch.object(tools.logging_v2, "Client", client_cls):
        tools._collect_error_logs("svc", minutes=99_999, limit=10_000)

    kwargs = client_cls.return_value.list_entries.call_args.kwargs
    assert kwargs["max_results"] == tools._HARD_MAX_LIMIT


def test_collect_logs_around_time_rejects_bad_timestamp():
    client_cls = _patched_client([])

    with _patched_auth(), mock.patch.object(tools.logging_v2, "Client", client_cls):
        result = tools._collect_logs_around_time(
            "svc", "not-a-time", window_seconds=300, limit=10
        )

    assert isinstance(result, models.ToolErrorBody)
    client_cls.return_value.list_entries.assert_not_called()


def test_collect_logs_around_time_missing_project_is_error():
    with mock.patch.object(_resolve.google.auth, "default", return_value=(None, None)):
        result = tools._collect_logs_around_time(
            "svc", "2026-06-14T00:00:00Z", window_seconds=300, limit=10
        )

    assert isinstance(result, models.ToolErrorBody)
    assert result.code == "invalid_argument"


# --- investigation prompt --------------------------------------------------


def test_reconstruct_incident_timeline_prompt_renders():
    text = prompts.reconstruct_incident_timeline("vid-1", "prj-apex-probe-service")

    assert "vid-1" in text
    assert "prj-apex-probe-service" in text
    for tool_name in (
        "get_audit_logs",
        "get_error_logs",
        "get_logs_around_time",
        "search_structured_logs",
    ):
        assert tool_name in text
