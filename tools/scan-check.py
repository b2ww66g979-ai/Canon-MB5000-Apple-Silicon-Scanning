#!/usr/bin/env python3
"""Check the locally installed MB5000 bridge without saving scanned images."""
import argparse
import json
import os
import tempfile
from time import monotonic
import re
import struct
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib

BASE = "http://127.0.0.1:18612"
# Do not send a local scanner request through a user's configured web proxy.
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_CROP_BYTES = 2 * 1024 * 1024
JOB_PATH = re.compile(r"/eSCL/ScanJobs/[0-9a-fA-F-]{36}")


def call(path, method="GET", data=None, timeout=40):
    request = urllib.request.Request(BASE + path, data, method=method)
    if data is not None:
        request.add_header("Content-Type", "text/xml")
    return HTTP.open(request, timeout=timeout)


def status():
    with call("/eSCL/ScannerStatus", timeout=4) as response:
        return ET.fromstring(response.read(512 * 1024))


def idle():
    if status().findtext(".//{*}State") != "Idle":
        raise ValueError("Scanner is busy; no new test job was started")


def start(size, dpi, *, width=None, timings=None):
    width = size if width is None else width
    ticket = f"""<scan:ScanSettings xmlns:pwg="http://www.pwg.org/schemas/2010/12/sm"
xmlns:scan="http://schemas.hp.com/imaging/escl/2011/05/03">
<pwg:Version>2.0</pwg:Version><scan:Intent>Photo</scan:Intent>
<pwg:ScanRegions><pwg:ScanRegion>
<pwg:ContentRegionUnits>escl:ThreeHundredthsOfInches</pwg:ContentRegionUnits>
<pwg:Height>{size}</pwg:Height><pwg:Width>{width}</pwg:Width>
<pwg:XOffset>0</pwg:XOffset><pwg:YOffset>0</pwg:YOffset>
</pwg:ScanRegion></pwg:ScanRegions>
<pwg:InputSource>Platen</pwg:InputSource><scan:ColorMode>RGB24</scan:ColorMode>
<scan:XResolution>{dpi}</scan:XResolution><scan:YResolution>{dpi}</scan:YResolution>
<pwg:DocumentFormat>image/png</pwg:DocumentFormat>
</scan:ScanSettings>"""
    before = monotonic()
    idle()
    checked = monotonic()
    with call("/eSCL/ScanJobs", "POST", ticket.encode(), 8) as response:
        path = response.headers.get("Location", "")
        if response.status != 201 or not JOB_PATH.fullmatch(path):
            raise ValueError("Missing or unexpected scan job location")
        if timings is not None:
            timings.update(status_check=checked - before, create_job=monotonic() - checked)
        return path


def cancel(path):
    with call(path, "DELETE", timeout=15):
        pass



def verify_png(data, max_edge=128, expected_dpi=None):
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("No PNG image returned")
    at, info, compressed = 8, None, bytearray()
    pixels_per_meter = None
    while at + 12 <= len(data):
        length, = struct.unpack_from(">I", data, at)
        end = at + 12 + length
        if end > len(data):
            break
        tag = data[at + 4:at + 8]
        payload = data[at + 8:end - 4]
        crc, = struct.unpack_from(">I", data, end - 4)
        if zlib.crc32(payload, zlib.crc32(tag)) != crc:
            raise ValueError("PNG has a bad chunk checksum")
        if tag == b"IHDR" and at == 8 and length == 13:
            info = struct.unpack(">IIBBBBB", payload)
        elif tag == b"pHYs" and length == 9:
            x, y, unit = struct.unpack(">IIB", payload)
            if unit == 1:
                pixels_per_meter = (x, y)
        elif tag == b"IDAT":
            compressed.extend(payload)
        elif tag == b"IEND" and length == 0 and end == len(data) and info and compressed:
            w, h, depth, colour, comp, filt, interlace = info
            if not (0 < w <= max_edge and 0 < h <= max_edge and
                    (depth, colour, comp, filt, interlace) == (8, 2, 0, 0, 0)):
                raise ValueError("Unexpected dimensions or format for the small RGB crop")
            rows = zlib.decompressobj()
            stride = 3 * w + 1
            decoded = rows.decompress(compressed, stride * h + 1)
            if (not rows.eof or rows.unused_data or len(decoded) != stride * h
                    or any(x > 4 for x in decoded[::stride])):
                raise ValueError("PNG pixels are truncated or malformed")
            if expected_dpi is not None and (pixels_per_meter is None or any(
                    abs(value * 0.0254 - expected_dpi) > 1 for value in pixels_per_meter)):
                raise ValueError(f"PNG does not report {expected_dpi} dpi on both axes")
            return w, h
        at = end
    raise ValueError("PNG did not contain a complete image")


