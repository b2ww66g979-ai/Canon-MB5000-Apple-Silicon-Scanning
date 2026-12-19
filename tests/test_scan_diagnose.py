import io
import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

module = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools" / "scan-diagnose.py"))
latest = module["latest_event"]


def event(code, second):
    return json.dumps({"eventMessage": code, "timestamp": f"2026-12-19 19:42:{second:02d}.000000+1300"})


class DiagnosticTest(unittest.TestCase):
    def test_prefers_recent_specific_cause(self):
        d = latest("\n".join([event("MB5000_SCAN_UNAVAILABLE", 11), event("MB5000_NO_SESSION", 10)]))
        self.assertEqual(d["code"], "MB5000_NO_SESSION")
        self.assertIn("refused", d["explanation"])

    def test_stale_specific_not_reused(self):
        d = latest("\n".join([event("MB5000_TCP_TIMEOUT", 3), event("MB5000_SCAN_UNAVAILABLE", 11)]))
        self.assertEqual(d["code"], "MB5000_SCAN_UNAVAILABLE")

    def test_cancelled_job_preferred_to_older_failure(self):
        d = latest("\n".join([event("MB5000_TCP_CONNECT", 10), event("MB5000_SCAN_CANCELED", 11)]))
        self.assertEqual(d["code"], "MB5000_SCAN_CANCELED")

    def test_never_returns_arbitrary_log_messages(self):
        self.assertIsNone(latest("\n".join(["not JSON", "null", event("unrecognised payload", 11)])))


    def test_read_only_status_sanitised(self):
        status = module["scan_status"]
        with patch.object(status.__globals__["HTTP"], "open",
                          return_value=io.BytesIO(b"<ScannerStatus><State>Idle</State></ScannerStatus>")) as req:
            self.assertEqual(status(18612), "Idle")
        req.assert_called_once_with("http://127.0.0.1:18612/eSCL/ScannerStatus", timeout=3)

    def test_unavailable_bridge_is_not_a_refused_session(self):
        status = module["scan_status"]
        with patch.object(status.__globals__["HTTP"], "open", side_effect=OSError):
            self.assertEqual(status(18612), "Unavailable")

    def test_queries_only_running_bridge_pid(self):
        f = module["read_diagnostic"]
        fake = type("Output", (), {"stdout": event("MB5000_NO_SESSION", 12)})()
        with patch.object(f.__globals__["subprocess"], "run", return_value=fake) as cmd:
            self.assertEqual(f(3, 1234)["code"], "MB5000_NO_SESSION")
        self.assertIn('processIdentifier == 1234', " ".join(str(x) for x in cmd.call_args.args[0]))
