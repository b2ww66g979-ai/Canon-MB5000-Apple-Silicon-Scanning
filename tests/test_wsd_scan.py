import contextlib
import io
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import runpy
from types import SimpleNamespace as Module

scope = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools" / "wsd_scan.py"))
w = Module(**{k: v for k, v in scope.items() if not k.startswith("__")})


class Scan(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(mm=15, dpi=150, format="exif", timeout=3)
        self.calls = []

    def post(self, ep, action, populate, timeout):
        req = ET.Element(action)
        populate(req)
        self.calls.append((action, req, timeout))
        response = ET.Element(action)
        if action == "CreateScanJob":
            w.sc(response, "JobId", "17")
            w.sc(response, "JobToken", "test-token")
        elif action == "RetrieveImage":
            return response, self.parts
        return response, []

    def test_bad_attachment_cancels_only_known_job(self):
        self.parts = [b"not a JPEG"]
        with patch.dict(w.scan.__globals__, {"post": self.post}), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "missing complete JPEG"):
                w.scan(self.args, None)
        self.assertEqual([c[0] for c in self.calls], ["CreateScanJob", "RetrieveImage", "CancelJob"])
        self.assertEqual(self.calls[-1][1].findtext("{*}JobId"), "17")

    @unittest.skipUnless(Path("/usr/bin/sips").exists(), "real Apple ImageIO check requires macOS")
    def test_small_decodable_attachment_completes(self):
        # Generate a non-camera fixture and force the same real system decode.
        with TemporaryDirectory() as path:
            root = Path(path)
            (root / "test.ppm").write_bytes(b"P6\n1 1\n255\n\xff\x00\x00")
            subprocess.run(["sips", "-s", "format", "jpeg", str(root / "test.ppm"),
                            "--out", str(root / "test.jpg")], check=True, capture_output=True)
            self.parts = [(root / "test.jpg").read_bytes()]
        stream = io.StringIO()
        with patch.dict(w.scan.__globals__, {"post": self.post}), contextlib.redirect_stdout(stream):
            w.scan(self.args, None)
        self.assertEqual([c[0] for c in self.calls], ["CreateScanJob", "RetrieveImage"])
        self.assertEqual(self.calls[0][1].findtext(".//{*}ScanRegionWidth"), "591")
        self.assertEqual(self.calls[1][1].findtext("{*}JobToken"), "test-token")
        self.assertIn("decoded JPEG 1×1", stream.getvalue())


if __name__ == "__main__":
    unittest.main()
