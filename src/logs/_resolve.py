"""Resolve the GCP project the log queries run against.

Agent callers (such as the Apex Data Collection Agent) need not know project
IDs: the project is taken from Application Default Credentials — the Workload
Identity of the pod the MCP runs in. Failures are returned as ``ToolErrorBody``
values, never raised.
"""

from __future__ import annotations

import google.auth
from google.auth import exceptions as auth_exceptions

from logs import models


def resolve_project() -> str | models.ToolErrorBody:
    """Return the GCP project from Application Default Credentials.

    The project scopes every ``logName`` and ``resource_names`` value the tools
    build, so callers never pass a project ID. A missing project or absent
    credentials is returned as a :class:`~logs.models.ToolErrorBody`.
    """
    try:
        _, project = google.auth.default()
    except auth_exceptions.DefaultCredentialsError as exc:
        return models.ToolErrorBody(
            code=type(exc).__name__,
            message=(
                "no project could be resolved from Application Default "
                f"Credentials: {exc}"
            ),
        )

    if not project:
        return models.ToolErrorBody(
            code="invalid_argument",
            message=(
                "Application Default Credentials supplied no project; the MCP "
                "must run with a Workload Identity bound to a GCP project"
            ),
        )

    return project
