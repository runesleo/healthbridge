"""Synthetic tests for the read-only interfaces. No receiver or HealthKit needed."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import agent_layer as agent
else:
    import agent_layer as agent

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.fromisoformat("2026-12-28T00:30:00+08:00")
ISO = NOW.isoformat()
WORKOUT = {"type": 37, "start": (NOW - timedelta(minutes=12.5)).isoformat(), "end": ISO, "minutes": 12.5}
LOG = {"time": ISO, "label": "private"}
MOOD = {"time": ISO, "kind": "moment"}


class AgentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.data = self.home / "data"
        self.data.mkdir()
        env = patch.dict(os.environ, HOME=tmp.name, HEALTHBRIDGE_CONFIG=str(self.home / "config.json"),
                         HEALTHBRIDGE_DATA_DIR="")
        env.start()
        self.addCleanup(env.stop)

    def write(self, offset=0, **fields):
        dt = NOW - timedelta(days=offset)
        key = dt.date().isoformat()
        row = {"date": key, "_sent_at": dt.timestamp(), "generated_at": dt.isoformat(), **fields}
        path = self.data / (key + ".json")
        path.write_text(json.dumps(row))
        return path

    def week(self):
        for i in range(7):
            self.write(i, sleep_min=420+i, steps=1000*i, water_ml=800, exercise_min=i,
                       active_kcal=10*i, resting_hr_avg=61, hrv_sdnn_ms=42,
                       workouts=[{**WORKOUT, "active_kcal": 90, "km": 1.25}],
                       meals=[LOG], notes=[LOG],
                       checkins=[LOG, LOG], moods=[{**MOOD, "valence": 0.1}])

    def cli(self, *args, cwd=ROOT, stdin="", code=0):
        proc = subprocess.run([sys.executable, *args], cwd=cwd, text=True, input=stdin,
                              capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, code, proc.stderr)
        self.assertEqual(proc.stderr, "")
        return proc.stdout

    def test_week(self):
        self.week()
        s = agent.sync_status(self.data, NOW)
        self.assertTrue(s["ok"])
        self.assertEqual((s["file_count"], s["streak_days"], s["days_present_last_7"]), (7, 7, 7))
        self.assertEqual(s["missing_dates_last_7"], [])
        for n in (7, 30):
            w = agent.summary(self.data, n, ISO)
            self.assertEqual((w["days_requested"], w["days_with_data"], w["days_missing"]), (n, 7, n-7))
            self.assertEqual(w["metrics"]["sleep_min"], dict(count=7, avg=423, min=420, max=426, latest=420))
            self.assertEqual(w["workouts"], dict(sessions=7, days_logged=7, total_minutes=87.5,
                                                 total_active_kcal=630, total_km=8.75))
            for key in ("meals", "notes", "moods", "checkins"):
                self.assertEqual(w[key], dict(count=14 if key == "checkins" else 7, days_logged=7))
        c = agent.checkin_context(self.data, now=NOW)
        self.assertEqual(c["latest_day"]["steps"], 0)
        self.assertEqual(c["window_summary"]["metrics"]["water_ml"], {"count": 7, "avg": 800})
        self.assertEqual(c["data_gaps"]["missing_dates"], [])
        d = agent.validate_data(self.data, NOW)
        self.assertTrue(d["ok"])
        self.assertEqual((d["checked_files"], d["valid_files"], d["issues"]), (7, 7, []))
        for result in (s, w, c, d):
            self.assertTrue(result["safety"]["no_diagnosis_or_prescription"])
            self.assertNotIn("private", json.dumps(result))

    def test_partial_and_trend(self):
        self.week()
        w = agent.summary(self.data, now=NOW)
        self.assertTrue(w["partial_today_excluded"])
        for key, avg in (("steps", 3500), ("active_kcal", 35), ("exercise_min", 3.5)):
            self.assertEqual(w["metrics"][key]["avg"], avg)
            self.assertEqual(w["metrics"][key]["count"], 6)
        self.assertIsNone(w["trend"])
        for i in range(7, 14):
            self.write(i, sleep_min=400)
        self.assertEqual(agent.summary(self.data, now=NOW)["trend"]["sleep_min"],
                         dict(previous_avg=400, previous_count=7, delta=23))
        later = agent.summary(self.data, now=NOW + timedelta(days=1))
        self.assertFalse(later["partial_today_excluded"])
        self.assertEqual(later["metrics"]["steps"]["min"], 0)

    def test_tomorrow_does_not_shift_summary(self):
        self.week()
        self.write(-1, steps=99999, active_kcal=9999, exercise_min=999, sleep_min=999)
        with patch.object(agent, "_now", return_value=NOW):
            default = agent.summary(self.data)
        for result in (default, agent.summary(self.data, now=ISO)):
            self.assertEqual(result["end_date"], NOW.date().isoformat())
            self.assertTrue(result["partial_today_excluded"])
            self.assertEqual(result["metrics"]["sleep_min"]["latest"], 420)
            for key, avg in (("steps", 3500), ("active_kcal", 35), ("exercise_min", 3.5)):
                self.assertEqual(result["metrics"][key]["count"], 6)
                self.assertEqual(result["metrics"][key]["avg"], avg)

    def test_future_sent_at(self):
        epoch = NOW.timestamp()
        self.write(_sent_at=epoch + 600)
        self.assertEqual(agent.validate_data(self.data, NOW)["issues"], [])
        self.assertEqual(agent.sync_status(self.data, NOW)["latest_sent_at"], epoch + 600)
        self.write(_sent_at=epoch + 601)
        status = agent.sync_status(self.data, NOW)
        self.assertTrue(status["sync_gap_alert"])
        self.assertIsNone(status["latest_sent_at"])
        self.assertIsNone(status["hours_since_last_sync"])
        self.write(1, _sent_at=epoch - 3600)
        status = agent.sync_status(self.data, NOW)
        self.assertEqual(status["latest_sent_at"], epoch - 3600)
        self.assertEqual(status["hours_since_last_sync"], 1)
        issues = agent.validate_data(self.data, NOW)["issues"]
        self.assertEqual([(i["code"], i["severity"]) for i in issues], [("future_sent_at", "error")])

    def test_gap_boundary(self):
        for seconds, alert in [(0, False), (1, True)]:
            self.write(_sent_at=NOW.timestamp() - 36*3600 - seconds)
            s = agent.sync_status(self.data, NOW)
            self.assertEqual(s["hours_since_last_sync"], 36)
            self.assertEqual(s["sync_gap_alert"], alert)
            self.assertEqual(agent.validate_data(self.data, NOW)["warning_count"], int(alert))
            self.assertFalse(agent.checkin_context(self.data, now=NOW, gap_hours=37)["data_gaps"]["sync_gap_alert"])

    def test_missing(self):
        self.write(2, water_ml=0, workouts=[{**WORKOUT, "minutes": 20}])
        self.write(0, awake_count=0)
        w = agent.summary(self.data, 3, NOW)
        self.assertEqual(w["missing_dates"], ["2026-12-27"])
        self.assertEqual(w["days_with_data"], 2)
        self.assertEqual(w["metrics"]["water_ml"]["latest"], 0)
        self.assertEqual(w["metrics"]["sleep_min"], dict(count=0, avg=None, latest=None, min=None, max=None))
        self.assertIsNone(w["workouts"]["total_km"])
        self.assertEqual(agent.sync_status(self.data, NOW)["streak_days"], 1)

    def test_timezones_and_backfill(self):
        self.write(0, generated_at="2026-12-28T00:00:00+08:00", _sent_at=NOW.timestamp()-3600,
                   sleep_start="2026-12-27T23:50:00+08:00", sleep_end="2026-12-28T07:00:00Z")
        self.write(1, generated_at="2026-12-27T11:20:00-05:00", _sent_at=NOW.timestamp()-60,
                   sleep_start="2026-12-27T00:10:00-05:00", sleep_end="2026-12-27T08:00:00-05:00")
        self.write(2, generated_at="2026-12-27T16:15:00Z")
        s = agent.sync_status(self.data, ISO)
        self.assertEqual(s["latest_date"], "2026-12-28")
        self.assertEqual(s["latest_generated_at"], "2026-12-27T11:20:00-05:00")
        self.assertEqual(s["hours_since_last_sync"], 0.02)
        w = agent.summary(self.data, 3, ISO)
        self.assertEqual(w["metrics"]["sleep_start"]["avg"], "00:00")
        self.assertEqual(w["metrics"]["sleep_end"]["avg"], "07:30")

    def test_bad_files(self):
        self.write().write_text("{")
        self.write(1).write_text("[]")
        self.write(2, date="2026-12-28")
        self.write(3, steps=True, sleep_min="22", meals={}, moods=False, workouts=[{**WORKOUT, "km": True}],
                   generated_at="invalid", _sent_at=True)
        self.write(-2)
        (self.data / "other.json").write_text("{}")
        d = agent.validate_data(self.data, NOW)
        self.assertFalse(d["ok"])
        self.assertEqual((d["checked_files"], d["valid_files"]), (6, 0))
        self.assertEqual({i["code"] for i in d["issues"]},
                         {"malformed_json", "non_object", "date_mismatch", "invalid_number", "invalid_list",
                          "invalid_generated_at", "invalid_sent_at", "future_date", "invalid_filename", "sync_gap"})
        self.assertEqual(agent.summary(self.data, now=NOW)["metrics"]["steps"]["count"], 0)
        self.assertEqual(agent.checkin_context(self.data, now=NOW)["data_gaps"]["malformed_file_count"], 4)
        for command, flags, code in [("data-doctor", [], 0), ("validate", ["--strict"], 1)]:
            out = self.cli("mac/healthbridge.py", command, "--data-dir", self.data, "--now", ISO, *flags, code=code)
            self.assertEqual(json.loads(out), d)

    def test_missing_timestamps(self):
        self.write().write_text('{"date":"2026-12-28"}')
        d = agent.validate_data(self.data, NOW)
        self.assertEqual(d["warning_count"], 3)
        self.assertTrue(d["sync_status"]["sync_gap_alert"])
        self.assertIsNone(d["sync_status"]["hours_since_last_sync"])

    def test_empty(self):
        for path in (self.data, self.home / "absent"):
            s = agent.sync_status(path, NOW)
            self.assertEqual((s["ok"], s["status"], s["file_count"], s["sync_gap_alert"]), (False, "empty", 0, True))
            self.assertEqual(agent.summary(path, now=NOW)["days_missing"], 7)
            self.assertIsNone(agent.checkin_context(path, now=NOW)["latest_day"])
            self.assertEqual(agent.validate_data(path, NOW)["checked_files"], 0)

    def test_default_summary_ends_on_latest_date(self):
        path = self.write(5, **{key: 1 for key in agent.NUMERIC})
        with patch.object(agent, "_now", return_value=NOW):
            w = agent.summary(self.data)
            c = agent.checkin_context(self.data)
        self.assertEqual(w["end_date"], path.stem)
        self.assertEqual(c["window_summary"]["end_date"], NOW.date().isoformat())
        self.assertFalse(w["partial_today_excluded"])
        for key in agent.NUMERIC:
            self.assertEqual(w["metrics"][key]["count"], 1)

    def test_invalid_numbers_and_dates(self):
        self.write(moods=[{**MOOD, "valence": False}], workouts=[{**WORKOUT, "minutes": "20"}], steps=123)
        self.write(1, steps=float("nan"))
        (self.data / "2026-02-30.json").write_text("{}")
        d = agent.validate_data(self.data, NOW)
        self.assertCountEqual([i["code"] for i in d["issues"]],
                              ["invalid_number", "invalid_number", "malformed_json", "invalid_filename"])
        c = agent.checkin_context(self.data, now=NOW)
        self.assertEqual(c["latest_day"]["steps"], 123)
        self.assertIsNone(c["window_summary"]["workouts"]["total_minutes"])

    def test_nested_entries(self):
        self.write(workouts=[WORKOUT], moods=[MOOD], meals=[LOG], checkins=[LOG], notes=[LOG])
        self.assertEqual(agent.validate_data(self.data, NOW)["issues"], [])
        for key, valid in (("workouts", WORKOUT), ("moods", MOOD), ("meals", LOG),
                           ("checkins", LOG), ("notes", LOG)):
            invalid = [None] + [{k: v for k, v in valid.items() if k != field} for field in valid]
            if key == "workouts":
                invalid.extend({**valid, field: value} for field, value in (
                    ("type", True), ("type", 37.0), ("start", "bad"), ("end", ""),
                    ("minutes", True), ("minutes", -1), ("km", False), ("active_kcal", "40"),
                    ("hr_avg", None), ("hr_max", True)))
            else:
                field = "kind" if key == "moods" else "label"
                invalid.extend([{**valid, "time": ""}, {**valid, "time": "bad"}, {**valid, field: 1}])
                if key == "moods":
                    invalid.append({**valid, "valence": True})
            for entry in invalid:
                with self.subTest(key=key, entry=entry):
                    self.write(**{key: [valid, entry]})
                    report = agent.validate_data(self.data, NOW)
                    self.assertEqual(report["error_count"], 1)
                    self.assertIn(f"{key}[1]", report["issues"][0]["message"])
                    self.assertNotIn("private", json.dumps(report))

    def test_strict_rejects_nested_overflow(self):
        path = self.write(workouts=[{**WORKOUT, "minutes": "overflow", "km": "overflow"}],
                          moods=[{**MOOD, "valence": "overflow"}])
        path.write_text(path.read_text().replace('"overflow"', '1e400'))
        out = self.cli("mac/healthbridge.py", "data-doctor", "--strict", "--now", ISO,
                       "--data-dir", self.data, code=1)
        self.assertEqual([i["code"] for i in json.loads(out)["issues"]], ["invalid_number"] * 3)

    def test_strict_allows_stale_warning(self):
        self.write(3)
        out = self.cli("mac/agent_layer.py", "data-doctor", "--strict", "--now", ISO, "--data-dir", self.data)
        d = json.loads(out)
        self.assertEqual((d["warning_count"], d["error_count"]), (1, 0))
        self.assertTrue(d["sync_status"]["sync_gap_alert"])

    def test_paths(self):
        self.assertEqual(agent.resolve_data_dir(), self.home / "HealthBridge" / "data")
        (self.home / "config.json").write_text('{"data_dir":"~/data","secret_file":"unused"}')
        self.assertEqual(agent.resolve_data_dir(), self.data)
        os.environ["HEALTHBRIDGE_DATA_DIR"] = str(self.home)
        self.assertEqual(agent.resolve_data_dir(), self.home)
        self.assertEqual(agent.resolve_data_dir(self.data), self.data)

    def test_cli(self):
        self.week()
        for name, fn in [("sync-status", agent.sync_status), ("summary", agent.summary),
                         ("checkin-context", agent.checkin_context), ("data-doctor", agent.validate_data)]:
            out = self.cli("mac/healthbridge.py", name, "--data-dir", self.data, "--now", ISO)
            self.assertEqual(json.loads(out), fn(self.data, now=NOW))
        for script in ("agent_layer.py", "healthbridge.py"):
            out = self.cli(script, "summary", "--days", "30", "--now", ISO, "--data-dir", self.data, cwd=ROOT/"mac")
            self.assertEqual(json.loads(out)["days_missing"], 23)

    def test_mcp_malformed_requests(self):
        def ping(raw_id):
            return '{"jsonrpc":"2.0","method":"ping","id":' + raw_id + '}'

        lines = [ping(value) for value in ("true", "false", "[]", "{}", "1e400",
                                           "NaN", "Infinity", "-Infinity")]
        lines.extend(["{", json.dumps(dict(jsonrpc="2.0", id=1, method="tools/call",
                                           params={"name": "unknown"}))])
        lines.extend(ping(value) for value in ("null", "1.5", '"alive"'))
        out = self.cli("mac/healthbridge.py", "mcp", "--data-dir", self.data, stdin="\n".join(lines))
        replies = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([r["id"] for r in replies], [None] * 9 + [1, None, 1.5, "alive"])
        self.assertEqual([r["error"]["code"] for r in replies[:10]], [-32600] * 5 + [-32700] * 4 + [-32602])
        self.assertEqual([r["result"] for r in replies[10:]], [{}, {}, {}])

    def test_mcp_recovers_from_tool_and_serialization_errors(self):
        stdin = "".join(json.dumps(dict(jsonrpc="2.0", method="ping", id=i)) + "\n" for i in range(3))
        with patch.object(sys, "stdin", io.StringIO(stdin)), patch.object(sys, "stdout", io.StringIO()) as out:
            with patch.object(agent, "_rpc", side_effect=[RuntimeError(), float("nan"), {}]):
                self.assertEqual(agent.mcp(self.data), 0)
        first, second, last = map(json.loads, out.getvalue().splitlines())
        self.assertEqual([first["id"], second["id"]], [0, 1])
        self.assertEqual(first["error"]["code"], -32603)
        self.assertEqual(second["error"]["code"], -32603)
        self.assertEqual(last, {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_mcp(self):
        self.week()
        names = ["healthbridge_" + k for k in ("sync_status", "summary", "checkin_context", "validate_data")]
        requests = [dict(id=0, method="initialize", params={"protocolVersion": "2025-06-18"}),
                    dict(method="notifications/initialized"), dict(id=1, method="ping"),
                    dict(id=2, method="tools/list")]
        for i, name in enumerate(names, 3):
            requests.append(dict(id=i, method="tools/call", params=dict(name=name, arguments={"now": ISO})))
        requests.append(dict(id=7, method="tools/call", params=dict(name=names[0], arguments={"data_dir": str(self.home)})))
        stdin = "".join(json.dumps({"jsonrpc": "2.0", **req}) + "\n" for req in requests)
        out = self.cli("mac/healthbridge.py", "mcp", "--data-dir", self.data, stdin=stdin)
        replies = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([r["id"] for r in replies], list(range(8)))
        self.assertIn("tools", replies[0]["result"]["capabilities"])
        self.assertEqual(replies[1]["result"], {})
        self.assertEqual([t["name"] for t in replies[2]["result"]["tools"]], names)
        for reply, fn in zip(replies[3:7], (agent.sync_status, agent.summary, agent.checkin_context, agent.validate_data)):
            result = reply["result"]
            self.assertFalse(result["isError"])
            self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
            self.assertEqual(result["structuredContent"], fn(self.data, now=NOW))
        self.assertEqual(replies[7]["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main()
