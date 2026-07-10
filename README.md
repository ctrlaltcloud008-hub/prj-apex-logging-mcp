# prj-apex-logging-mcp

Read-only MCP server exposing Cloud Logging to the Apex **Data Collection
Agent**. It translates structured query parameters into Cloud Logging
`entries.list` calls and returns log entries normalized to a single, stable
shape regardless of which service produced them.

## Tools

| Tool | Purpose |
| --- | --- |
| `get_error_logs` | A service's `ERROR`-and-above operational logs over a recent window (newest first). |
| `get_audit_logs` | The `audit=true` trail for one `video_id`, oldest first — a timeline of significant state transitions. |
| `search_structured_logs` | A caller-supplied filter over `jsonPayload.*` / `httpRequest.*` fields, scoped to a service, severity floor, and window. |
| `get_logs_around_time` | Everything a service logged within a window centered on a moment — for correlating events around a known incident. |

## Prompts

| Prompt | Purpose |
| --- | --- |
| `reconstruct_incident_timeline` | A parameterized template that walks the tools — audit trail first, then operational and correlated logs — to reconstruct what happened to a video and localize the failure. |

The tools expose raw log entries; this prompt encodes *how* to read them,
turning the audit-first investigation methodology into a reusable workflow the
agent can invoke directly.

## Normalized entries

Every tool returns `LogEntry` objects with the same fields regardless of the
source service, because the prj-apex services log structured JSON with a
mandatory field set:

```
timestamp, severity, service, message, request_id, video_id,
user_id, outcome, audit, error, raw
```

The named fields are read straight from `jsonPayload`; `raw` carries the full
payload so callers can reach service-specific fields without a second query. A
`textPayload` line becomes `message` with an empty `raw`.

### Audit first

For "what happened to video X?", `get_audit_logs` is the reliable starting
point: audit entries mark every significant state transition and business
event, in timestamp order, so they read as a timeline. The operational logs add
the cause once the audit trail localizes the failure.

### Filter injection prevention

`search_structured_logs` accepts a raw filter expression but pins the service,
severity floor, and time window itself. The caller filter is validated before
use: it may only reference `jsonPayload.*` and `httpRequest.*` fields, and may
not touch `logName`, `resource`, or `timestamp` — the fields through which the
tool enforces its scoping. String *values* are unrestricted, so searching a
message for the word "timestamp" is fine; filtering on the `timestamp` field is
not.

## Running

```bash
uv run logs                 # run the MCP server (streamable-HTTP, port 8091)
ENV=local uv run logs       # run without attaching Cloud Logging for app logs
```

The query path authenticates via Application Default Credentials — in
deployment, the Workload Identity of the Data Collection Agent's GKE pod. The
project is taken from those credentials, so callers never pass a project ID.

Required role: `roles/logging.viewer` on the GCP project.

## Development

```bash
uv run pytest               # run all tests (fully offline)
uv run ruff check src       # lint
uv run ruff format src      # format
```

Tests patch the Cloud Logging client and Application Default Credentials, so no
GCP access or network is needed.
