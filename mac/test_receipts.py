"""Offline synthetic receipts: python3 mac/test_receipts.py"""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if __package__:
    from . import healthbridge as hb
else:
    import healthbridge as hb


class Receipts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        self.cfg = self.root / "config.json"
        self.env = dict(os.environ, HEALTHBRIDGE_CONFIG=str(self.cfg))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        secret = "receipt-fixture"
        self.cipher = AESGCM(hashlib.sha256(secret.encode()).digest())
        self.now = int(time.time())
        hb.write_private(self.cfg, json.dumps(dict(secret=secret, port=self.port, bind="127.0.0.1",
                                                  data_dir=str(self.data), archive_path=str(self.root / "archive.md"))))

    def start(self):
        proc = subprocess.Popen([sys.executable, __file__, "--receiver"], env=self.env, stderr=subprocess.PIPE)
        self.addCleanup(proc.stderr.close)
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.terminate)
        for _ in range(150):
            try:
                socket.create_connection(("127.0.0.1", self.port), .2).close()
                return proc
            except OSError:
                if proc.poll() is not None:
                    self.fail(proc.stderr.read().decode())
                time.sleep(.02)
        self.fail("receiver did not start")

    def post(self, day, days, *, reason="reconnect", cut=False, stale=False, code=200):
        (self.root / "today").write_text(day.isoformat())
        self.now += 1
        meta = dict(sent_at=self.now - (3600 if stale else 0), reason=reason)

        def seal(obj, aad=None):
            nonce = os.urandom(12)
            return nonce + self.cipher.encrypt(nonce, json.dumps(obj).encode(), aad)

        body = seal(dict(meta, days=days))
        headers = {"Content-Length": str(len(body))}
        if cut and reason:
            marker = seal(meta, f"HealthBridge:start:{len(body)}".encode())
            headers["X-HealthBridge-Start"] = base64.b64encode(marker).decode()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/health", body[:12] if cut else body, headers)
            if cut:
                conn.sock.shutdown(socket.SHUT_WR)
            reply = conn.getresponse()
            raw = reply.read()
            self.assertEqual(reply.status, code)
            if code == 200:
                ack = json.loads(self.cipher.decrypt(raw[:12], raw[12:], None))
                self.assertEqual(ack["ack"], self.now)
                return ack["empty"]
        finally:
            conn.close()

    def test_full_week(self):
        proc = self.start()
        today = date(2024, 3, 4)
        days = [today - timedelta(days=i) for i in range(8, -1, -1)]
        old = [{"date": "2019-09-10", "steps": 0}, {"date": "2019-09-11", "water_ml": 10}]
        self.post(days[0], old)  # too old
        self.post(days[1], old, cut=True, code=400)
        self.assertTrue(self.post(days[2], []))
        self.post(days[3], old, cut=True, reason="", code=401)
        self.post(days[3], old, cut=True, stale=True, code=401)
        self.post(days[3], [{"date": "2024-02-30", "steps": 2}], code=400)
        self.assertFalse(self.post(days[4], old, reason="manual"))
        self.post(days[4], old)
        self.post(days[4], [])
        self.post(days[4], old, cut=True, code=400)
        proc.terminate()
        proc.wait(5)
        self.start()  # original pairing, same receipt day
        self.post(days[4], old)
        self.assertTrue(self.post(days[5], [{"date": "2019-09-10", "workouts": [], "notes": []}]))
        self.assertFalse(self.post(days[6], old[:1]))
        self.now -= 1  # replay the same sent_at across midnight
        self.post(days[7], old[:1])
        self.post(days[8], old)
        report = hb.receipt_report(self.data, today)
        week = report["full_days"]
        self.assertEqual([d["date"] for d in week], [d.isoformat() for d in days[1:8]])
        self.assertEqual([d["status"] for d in week],
                         ["interrupted", "empty", "no_record", "success", "empty", "success", "no_record"])
        self.assertEqual(week[3]["reconnect"], ["success", "empty", "interrupted"])
        self.assertEqual(report["today"]["date"], today.isoformat())
        self.assertNotIn(days[0].isoformat(), hb.read_receipts(self.data))
        history = self.data / hb.RECEIPTS
        self.assertEqual(history.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("2019", history.read_text())
        self.assertEqual(len(list(self.data.glob("*.json"))), 2)

    def test_write_interruption_and_doctor(self):
        self.start()
        today = date.today()
        batch = [{"date": "2018-02-01", "steps": 1}]
        blocked = self.data / "2018-02-01.json"
        blocked.mkdir()
        self.post(today, batch, code=500)
        blocked.rmdir()
        self.assertEqual(hb.receipt_report(self.data, today)["today"]["status"], "interrupted")
        self.post(today, batch)
        cmd = [sys.executable, hb.__file__, "doctor", "--json"]
        info = json.loads(subprocess.run(cmd, env=self.env, capture_output=True, timeout=10).stdout)
        self.assertEqual(info["days_received"], 1)
        self.assertEqual(info["receipts"]["today"]["outcomes"], ["success", "interrupted"])
        self.assertEqual(len(info["receipts"]["full_days"]), 7)


if __name__ == "__main__":
    if sys.argv[1:] == ["--receiver"]:
        # Synthetic Mac calendar, real network freshness check.
        dates = hb.receipt_dates
        clock = Path(os.environ["HEALTHBRIDGE_CONFIG"]).with_name("today")
        hb.receipt_dates = lambda: dates(date.fromisoformat(clock.read_text()))
        hb.serve()
    else:
        unittest.main()
