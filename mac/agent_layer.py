#!/usr/bin/env python3
"""Read-only HealthBridge JSON commands and stdio MCP tools."""
import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from inspect import signature
from pathlib import Path
from statistics import mean

FRESH_SECONDS = 600  # Match the receiver clock tolerance in healthbridge.py.
NUMERIC = (
    "sleep_min", "deep_min", "rem_min", "awake_min", "awake_count",
    "steps", "active_kcal", "exercise_min", "water_ml", "daylight_min",
    "heart_rate_avg", "heart_rate_max", "resting_hr_avg", "hrv_sdnn_ms",
    "walking_hr_avg", "spo2_pct", "resp_rate", "vo2max", "bp_sys", "bp_dia", "weight_kg",
)
PARTIAL = {"steps", "active_kcal", "exercise_min"}
CLOCKS = ("sleep_start", "sleep_end")
LOGS = ("meals", "checkins", "notes", "moods")
KEYS = ("sleep_min", "water_ml", "steps", "active_kcal", "exercise_min", "resting_hr_avg", "hrv_sdnn_ms")
SAFETY = {
    "not_medical_advice": True, "no_diagnosis_or_prescription": True,
    "guidance": "Factual personal health metrics only. Do not diagnose or prescribe; "
                "suggest consulting a qualified clinician for medical concerns.",
}


def resolve_data_dir(data_dir=None):
    path = data_dir or os.getenv("HEALTHBRIDGE_DATA_DIR")
    if not path:
        config = Path(os.getenv("HEALTHBRIDGE_CONFIG", "~/.config/healthbridge/config.json")).expanduser()
        if config.is_file():
            path = json.loads(config.read_text(encoding="utf-8")).get("data_dir")
    return Path(path or "~/HealthBridge/data").expanduser()


def _iso(value):
    if isinstance(value, str) and value[10:11] in ("T", " "):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def _now(value):
    if value is None:
        return datetime.now().astimezone()
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    dt = _iso(value)
    if dt is None:
        raise ValueError("now must be an ISO 8601 timestamp")
    return dt


def _number(value):
    return type(value) in (int, float) and -sys.float_info.max <= value <= sys.float_info.max


def _invalid_constant(value):
    # Python's decoder otherwise accepts NaN and Infinity as JSON.
    raise ValueError(value)


def _dates(end, days):
    return [(end - timedelta(days=i)).isoformat() for i in reversed(range(days))]


