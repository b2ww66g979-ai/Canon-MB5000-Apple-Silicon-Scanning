"""Exercise the CLI against a disposable loopback eSCL endpoint only."""
import contextlib
import http.server
import importlib.util
import io
import json
from pathlib import Path
import struct
import sys
import threading
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zlib

SPEC = importlib.util.spec_from_file_location(
    "scan_check", Path(__file__).resolve().parents[1] / "tools" / "scan-check.py"
)
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)
JOB = "/eSCL/ScanJobs/12345678-1234-1234-1234-123456789abc"


def rgb_png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(
            ">I", zlib.crc32(kind + data)
        )
    return (CHECK.PNG_SIGNATURE
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 60, 60, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0" * (181 * 60)))
            + chunk(b"IEND", b""))


class ScanCheckTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.ticket = b""
        self.state = "Idle"
        self.data = rgb_png()
        self.document_status = 200
        self.server_timings = ""
        self.location = JOB
        case = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body=b"", headers=None):
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                case.requests.append(("GET", self.path))
                if self.path == "/eSCL/ScannerStatus":
                    self.answer(200, f"<ScannerStatus><State>{case.state}</State></ScannerStatus>".encode())
                elif self.path == JOB + "/NextDocument":
                    self.answer(case.document_status, case.data if case.document_status == 200 else b"",
                                {"Server-Timing": case.server_timings})
                else:
                    self.answer(404)

            def do_POST(self):
                case.requests.append(("POST", self.path))
                case.ticket = self.rfile.read(int(self.headers["Content-Length"]))
                self.answer(201, headers={"Location": case.location})

            def do_DELETE(self):
                case.requests.append(("DELETE", self.path))
                self.answer(204)

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()

        def cleanup():
            server.shutdown()
            thread.join()
            server.server_close()

        self.addCleanup(cleanup)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(CHECK, "BASE", self.url), patch.object(sys, "argv", ["scan-check.py", *args]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = CHECK.main()
        return code, out.getvalue(), err.getvalue()

    def test_valid_rgb_crop_and_cleanup(self):
        code, out, err = self.cli()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("60 × 60 RGB PNG", out)
        root = ET.fromstring(self.ticket)
        for name, value in {"Width": "60", "Height": "60", "XResolution": "300", "YResolution": "300", "ColorMode": "RGB24", "InputSource": "Platen"}.items():
            self.assertEqual(root.findtext(".//{*}" + name), value)
        self.assertEqual(self.requests, [
            ("GET", "/eSCL/ScannerStatus"), ("POST", "/eSCL/ScanJobs"),
            ("GET", JOB + "/NextDocument"), ("DELETE", JOB)
        ])

    def test_timing_json_reports_distinct_nonnegative_client_phases(self):
        code, out, err = self.cli("--timing-json")
        self.assertEqual((0, ""), (code, err))
        report = json.loads(out)
        self.assertEqual((60, 60, 300), (report["width"], report["height"], report["dpi_requested"]))
        self.assertEqual(len(self.data), report["bytes"])
        self.assertEqual([0.2, 0.2], report["region_inches"])
        phases = report["seconds"]
        self.assertEqual(
            {"status_check", "create_job", "wait_for_headers", "headers_to_first_body_byte",
             "transfer_after_first_body_byte", "verification", "cleanup", "total"}, set(phases)
        )
        self.assertTrue(all(v >= 0 for v in phases.values()))
        self.assertGreaterEqual(phases["total"] + 0.00001, sum(v for k, v in phases.items() if k != "total"))
        self.assertIn("can overlap", report["note"])
        self.assertEqual(("DELETE", JOB), self.requests[-1])

    def test_preserves_exact_backend_intervals(self):
        self.server_timings = "sane-open;dur=3, sane-start;dur=95, sane-first-row;dur=329, unknown;dur=8"
        code, out, err = self.cli("--timing-json")
        self.assertEqual((0, ""), (code, err))
        self.assertEqual({"sane-open": 3, "sane-start": 95, "sane-first-row": 329},
                         json.loads(out)["backend_milliseconds"])

    def test_opt_in_temp_write_phase(self):
        code, out, err = self.cli("--timing-json", "--benchmark-write")
        self.assertEqual((0, ""), (code, err))
        self.assertGreaterEqual(json.loads(out)["seconds"]["temporary_write_and_fsync"], 0)

    def test_4x6_requests_the_right_geometry_at_1200(self):
        self.document_status = 503
        code, out, err = self.cli("--dpi", "1200", "--photo-4x6", "--timing-json")
        self.assertEqual((1, ""), (code, out))
        root = ET.fromstring(self.ticket)
        for name, value in {"Width": "1200", "Height": "1800", "XResolution": "1200", "YResolution": "1200"}.items():
            self.assertEqual(root.findtext(".//{*}" + name), value)
        self.assertEqual(("DELETE", JOB), self.requests[-1])

    def test_unavailable_has_message_and_cancels(self):
        self.document_status = 503
        code, out, err = self.cli()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("unavailable before sending image data", err)
        self.assertEqual(self.requests[-2:], [("GET", JOB + "/NextDocument"), ("DELETE", JOB)])

    def test_bad_png_is_not_a_pass_and_cancels(self):
        self.data = self.data[:-6]
        code, out, err = self.cli()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("complete image", err)
        self.assertEqual(self.requests[-1], ("DELETE", JOB))

    def test_status_only_does_not_scan(self):
        self.state = "Processing"
        self.assertEqual(self.cli("--status"), (0, "Processing\n", ""))
        self.assertEqual(self.requests, [("GET", "/eSCL/ScannerStatus")])

    def test_busy_prevents_new_scan(self):
        self.state = "Processing"
        code, _, err = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("no new test job", err)
        self.assertEqual(self.requests, [("GET", "/eSCL/ScannerStatus")])

    def test_unexpected_job_location_never_followed(self):
        self.location = "/unexpected"
        code, _, err = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("unexpected scan job location", err)
        self.assertEqual(self.requests, [("GET", "/eSCL/ScannerStatus"), ("POST", "/eSCL/ScanJobs")])


if __name__ == "__main__":
    unittest.main()
