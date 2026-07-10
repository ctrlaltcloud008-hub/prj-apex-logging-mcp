"""Reusable investigation prompts for the logging-mcp server.

Tools expose raw log entries; a prompt encodes *how* to read them to
reconstruct what happened to a video. ``reconstruct_incident_timeline`` turns
the audit-first investigation methodology into a parameterized template the
Apex Data Collection Agent can invoke, rather than leaving it implicit.
"""

from __future__ import annotations

import logs


@logs.mcp.prompt(tags=["logs", "investigation"])
def reconstruct_incident_timeline(video_id: str, service: str) -> str:
    """Guide a structured reconstruction of what happened to one video.

    ``video_id`` is the video to investigate; ``service`` is the service most
    suspected of the failure (used for the operational-log steps). The prompt
    walks the tools audit-trail first, then narrows to operational and
    correlated logs around the moment things went wrong.
    """
    return f"""\
You are reconstructing what happened to video `{video_id}`, with \
`{service}` as the prime suspect. Your goal is a timeline: the ordered events \
the pipeline recorded for this video, and where they broke down.

Work through these steps, using each tool's output before moving on:

1. Call `get_audit_logs("{video_id}")`. The audit trail is the backbone of the
   timeline: every significant state transition and business event, in
   ascending time order. Read each entry's `outcome` (`success` / `failure`),
   `service`, and `message`. The first entry whose `outcome` is `failure` — or
   the point where the expected next transition is simply missing — localizes
   *when* and *in which service* the incident began. Note that entry's
   `timestamp` and `service`; you will center the next steps on them.

2. Call `get_error_logs("{service}")` (or the service the audit trail
   implicated, if different). Look for ERROR/CRITICAL entries whose `video_id`
   matches and whose `error` field explains the failed transition. A matching
   error here turns "the audit log shows a failure" into a concrete cause.

3. Call `get_logs_around_time("<implicated service>", "<failure timestamp>")`
   using the timestamp from step 1. This widens the view to everything the
   service logged in the moments around the failure — not just errors —
   surfacing the immediately preceding events (a timeout, a downstream call,
   an unexpected input) that the audit and error logs alone do not show.

4. If you need to confirm a specific hypothesis, call
   `search_structured_logs("<service>", "<filter>")` with a filter over
   `jsonPayload.*` / `httpRequest.*` fields (e.g.
   `jsonPayload.request_id="<id>"` to follow one request across the window).
   The filter may not touch `logName`, `resource`, or `timestamp` — the tool
   scopes those for you.

Conclude with: the ordered timeline of events for this video, the point of
failure (when, which service, what `outcome`), the most likely cause backed by
the specific log entry that evidences it, and the next action to confirm or
remediate.
"""
