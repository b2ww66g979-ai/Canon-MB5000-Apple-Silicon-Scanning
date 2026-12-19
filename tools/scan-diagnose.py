#!/usr/bin/env python3
"""Read the local Canon bridge's status and recent, fixed diagnostic codes."""
import argparse
from datetime import datetime
import json
import os
import re
from pathlib import Path
import subprocess
import urllib.request
import xml.etree.ElementTree as ET

LOG = Path("/usr/bin/log")
PREDICATE = 'subsystem == "local.canon.mb5000.airscan" AND category == "scan-diagnostics"'
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))

MESSAGES = {
    "MB5000_NO_SESSION": ("The printer answered but refused a scan session before TCP.",
        "Check for another scan. If the printer is idle and it keeps happening, restart the printer at its panel."),
    "MB5000_NO_REPLY": ("The scanner did not reply to the session request.",
        "Check that it is awake and on Wi-Fi. Do not assume the printer rejected the request."),
    "MB5000_UNEXPECTED_REPLY": ("The bridge received a reply it could not identify as a scan session.",
        "Check that the selected device is your Canon and that only one scan client is active."),
    "MB5000_TCP_TIMEOUT": ("The printer granted a scan session, but the data connection timed out.",
        "Check the local network and try once after the scanner is idle."),
    "MB5000_TCP_CONNECT": ("The printer granted a scan session, but the data connection failed.",
        "Close other scan clients and check the printer's Wi-Fi before retrying."),
    "MB5000_SCAN_CANCELED": ("The scan was cancelled.",
        "Once the scanner is idle, try Overview again."),
    "MB5000_SCAN_UNAVAILABLE": ("The scanner stopped before sending its first image row.",
        "Check the printer panel and close other scan apps before retrying."),
}


def timestamp(raw):
    normalized = re.sub(r" ?([+-][0-9]{2})([0-9]{2})$", r"\1:\2", raw)
    return datetime.fromisoformat(normalized)


def latest_event(output):
    events = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
            code = event["eventMessage"]
            if code not in MESSAGES:
                continue
            when = timestamp(event["timestamp"])
            if when.utcoffset() is None:
                continue
        except (TypeError, KeyError, ValueError, AttributeError):
            continue
        events.append((when, code))
    if not events:
        return None
    events.sort(key=lambda x: x[0])
    when, code = events[-1]
    # The generic SANE message often immediately follows the specific BJNP
    # reason. Prefer that nearby cause, without reusing a stale refusal.
    if code == "MB5000_SCAN_UNAVAILABLE" and len(events) >= 2:
        prev, reason = events[-2]
        if reason not in {"MB5000_SCAN_UNAVAILABLE", "MB5000_SCAN_CANCELED"} and (when-prev).total_seconds() <= 2:
            when, code = prev, reason
    explanation, action = MESSAGES[code]
    return {"code": code, "time": when.isoformat(), "explanation": explanation, "next": action}


def scan_status(port):
    try:
        with HTTP.open(f"http://127.0.0.1:{port}/eSCL/ScannerStatus", timeout=3) as result:
            state = ET.fromstring(result.read(64 * 1024)).findtext(".//{*}State")
        return state if state in ("Idle", "Processing", "Stopped") else "Unknown"
    except (ET.ParseError, OSError):
        return "Unavailable"


def production_pid():
    result = subprocess.run(["/bin/launchctl", "print", f"gui/{os.getuid()}/local.canon.mb5000.airscan"],
                            text=True, capture_output=True, check=True, timeout=4)
    match = re.search(r"^\s*pid = ([1-9][0-9]{0,8})\s*$", result.stdout, re.MULTILINE)
    return int(match[1]) if match else None


def read_diagnostic(minutes, pid):
    result = subprocess.run([LOG, "show", "--last", f"{minutes}m", "--style", "ndjson",
                             "--predicate", f"{PREDICATE} AND processIdentifier == {int(pid)}", "--no-pager"],
                            text=True, capture_output=True, check=True, timeout=12)
    return latest_event(result.stdout)


def diagnose(minutes):
    event = None
    log_status = "available"
    try:
        pid = production_pid()
        if pid is None:
            log_status = "unavailable"
        else:
            event = read_diagnostic(minutes, pid)
    except (OSError, subprocess.SubprocessError):
        log_status = "unavailable"
    return {"airscan": scan_status(18612), "wsd": scan_status(18614), "log": log_status,
            "lookback_minutes": minutes, "recent_event": event}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=int, default=10)
    parser.add_argument("--json", action="store_true", help="write JSON suitable for a local dashboard")
    args = parser.parse_args()
    if not 1 <= args.minutes <= 30:
        parser.error("--minutes must be 1–30")
    d = diagnose(args.minutes)
    if args.json:
        print(json.dumps(d))
    else:
        print(f"AirScan: {d['airscan']}; WSD fallback: {d['wsd']}")
        if d["recent_event"]:
            e = d["recent_event"]
            print(f"Latest event ({e['time']}): {e['explanation']}")
            print(e["next"])
        elif d["log"] == "available":
            print(f"No recognised diagnostic from the running AirScan service in the last {args.minutes} minutes.")
        else:
            print("macOS diagnostic log was unavailable.")
        print("This check does not start a scan. Idle does not prove the printer will grant a session.")


if __name__ == "__main__":
    main()
