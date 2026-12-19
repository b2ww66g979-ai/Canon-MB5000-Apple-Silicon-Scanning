#!/usr/bin/env python3
"""One manual, private flatbed test over the standard WS-Scan service."""
import argparse
from email import policy
from email.parser import BytesParser
from http.client import HTTPConnection, HTTPException
import ipaddress
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4
import xml.etree.ElementTree as ET

SOAP = "http://www.w3.org/2003/05/soap-envelope"
WSA = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
SCAN = "http://schemas.microsoft.com/windows/2006/08/wdp/scan"
MAX = 16 * 1024 * 1024
for prefix, uri in [("soap", SOAP), ("wsa", WSA), ("sca", SCAN)]:
    ET.register_namespace(prefix, uri)


def element(parent, ns, tag, value=None):
    node = ET.SubElement(parent, "{" + ns + "}" + tag)
    if value is not None:
        node.text = str(value)
    return node


def sc(parent, tag, value=None):
    return element(parent, SCAN, tag, value)


def post(endpoint, action, populate, timeout):
    envelope = ET.Element("{" + SOAP + "}Envelope")
    header = element(envelope, SOAP, "Header")
    element(header, WSA, "MessageID", f"urn:uuid:{uuid4()}")
    element(header, WSA, "To", endpoint.geturl())
    reply = element(header, WSA, "ReplyTo")
    element(reply, WSA, "Address", WSA + "/role/anonymous")
    element(header, WSA, "Action", SCAN + "/" + action)
    request = sc(element(envelope, SOAP, "Body"), action + "Request")
    populate(request)
    conn = HTTPConnection(endpoint.hostname, endpoint.port or 80, timeout=timeout)
    try:
        conn.request("POST", endpoint.path, ET.tostring(envelope, encoding="utf-8",
                     xml_declaration=True), {"Content-Type": "application/soap+xml",
                     "Cache-Control": "no-cache", "Pragma": "no-cache", "User-Agent": "WSDAPI"})
        response = conn.getresponse()
        media = response.getheader("Content-Type", "")
        data = response.read(MAX + 1)
        if len(data) > MAX:
            raise ValueError("WS-Scan reply exceeded 16 MiB")
        if "multipart/" in media.lower():
            msg = BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: " + media.encode("ascii") + b"\r\n\r\n" + data)
            chunks = [p.get_payload(decode=True) for p in msg.iter_parts()]
        else:
            chunks = [data]
        if not chunks or not chunks[0]:
            raise ValueError(f"{action}: empty SOAP response")
        doc = ET.fromstring(chunks[0])
        fault = doc.find(".//{" + SOAP + "}Fault")
        if fault is not None:
            reason = fault.findtext(".//{" + SOAP + "}Text") or "not supplied"
            code = fault.findtext(".//{" + SOAP + "}Subcode/{" + SOAP + "}Value")
            raise ValueError(f"{action} HTTP {response.status}: {code or 'SOAP fault'}: {reason}")
        if response.status != 200:
            raise ValueError(f"{action} HTTP {response.status}")
        result = doc.find(".//{" + SCAN + "}" + action + "Response")
        if result is None:
            raise ValueError(f"{action}: expected SOAP response absent")
        return result, chunks[1:]
    finally:
        conn.close()