def crop(dpi=300, *, timing_json=False, photo=False, benchmark_write=False):
    timings = {}
    began = monotonic()
    # 4x6-inch scan is explicitly opt-in; default remains the tiny crop.
    path = start(1800 if photo else 60, dpi, width=1200 if photo else 60, timings=timings)
    cap = (110 * 1024 * 1024) if photo else MAX_CROP_BYTES
    try:
        requested = monotonic()
        with call(path + "/NextDocument", timeout=120 if photo else 40) as response:
            headers = monotonic()
            server_timing = response.headers.get("Server-Timing", "")
            backend = {name: int(duration) for name, duration in re.findall(
                r"(sane-open|sane-start|sane-first-row);dur=([0-9]{1,9})", server_timing)}
            first = response.read(1)
            first_body = monotonic()
            data = first + response.read(cap)
            read_done = monotonic()
        timings.update(wait_for_headers=headers - requested,
                       headers_to_first_body_byte=first_body - headers,
                       transfer_after_first_body_byte=read_done - first_body)
        if len(data) > cap:
            raise ValueError("The scan exceeded the expected size")
        verify_started = monotonic()
        if photo:
            width, height = verify_png(data, max_edge=7220, expected_dpi=dpi)
            if not (4780 <= width <= 4820 and 7180 <= height <= 7220):
                raise ValueError(f"Expected a ~4800 × 7200 crop; got {width} × {height}")
        elif dpi == 1200:
            width, height = verify_png(data, max_edge=256, expected_dpi=dpi)
            if not all(232 <= edge <= 244 for edge in (width, height)):
                raise ValueError(f"Expected a ~240 × 240 crop; got {width} × {height}")
        else:
            width, height = verify_png(data)
            if not all(58 <= edge <= 61 for edge in (width, height)):
                raise ValueError(f"Expected a ~60 × 60 crop; got {width} × {height}")
        timings["verification"] = monotonic() - verify_started
        if benchmark_write:
            with tempfile.TemporaryFile() as scratch:
                write_started = monotonic()
                scratch.write(data)
                scratch.flush()
                os.fsync(scratch.fileno())
                timings["temporary_write_and_fsync"] = monotonic() - write_started
    finally:
        cleanup_started = monotonic()
        cancel(path)
        timings["cleanup"] = monotonic() - cleanup_started
    timings["total"] = monotonic() - began
    if timing_json:
        print(json.dumps({
            "width": width, "height": height, "dpi_requested": dpi, "bytes": len(data),
            "region_inches": [4, 6] if photo else [0.2, 0.2],
            "seconds": {key: round(value, 6) for key, value in timings.items()},
            "backend_milliseconds": backend,
            "note": ("End-to-end client timings: scanner motion, Wi-Fi, and encoding can overlap; "
                     "these are not separate hardware timings. Temporary write, if requested, "
                     "measures writing encoded bytes and fsync, not Image Capture file conversion."),
        }))
    else:
        print(f"PASS: complete {width} × {height} RGB PNG ({len(data)} bytes), requested {dpi} dpi")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--status", action="store_true", help="read-only: do not move the scanner")
    modes.add_argument("--dpi", type=int, choices=(300, 1200), help="request a small photo crop")
    parser.add_argument("--timing-json", action="store_true", help="output client phase timings as JSON")
    parser.add_argument("--photo-4x6", action="store_true", help="opt into a wider 4×6 inch 1200 dpi test")
    parser.add_argument("--benchmark-write", action="store_true",
                        help="with --timing-json, write/fsync a private temporary file; no file retained")
    args = parser.parse_args()
    if args.status and (args.timing_json or args.photo_4x6 or args.benchmark_write):
        parser.error("--status cannot be combined with scan timing options")
    if args.photo_4x6 and args.dpi != 1200:
        parser.error("--photo-4x6 requires --dpi 1200")
    if args.benchmark_write and not args.timing_json:
        parser.error("--benchmark-write requires --timing-json")
    try:
        if args.status:
            print(status().findtext(".//{*}State", "Unknown"))
        else:
            crop(args.dpi or 300, timing_json=args.timing_json,
                 photo=args.photo_4x6, benchmark_write=args.benchmark_write)
    except urllib.error.HTTPError as exc:
        if exc.code == 503:
            print("FAIL: scanner was unavailable before sending image data. "
                  "Run scan-diagnose.py to distinguish a refused scan session from a network failure.",
                  file=sys.stderr)
        else:
            print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, ET.ParseError, zlib.error) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