class _Archive:
    """Read once per request so freshness, validation and metrics use the same files."""

    def __init__(self, data_dir, now, gap_hours=36.0, validate=False):
        if not _number(gap_hours) or gap_hours < 0:
            raise ValueError("gap_hours must be a nonnegative number")
        self.now = _now(now)
        self.today = self.now.date()
        self.rows = {}
        self.issues = []
        self.checked = 0
        self.malformed = []
        for path in sorted(Path(data_dir).glob("*.json")):
            daily = re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", path.stem)
            if not daily and not validate:
                continue
            self.checked += 1
            if not daily:
                self.issue(path.name, "invalid_filename", "Expected YYYY-MM-DD.json")
                continue
            self.read(path)

        sent = max((d["_sent_at"] for d in self.rows.values() if "_sent_at" in d), default=None)
        generated = max((d["generated_at"] for d in self.rows.values() if "generated_at" in d), default=None)
        hours = (self.now.timestamp() - sent) / 3600 if sent is not None else None
        alert = hours is None or hours > gap_hours
        missing = [k for k in _dates(self.today, 7) if k not in self.rows]
        streak = 0
        while (self.today - timedelta(days=streak)).isoformat() in self.rows:
            streak += 1
        status = "empty" if not self.rows else "stale" if alert else "ok"
        self.sync = {
            "ok": status == "ok", "status": status, "latest_date": max(self.rows, default=None),
            "latest_sent_at": sent, "latest_generated_at": generated.isoformat() if generated else None,
            "hours_since_last_sync": round(hours, 2) if hours is not None else None,
            "sync_gap_alert": alert, "gap_hours": gap_hours, "streak_days": streak,
            "days_present_last_7": 7 - len(missing), "missing_dates_last_7": missing,
        }

    def issue(self, file, code, message, severity="error"):
        self.issues.append(dict(file=file, severity=severity, code=code, message=message))

    def read(self, path):
        name = path.name
        try:
            row = json.loads(path.read_text(encoding="utf-8"), parse_constant=_invalid_constant)
        except (ValueError, OSError, RecursionError):
            self.issue(name, "malformed_json", "Cannot read JSON")
            self.malformed.append(name)
            return
        if not isinstance(row, dict):
            self.issue(name, "non_object", "Expected a JSON object")
            self.malformed.append(name)
            return
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            self.issue(name, "invalid_filename", "Invalid calendar date")
            self.malformed.append(name)
            return
        if row.get("date") != path.stem:
            self.issue(name, "date_mismatch", "date must match filename")
            self.malformed.append(name)
            return
        if (day - self.today).days > 1:
            self.issue(name, "future_date", "Date more than one day ahead")
            self.malformed.append(name)
            return

        # Keep usable observations when an unrelated field is bad.
        sent = row.get("_sent_at")
        try:
            if not _number(sent):
                raise ValueError
            datetime.fromtimestamp(sent, timezone.utc)
        except (ValueError, OSError, OverflowError):
            self.issue(name, "invalid_sent_at", "Missing or invalid _sent_at epoch",
                       "error" if "_sent_at" in row else "warning")
            row.pop("_sent_at", None)
        else:
            if sent > self.now.timestamp() + FRESH_SECONDS:
                self.issue(name, "future_sent_at", f"_sent_at is more than {FRESH_SECONDS} seconds ahead")
                del row["_sent_at"]
        for key in ("generated_at", *CLOCKS):
            if key not in row and key in CLOCKS:
                continue
            dt = _iso(row.get(key))
            if dt is None:
                self.issue(name, "invalid_" + key, f"Missing or invalid ISO timestamp: {key}",
                           "error" if key in row else "warning")
                row.pop(key, None)
            else:
                row[key] = dt

        def numbers(record, fields, prefix=""):
            for key in fields:
                if key in record and not _number(record[key]):
                    self.issue(name, "invalid_number", f"{prefix}{key} must be a number")
                    del record[key]

        numbers(row, NUMERIC)
        for key in ("workouts", *LOGS):
            entries = row.get(key, [])
            if not isinstance(entries, list):
                self.issue(name, "invalid_list", f"{key} must be a list")
                entries = []
            objects = []
            for index, entry in enumerate(entries):
                prefix = f"{key}[{index}]"
                if not isinstance(entry, dict):
                    self.issue(name, "invalid_entry", f"{prefix} must be an object")
                    continue
                objects.append(entry)
                if key == "workouts":
                    if type(entry.get("type")) is not int:
                        self.issue(name, "invalid_entry", f"{prefix}.type must be an integer")
                    minutes = entry.get("minutes")
                    if not _number(minutes) or minutes < 0:
                        self.issue(name, "invalid_number", f"{prefix}.minutes must be a nonnegative number")
                        entry.pop("minutes", None)
                    numbers(entry, ("active_kcal", "km", "hr_avg", "hr_max"), prefix + ".")
                    timestamps = ("start", "end")
                else:
                    field = "kind" if key == "moods" else "label"
                    if not isinstance(entry.get(field), str):
                        self.issue(name, "invalid_entry", f"{prefix}.{field} must be a string")
                    if key == "moods":
                        numbers(entry, ("valence",), prefix + ".")
                    timestamps = ("time",)
                for field in timestamps:
                    if _iso(entry.get(field)) is None:
                        self.issue(name, "invalid_entry", f"{prefix}.{field} must be an ISO timestamp")
            row[key] = objects if key == "workouts" else len(objects)  # discard free text
        self.rows[path.stem] = row


def sync_status(data_dir, now=None, gap_hours=36.0):
    archive = _Archive(data_dir, now, gap_hours)
    return {**archive.sync, "file_count": archive.checked, "malformed_files": archive.malformed,
            "safety": SAFETY}


def validate_data(data_dir, now=None, gap_hours=36.0):
    archive = _Archive(data_dir, now, gap_hours, validate=True)
    if archive.sync["sync_gap_alert"]:
        archive.issue(None, "sync_gap", "Sync overdue or no valid _sent_at", "warning")
    errors = [i for i in archive.issues if i["severity"] == "error"]
    return {"ok": not errors, "checked_files": archive.checked,
            "valid_files": archive.checked - len({i["file"] for i in errors}),
            "error_count": len(errors), "warning_count": len(archive.issues) - len(errors),
            "issues": archive.issues, "sync_status": archive.sync, "safety": SAFETY}