def scan(args, ep):
    units = round(args.mm * 1000 / 25.4)
    def ticket(request):
        root = sc(request, "ScanTicket")
        description = sc(root, "JobDescription")
        for tag, value in (("JobName", "Flatbed preview test"), ("JobOriginatingUserName", "Local user"),
                           ("JobInformation", "One local test image")):
            sc(description, tag, value)
        params = sc(root, "DocumentParameters")
        sc(params, "Format", args.format)
        sc(params, "ImagesToTransfer", 1)
        sc(params, "ContentType", "Photo")
        dims = sc(sc(params, "InputSize"), "InputMediaSize")
        sc(dims, "Width", units)
        sc(dims, "Height", units)
        sc(params, "InputSource", "Platen")
        front = sc(sc(params, "MediaSides"), "MediaFront")
        sc(front, "ColorProcessing", "RGB24")
        dims = sc(front, "Resolution")
        sc(dims, "Width", args.dpi)
        sc(dims, "Height", args.dpi)
        region = sc(front, "ScanRegion")
        for tag, value in (("ScanRegionXOffset", 0), ("ScanRegionYOffset", 0),
                           ("ScanRegionWidth", units), ("ScanRegionHeight", units)):
            sc(region, tag, value)

    job, _ = post(ep, "CreateScanJob", ticket, args.timeout)
    job_id = job.findtext("{" + SCAN + "}JobId")
    token = job.findtext("{" + SCAN + "}JobToken")
    if not job_id or not job_id.isascii() or not job_id.isdecimal() or len(job_id) > 10 or not 1 <= int(job_id) <= 2147483648:
        raise ValueError("CreateScanJob response had no valid JobId")
    finished = False
    try:
        if not token:
            raise ValueError("CreateScanJob response had no JobToken")
        print("CreateScanJob: accepted", flush=True)
        def retrieve(request):
            sc(sc(request, "DocumentDescription"), "DocumentName", "IMAGE000.JPG")
            sc(request, "JobId", job_id)
            sc(request, "JobToken", token)
        _, parts = post(ep, "RetrieveImage", retrieve, args.timeout)
        result = next((part for part in parts if part.startswith(b"\xff\xd8\xff") and
                       part.rstrip(b"\r\n").endswith(b"\xff\xd9")), None)
        if result is None:
            raise ValueError("RetrieveImage: missing complete JPEG attachment")
        with TemporaryDirectory(prefix="canon-wsd-check-") as tmp:
            image = Path(tmp) / "test.jpg"
            image.write_bytes(result)
            converted = Path(tmp) / "decode.png"
            subprocess.run(["/usr/bin/sips", "-s", "format", "png", str(image),
                            "--out", str(converted)], check=True, capture_output=True, timeout=15)
            if not converted.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("JPEG decode did not produce PNG")
            props = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight",
                                    str(converted)], check=True, capture_output=True, text=True, timeout=15)
            size = [line.split(": ", 1)[1] for line in props.stdout.splitlines() if "pixel" in line]
        finished = True
        print(f"RetrieveImage: decoded JPEG {size[0]}×{size[1]}, {len(result)} bytes; no photo retained")
    finally:
        if not finished:
            try:
                post(ep, "CancelJob", lambda node: sc(node, "JobId", job_id), min(10, args.timeout))
                print("CancelJob: acknowledged")
            except (ValueError, OSError, HTTPException, ET.ParseError) as error:
                print(f"CancelJob: not verified ({error})")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("url")
    p.add_argument("--scan", action="store_true", help="explicitly move the flatbed")
    p.add_argument("--mm", type=float, default=15)
    p.add_argument("--dpi", type=int, default=150)
    p.add_argument("--format", choices=["exif", "jfif"], default="exif")
    p.add_argument("--timeout", type=int, default=30)
    a = p.parse_args()
    ep = urlsplit(a.url)
    try:
        assert ep.scheme == "http" and ep.hostname and not ep.username and not ep.query and not ep.fragment
        assert ipaddress.ip_address(ep.hostname).is_private
        assert ep.path.startswith("/wsd/")
        assert math.isfinite(a.mm) and 5 <= a.mm <= 35 and a.dpi in (150, 300, 600)
        assert 2 <= a.timeout <= 60
    except (AssertionError, ValueError):
        p.error("use an explicit private HTTP /wsd/ endpoint, 5–35 mm, and 150/300/600 dpi")
    try:
        def populate(node):
            names = sc(node, "RequestedElements")
            sc(names, "Name", "sca:ScannerStatus")
        body, _ = post(ep, "GetScannerElements", populate, a.timeout)
        state = body.findtext(".//{" + SCAN + "}ScannerState")
        if not state:
            raise ValueError("Printer did not return its scanner state")
        print(f"ScannerState: {state}", flush=True)
        if a.scan:
            if state != "Idle":
                raise ValueError("Scanner is not Idle; no job started")
            scan(a, ep)
    except (OSError, HTTPException, ValueError, ET.ParseError, subprocess.SubprocessError) as error:
        p.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
