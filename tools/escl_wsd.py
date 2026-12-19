#!/usr/bin/env python3
"""Experimental loopback-only eSCL flatbed/JPEG adapter for an explicit WSD queue."""
from __future__ import annotations
import argparse
from contextlib import nullcontext
from dataclasses import dataclass, field
import http.server
from http.client import HTTPException
import ipaddress
import re
import socket
import sys
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4
import xml.etree.ElementTree as ET

from wsd_scan import SCAN, post, sc

SCAN_NS = "http://schemas.hp.com/imaging/escl/2011/05/03"
PWG = "http://www.pwg.org/schemas/2010/12/sm"
ROOT = "/eSCL"
DPI = (150, 300, 600)
MAX_W, MAX_H = 2551, 3508
MAX_XML = 64 * 1024
JOB_RE = re.compile(r"/eSCL/ScanJobs/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(/NextDocument)?")
PREFIX = f'xmlns:scan="{SCAN_NS}" xmlns:pwg="{PWG}"'


def endpoint(value):
    ep = urlsplit(value)
    ip = ipaddress.IPv4Address(ep.hostname or "")
    private = any(ip in ipaddress.IPv4Network(r) for r in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    if not (private and ep.scheme == "http" and ep.netloc == f"{ip}" + (f":{ep.port}" if ep.port else "")
            and not ep.query and not ep.fragment and re.fullmatch(r"/wsd/[A-Za-z0-9_./-]+", ep.path)
            and not any(p in (".", "..") for p in ep.path.split("/"))):
        raise ValueError("Expected an explicit private IPv4 HTTP /wsd/ endpoint")
    return ep


@dataclass(frozen=True)
class Settings:
    dpi: int
    x: int
    y: int
    width: int
    height: int


def settings(data):
    if re.search(br"<!\s*(?:doctype|entity)", data, re.I):
        raise ValueError("DTD not supported")
    root = ET.fromstring(data)
    if root.tag != f"{{{SCAN_NS}}}ScanSettings":
        raise ValueError("Wrong scan settings root")
    names = lambda key: [q.text for q in root.iter() if q.tag in (f"{{{SCAN_NS}}}{key}", f"{{{PWG}}}{key}")]
    def one(key, default=None):
        values = names(key)
        if len(values) > 1:
            raise ValueError(f"Duplicate {key}")
        return values[0] if values else default
    if (one("InputSource", "Platen") != "Platen"
            or one("ColorMode", "RGB24") != "RGB24"
            or one("DocumentFormat", one("DocumentFormatExt", "image/jpeg")) != "image/jpeg"
            or one("DocumentFormatExt", "image/jpeg") != "image/jpeg"
            or one("ContentRegionUnits", "escl:ThreeHundredthsOfInches") != "escl:ThreeHundredthsOfInches"):
        raise ValueError("Only 8-bit RGB JPEG flatbed jobs in 1/300 inch are supported")
    xdpi, ydpi = int(one("XResolution", 150)), int(one("YResolution", 150))
    x, y = int(one("XOffset", 0)), int(one("YOffset", 0))
    w, h = int(one("Width", MAX_W)), int(one("Height", MAX_H))
    if not (xdpi in DPI and xdpi == ydpi and x >= 0 and y >= 0 and
            0 < w <= MAX_W - x and 0 < h <= MAX_H - y):
        raise ValueError("Invalid bounds or DPI")
    return Settings(xdpi, x, y, w, h)


def caps():
    resolutions = "".join(f"<scan:DiscreteResolution><scan:XResolution>{dpi}</scan:XResolution>"
                          f"<scan:YResolution>{dpi}</scan:YResolution></scan:DiscreteResolution>" for dpi in DPI)
    return f"""<scan:ScannerCapabilities {PREFIX}>
<pwg:Version>2.0</pwg:Version><pwg:MakeAndModel>Canon MB5000 WSD (experimental)</pwg:MakeAndModel>
<scan:Platen><scan:PlatenInputCaps><scan:MinWidth>1</scan:MinWidth><scan:MaxWidth>{MAX_W}</scan:MaxWidth>
<scan:MinHeight>1</scan:MinHeight><scan:MaxHeight>{MAX_H}</scan:MaxHeight>
<scan:MaxScanRegions>1</scan:MaxScanRegions><scan:SettingProfiles><scan:SettingProfile>
<scan:ColorModes><scan:ColorMode>RGB24</scan:ColorMode></scan:ColorModes>
<scan:DocumentFormats><pwg:DocumentFormat>image/jpeg</pwg:DocumentFormat><scan:DocumentFormatExt>image/jpeg</scan:DocumentFormatExt></scan:DocumentFormats>
<scan:SupportedResolutions><scan:DiscreteResolutions>{resolutions}</scan:DiscreteResolutions></scan:SupportedResolutions>
</scan:SettingProfile></scan:SettingProfiles></scan:PlatenInputCaps></scan:Platen></scan:ScannerCapabilities>"""

@dataclass
class Job:
    uid: str
    ticket: Settings
    created: float = field(default_factory=time.monotonic)
    expires: float = field(default_factory=lambda: time.monotonic() + 60)
    running: bool = False
    cancelled: bool = False
    remote_id: str | None = None
    cancel_started: bool = False
    cancel_ok: bool = False
    delete_pending: bool = False
    delete_done: threading.Event = field(default_factory=threading.Event)
    cancel_done: threading.Event = field(default_factory=threading.Event)
    lock: object = field(default_factory=threading.Lock)


class Cancelled(ValueError):
    pass


class WSD:
    def __init__(self, ep, transport=post, timeout=45):
        self.ep, self.transport, self.timeout = ep, transport, timeout

    def cancel(self, job, *, mark=True):
        """At most one remote cancellation, using only an ID we created."""
        with job.lock:
            if mark:
                job.cancelled = True
            jid = job.remote_id
            if jid is None or (job.cancel_started and not job.cancel_done.is_set()):
                return 202
            if job.cancel_started:
                return 204 if job.cancel_ok else 503
            job.cancel_started = True
        try:
            self.transport(self.ep, "CancelJob", lambda q: sc(q, "JobId", jid), 8)
            job.cancel_ok = True
            return 204
        except (OSError, ValueError, ET.ParseError, HTTPException):
            return 503
        finally:
            job.cancel_done.set()

    def scanner_is_idle(self):
        def fill(request):
            sc(sc(request, "RequestedElements"), "Name", "sca:ScannerStatus")
        response, _ = self.transport(self.ep, "GetScannerElements", fill, 3)
        return response.findtext(f".//{{{SCAN}}}ScannerState") == "Idle"

    def image(self, job):
        st = job.ticket
        # eSCL units are 1/300 in; WS-Scan uses 1/1000 in.
        unit = lambda n: (n * 10 + 1) // 3
        def ticket(request):
            root = sc(request, "ScanTicket")
            description = sc(root, "JobDescription")
            for tag, value in (("JobName", "Local flatbed scan"), ("JobOriginatingUserName", "Local user"),
                               ("JobInformation", "One local image")):
                sc(description, tag, value)
            params = sc(root, "DocumentParameters")
            sc(params, "Format", "exif")
            sc(params, "ImagesToTransfer", 1)
            sc(params, "ContentType", "Photo")
            dims = sc(sc(params, "InputSize"), "InputMediaSize")
            sc(dims, "Width", unit(st.x + st.width))
            sc(dims, "Height", unit(st.y + st.height))
            sc(params, "InputSource", "Platen")
            front = sc(sc(params, "MediaSides"), "MediaFront")
            sc(front, "ColorProcessing", "RGB24")
            dims = sc(front, "Resolution")
            sc(dims, "Width", st.dpi)
            sc(dims, "Height", st.dpi)
            region = sc(front, "ScanRegion")
            for field, value in (("XOffset", st.x), ("YOffset", st.y), ("Width", st.width), ("Height", st.height)):
                sc(region, "ScanRegion" + field, unit(value))
        created, _ = self.transport(self.ep, "CreateScanJob", ticket, self.timeout)
        jid = created.findtext(f"{{{SCAN}}}JobId", "")
        token = created.findtext(f"{{{SCAN}}}JobToken", "")
        if not re.fullmatch(r"[0-9]{1,10}", jid) or not token or len(token) > 1024:
            raise ValueError("Missing or invalid own WS-Scan job identity")
        with job.lock:
            job.remote_id = jid
            cancelled = job.cancelled
        try:
            if cancelled:
                self.cancel(job)
                raise Cancelled()
            def retrieve(request):
                sc(sc(request, "DocumentDescription"), "DocumentName", "IMAGE000.JPG")
                sc(request, "JobId", jid)
                sc(request, "JobToken", token)
            _, parts = self.transport(self.ep, "RetrieveImage", retrieve, self.timeout)
            images = [p.rstrip(b"\r\n") for p in parts if p and p.startswith(b"\xff\xd8\xff")]
            if len(images) != 1 or not images[0].endswith(b"\xff\xd9"):
                raise ValueError("Expected one complete JPEG")
            if job.cancelled:
                raise Cancelled()
            return images[0]
        except (OSError, ValueError, ET.ParseError, HTTPException):
            self.cancel(job, mark=False)
            raise


class Bridge(http.server.ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, port, wsd):
        if not 0 <= port <= 65535:
            raise ValueError("Invalid port")
        self.wsd = wsd
        self.lock = threading.Lock()
        self.job = None
        self.terminal = []
        self.recovery_required = False
        self.probe_active = False
        self.next_probe = 0.0
        super().__init__(("127.0.0.1", port), Handler)

    def check_recovery(self):
        """After an uncertain remote job, verify Idle before accepting a new one."""
        with self.lock:
            if (not self.recovery_required or self.probe_active or
                    time.monotonic() < self.next_probe):
                return
            self.probe_active = True
        idle = False
        try:
            idle = self.wsd.scanner_is_idle()
        except (OSError, ValueError, ET.ParseError, HTTPException):
            pass
        finally:
            with self.lock:
                self.probe_active = False
                self.next_probe = time.monotonic() + 1
                if idle:
                    self.recovery_required = False



class Handler(http.server.BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, *args):
        pass

    def answer(self, code, payload=b"", mime="text/plain", location=None):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        self.wfile.write(payload)

    def allowed(self):
        port = self.server.server_port
        if (self.headers.get_all("Host") not in ([f"localhost:{port}"], [f"localhost.:{port}"], [f"127.0.0.1:{port}"])
                or any(k in self.headers for k in ("Origin", "Sec-Fetch-Site", "Transfer-Encoding", "Expect"))):
            self.answer(400)
            return False
        return True

    def remember(self, job, state):
        self.server.terminal.append((job.uid, job.created, state, time.monotonic() + 45))
        self.server.terminal = self.server.terminal[-8:]

    def expire(self):
        now = time.monotonic()
        self.server.terminal = [entry for entry in self.server.terminal if entry[3] > now]
        job = self.server.job
        if job and not job.running and now > job.expires:
            self.remember(job, "Canceled")
            self.server.job = None

    def do_GET(self):
        if not self.allowed():
            return
        if self.path == ROOT + "/ScannerCapabilities":
            return self.answer(200, caps().encode(), "text/xml")
        if self.path == ROOT + "/ScannerStatus":
            self.server.check_recovery()
            with self.server.lock:
                self.expire()
                job = self.server.job
                state = "Processing" if job or self.server.recovery_required else "Idle"
                jobs = [(uid, created, status) for uid, created, status, _ in self.server.terminal]
                if job:
                    jobs.insert(0, (job.uid, job.created, "Processing" if job.running else "Pending"))
            reasons = {"Pending":"JobQueued", "Processing":"JobScanning", "Canceled":"JobCanceledByUser",
                       "Aborted":"ErrorsDetected", "Completed":"JobCompletedSuccessfully"}
            jobs_xml = "".join(f"<scan:JobInfo><pwg:JobUri>{ROOT}/ScanJobs/{uid}</pwg:JobUri>"
                               f"<pwg:JobUuid>{uid}</pwg:JobUuid><scan:Age>{int(time.monotonic()-created)}</scan:Age>"
                               f"<pwg:JobState>{status}</pwg:JobState><pwg:ImagesCompleted>{int(status == 'Completed')}</pwg:ImagesCompleted>"
                               f"<pwg:JobStateReasons><pwg:JobStateReason>{reasons[status]}</pwg:JobStateReason>"
                               f"</pwg:JobStateReasons></scan:JobInfo>" for uid, created, status in jobs)
            return self.answer(200, f'<scan:ScannerStatus {PREFIX}><pwg:Version>2.0</pwg:Version><pwg:State>{state}</pwg:State><scan:Jobs>{jobs_xml}</scan:Jobs></scan:ScannerStatus>'.encode(), "text/xml")

        match = JOB_RE.fullmatch(self.path)
        if not match or not match[2]:
            return self.answer(404)
        with self.server.lock:
            self.expire()
            job = self.server.job
            if not job or job.uid != match[1] or job.running:
                return self.answer(404)
            job.running = True
        result = None
        try:
            result = self.server.wsd.image(job)
        except (OSError, ValueError, ET.ParseError, HTTPException) as exc:
            if not isinstance(exc, Cancelled):
                print(f"WSD transfer failed: {exc}", file=sys.stderr, flush=True)
        finally:
            # Coordinate both locks so DELETE cannot start a cancellation
            # after the worker unlinks the job. Never hold them while waiting.
            while True:
                with self.server.lock, job.lock:
                    waiting = job.delete_done if job.delete_pending else (
                        job.cancel_done if job.cancel_started and not job.cancel_done.is_set() else None)
                    if waiting is None:
                        if job.cancelled:
                            result = None
                        self.remember(job, "Completed" if result else ("Canceled" if job.cancel_ok and job.cancelled else "Aborted"))
                        if result is None and not job.cancel_ok:
                            # Create/retrieve can fail after firmware accepted the job;
                            # don't send a new scan until the physical device is idle.
                            self.server.recovery_required = True
                            self.server.next_probe = 0.0
                        self.server.job = None
                        break
                waiting.wait()
        if result is None:
            return self.answer(409 if job.cancelled and job.cancel_ok else 503)
        self.answer(200, result, "image/jpeg")

    def do_POST(self):
        if not self.allowed():
            return
        if self.path != ROOT + "/ScanJobs":
            return self.answer(404)
        types = self.headers.get_all("Content-Type") or []
        if len(types) != 1 or self.headers.get_content_type() not in ("text/xml", "application/xml"):
            return self.answer(415)
        lengths = self.headers.get_all("Content-Length") or []
        if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,5}", lengths[0])
                or not 0 < int(lengths[0]) <= MAX_XML):
            return self.answer(400)
        try:
            payload = self.rfile.read(int(lengths[0]))
            st = settings(payload)
        except (OSError, ValueError, ET.ParseError, TypeError):
            return self.answer(400)
        self.server.check_recovery()
        with self.server.lock:
            self.expire()
            if self.server.job or self.server.recovery_required:
                return self.answer(503)
            jid = str(uuid4())
            self.server.job = Job(jid, st)
        self.answer(201, location=f"{ROOT}/ScanJobs/{jid}")

    def do_DELETE(self):
        if not self.allowed():
            return
        match = JOB_RE.fullmatch(self.path)
        if not match or match[2]:
            return self.answer(404)
        with self.server.lock:
            self.expire()
            job = self.server.job
            if not job or job.uid != match[1]:
                return self.answer(404)
            if not job.running:
                self.remember(job, "Canceled")
                self.server.job = None
                return self.answer(204)
            # Reserve the cancel while holding the server lock. The remote
            # request runs outside it so other callers never inherit our job.
            with job.lock:
                if job.delete_pending:
                    return self.answer(202)
                job.cancelled = True
                job.delete_done.clear()
                # Keep the worker linked until this DELETE completes even if
                # retrieval finishes before the cancellation call begins.
                job.delete_pending = True
        try:
            code = self.server.wsd.cancel(job)
        finally:
            with job.lock:
                job.delete_pending = False
                job.delete_done.set()
        self.answer(code)



if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("endpoint", type=endpoint)
    p.add_argument("--port", type=int, default=18614)
    p.add_argument("--bonjour", action="store_true", help="show in Image Capture on this Mac only")
    args = p.parse_args()
    with Bridge(args.port, WSD(args.endpoint)) as bridge:
        if args.bonjour:
            from local_bonjour import publish
            registration = publish(bridge.server_port)
        else:
            registration = nullcontext()
        with registration:
            try:
                bridge.serve_forever()
            except KeyboardInterrupt:
                pass