def _stats(values):
    return {"count": len(values), "avg": round(mean(values), 2) if values else None,
            "min": min(values, default=None), "max": max(values, default=None),
            "latest": values[-1] if values else None}


def _clock_stats(times):
    # Sync.swift's night starts at 18:00. Keep phone-local times across travel and midnight.
    stats = _stats([(t.hour * 60 + t.minute - 1080) % 1440 for t in times])
    for key in ("avg", "min", "max", "latest"):
        if stats[key] is not None:
            h, m = divmod((round(stats[key]) + 1080) % 1440, 60)
            stats[key] = f"{h:02d}:{m:02d}"
    return stats


def _window(archive, days, end):
    if type(days) is not int or days < 1:
        raise ValueError("days must be a positive integer")
    dates = _dates(end, days)
    rows = [archive.rows[k] for k in dates if k in archive.rows]
    missing = [k for k in dates if k not in archive.rows]
    today = archive.today.isoformat()
    complete = [row for row in rows if row["date"] != today]
    metrics = {}
    for key in NUMERIC:
        selected = complete if key in PARTIAL else rows
        metrics[key] = _stats([d[key] for d in selected if key in d])
    for key in CLOCKS:
        metrics[key] = _clock_stats([d[key] for d in rows if key in d])
    workouts = [w for d in rows for w in d["workouts"]]
    totals = {"sessions": len(workouts), "days_logged": sum(bool(d["workouts"]) for d in rows)}
    for key in ("minutes", "active_kcal", "km"):
        values = [w[key] for w in workouts if key in w]
        totals["total_" + key] = round(sum(values), 2) if values else None
    logs = {key: {"count": sum(d[key] for d in rows),
                  "days_logged": sum(bool(d[key]) for d in rows)} for key in LOGS}
    return {"start_date": dates[0], "end_date": dates[-1], "days_requested": days,
            "days_with_data": len(rows), "days_missing": len(missing), "missing_dates": missing,
            "partial_today_excluded": len(complete) != len(rows), "metrics": metrics, "workouts": totals, **logs}


def summary(data_dir, days=7, now=None):
    archive = _Archive(data_dir, now)
    end = archive.today
    if now is None and archive.rows:
        end = min(end, date.fromisoformat(max(archive.rows)))
    current = _window(archive, days, end)
    previous = _window(archive, days, end - timedelta(days=days))
    trend = {}
    for key in NUMERIC:
        a, b = current["metrics"][key], previous["metrics"][key]
        if min(a["count"], b["count"]) >= 2:
            trend[key] = {"previous_avg": b["avg"], "previous_count": b["count"],
                          "delta": round(a["avg"] - b["avg"], 2)}
    return {**current, "trend": trend or None, "sync_status": archive.sync, "safety": SAFETY}


def checkin_context(data_dir, days=7, now=None, gap_hours=36.0):
    archive = _Archive(data_dir, now, gap_hours)
    window = _window(archive, days, archive.today)
    metrics = window.pop("metrics")
    window["metrics"] = {k: {"avg": metrics[k]["avg"], "count": metrics[k]["count"]} for k in KEYS}
    latest = archive.rows.get(archive.sync["latest_date"])
    day = None
    if latest:
        day = {k: latest[k] for k in ("date", *KEYS) if k in latest}
        day.update({k: latest[k] for k in LOGS})
        day["workouts"] = len(latest["workouts"])
    gaps = {"missing_dates": window.pop("missing_dates"), "sync_gap_alert": archive.sync["sync_gap_alert"],
            "malformed_file_count": len(archive.malformed)}
    sync = {k: archive.sync[k] for k in ("ok", "status", "hours_since_last_sync", "sync_gap_alert",
                                        "gap_hours", "streak_days", "days_present_last_7")}
    return {"schema_version": 1, "generated_at": archive.now.isoformat(), "sync_status": sync,
            "window_summary": window, "latest_day": day, "data_gaps": gaps, "safety": SAFETY}


