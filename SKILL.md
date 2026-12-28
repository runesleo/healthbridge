---
name: healthbridge
description: Read local HealthBridge sync status, daily metrics and data gaps for personal check-ins or reminder checks.
---

Run from the repository root with Python 3.9+. Codex, Claude Code and Grok Bot can read one JSON object from stdout or launch `python3 mac/agent_layer.py mcp` over stdio. Set the client's working directory to the repository root. Each tool returns the same JSON in `structuredContent` and text.

| CLI after `python3 mac/healthbridge.py` | MCP tool | Result |
|---|---|---|
| `sync-status` | `healthbridge_sync_status` | Latest sync, seven-day coverage, streak and malformed files |
| `summary --days 30` | `healthbridge_summary` | Metric counts, averages, ranges, latest observations, workouts, logs and previous-window deltas |
| `checkin-context --days 7` | `healthbridge_checkin_context` | Compact window through today, latest day and gaps. Start here for reminders |
| `data-doctor --strict` | `healthbridge_validate_data` | File counts and issues. CLI-only `--strict` exits 1 on errors |

- Pass `--data-dir PATH` at launch. Otherwise resolution follows `HEALTHBRIDGE_DATA_DIR`, then `data_dir` in `HEALTHBRIDGE_CONFIG` (default `~/.config/healthbridge/config.json`), then `~/HealthBridge/data`. Tools cannot change directories.
- All tools accept optional `now` (CLI `--now`, ISO 8601). Timestamps without an offset are interpreted as UTC. Summary and check-in accept `days` (default 7). Summary defaults to the latest file date, capped at today. Today's steps, active kcal and exercise are excluded from aggregates.
- Except for summary, set `gap_hours` with `--gap-hours`. Ignore `_sent_at` values more than 10 minutes ahead of the reference time. Flag a gap when the latest valid `_sent_at` is absent or more than 36 hours old by default. Mention stale sync and missing dates first. Treat nulls as unknown. A missing log cannot establish that an activity was skipped.
- Keep results private. Share only authorized aggregates. Never send raw files, notes, profile or secrets. Report facts and counts only. Follow `safety` on every result. Do not diagnose, prescribe or recommend treatment. Refer medical concerns to a qualified clinician.
