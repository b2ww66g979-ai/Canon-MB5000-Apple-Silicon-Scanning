import runpy
import struct
import unittest
import zlib
from pathlib import Path

verify_png = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools" / "scan-check.py"))["verify_png"]
SIGNATURE = b"\x89PNG\r\n\x1a\n"


def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


def image(rows, dpi=None):
    ihdr = struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0)
    density = b"" if dpi is None else chunk(b"pHYs", struct.pack(">IIB",
        round(dpi[0] / 0.0254), round(dpi[1] / 0.0254), 1))
    return SIGNATURE + chunk(b"IHDR", ihdr) + density + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


class ScanCheckTest(unittest.TestCase):
    def test_accepts_complete_image(self):
        self.assertEqual(verify_png(image(b"\0abcdef")), (2, 1))

    def test_requires_matching_density_on_both_axes(self):
        self.assertEqual(verify_png(image(b"\0abcdef", (1200, 1200)), expected_dpi=1200), (2, 1))
        for density in (None, (1200, 600), (600, 1200)):
            with self.subTest(density=density), self.assertRaisesRegex(ValueError, "1200 dpi"):
                verify_png(image(b"\0abcdef", density), expected_dpi=1200)

    def test_rejects_empty_body(self):
        with self.assertRaisesRegex(ValueError, "No PNG"):
            verify_png(b"")

    def test_rejects_truncated_image(self):
        with self.assertRaisesRegex(ValueError, "complete image"):
            verify_png(image(b"\0abcdef")[:-1])

    def test_rejects_bad_checksum(self):
        data = bytearray(image(b"\0abcdef"))
        data[29] ^= 1
        with self.assertRaisesRegex(ValueError, "checksum"):
            verify_png(data)

    def test_rejects_bad_rows_even_with_valid_checksum(self):
        with self.assertRaisesRegex(ValueError, "truncated or malformed"):
            verify_png(image(b"\0abcd"))


if __name__ == "__main__":
    unittest.main()