# Both entry points expose the same read-only operations. Only the launcher selects a directory.
COMMANDS = {
    "sync-status": (sync_status, "Check sync freshness and seven-day coverage"),
    "summary": (summary, "Summarize daily metrics and compare previous averages"),
    "checkin-context": (checkin_context, "Get compact metrics and gaps for a check-in"),
    "data-doctor": (validate_data, "Validate daily JSON and report sync gaps"),
}
OPTIONS = {
    "now": {"type": "string", "description": "ISO 8601 reference timestamp"},
    "days": {"type": "integer", "minimum": 1, "default": 7},
    "gap_hours": {"type": "number", "minimum": 0, "default": 36},
}


def _options(fn):
    return {k: OPTIONS[k] for k in signature(fn).parameters if k in OPTIONS}


def _compact(obj):
    return json.dumps(obj, separators=(",", ":"), allow_nan=False)


def _rpc(method, params, data_dir):
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"protocolVersion": version if version in ("2024-11-05", "2025-03-26", "2025-11-25") else "2025-06-18",
                "capabilities": {"tools": {}}, "serverInfo": {"name": "healthbridge", "version": "1.0"}}
    if method == "ping":
        return {}
    tools = {"healthbridge_" + fn.__name__: (fn, desc) for fn, desc in COMMANDS.values()}
    if method == "tools/list":
        return {"tools": [{"name": name, "description": desc,
                           "inputSchema": {"type": "object", "properties": _options(fn),
                                           "additionalProperties": False}}
                          for name, (fn, desc) in tools.items()]}
    if method == "tools/call":
        fn, _ = tools[params["name"]]
        args = params.get("arguments", {})
        if not isinstance(args, dict) or args.keys() - _options(fn).keys():
            raise ValueError
        if "now" in args and not isinstance(args["now"], str):
            raise ValueError
        result = fn(data_dir, **args)
        return {"content": [{"type": "text", "text": _compact(result)}],
                "structuredContent": result, "isError": False}
    raise NotImplementedError


def _rpc_error(code, message, request_id=None):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _handle_line(line, data_dir):
    try:
        request = json.loads(line, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        return _rpc_error(-32700, "Parse error")

    if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
            or not isinstance(request.get("method"), str)):
        return _rpc_error(-32600, "Invalid Request")
    if "id" not in request:
        return None  # notification
    request_id = request["id"]
    if request_id is not None and type(request_id) not in (str, int) and not _number(request_id):
        return _rpc_error(-32600, "Invalid Request")

    try:
        params = request.get("params", {})
        if not isinstance(params, dict):
            raise ValueError
        result = _rpc(request["method"], params, data_dir)
    except NotImplementedError:
        return _rpc_error(-32601, "Method not found", request_id)
    except (KeyError, TypeError, ValueError, OverflowError):
        return _rpc_error(-32602, "Invalid tool or parameters", request_id)
    except Exception:
        return _rpc_error(-32603, "Internal error", request_id)
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def mcp(data_dir):
    # Decode each line independently so invalid bytes cannot break the stream.
    for line in getattr(sys.stdin, "buffer", sys.stdin):
        reply = None
        try:
            reply = _handle_line(line, data_dir)
            if reply is None:
                continue
            output = _compact(reply)
        except Exception:
            # Keep unexpected decoding or serialization failures local to this line.
            request_id = reply["id"] if reply else None
            output = _compact(_rpc_error(-32603, "Internal error", request_id))
        print(output, flush=True)
    return 0


def add_commands(sub):
    for name, (fn, desc) in {**COMMANDS, "mcp": (mcp, "Run the stdio MCP server")}.items():
        parser = sub.add_parser(name, help=desc, aliases=["validate"] if fn == validate_data else [])
        parser.set_defaults(operation=fn)
        parser.add_argument("--data-dir", metavar="PATH")
        for key in _options(fn):
            parser.add_argument("--" + key.replace("_", "-"), default=argparse.SUPPRESS,
                                type={"days": int, "gap_hours": float, "now": str}[key])
        if fn == validate_data:
            parser.add_argument("--strict", action="store_true")


def run(args, parser):
    options = vars(args).copy()
    options.pop("cmd", None)
    fn = options.pop("operation")
    strict = options.pop("strict", False)
    try:
        result = fn(resolve_data_dir(options.pop("data_dir")), **options)
    except (ValueError, OverflowError, OSError) as exc:
        parser.error(str(exc))
    if fn == mcp:
        return result
    print(_compact(result))
    return int(strict and result["error_count"] > 0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    add_commands(ap.add_subparsers(required=True))
    sys.exit(run(ap.parse_args(), ap))
