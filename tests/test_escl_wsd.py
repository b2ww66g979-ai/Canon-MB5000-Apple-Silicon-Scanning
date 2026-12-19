import http.client
from pathlib import Path
import sys
import threading
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from escl_wsd import Bridge, Settings, WSD, endpoint, settings
from wsd_scan import SCAN, sc

JPEG_SENTINEL = b"\xff\xd8\xffmock\xff\xd9"  # Wire framing only; not a decodable photograph.
TICKET = b'<scan:ScanSettings xmlns:scan="http://schemas.hp.com/imaging/escl/2011/05/03"><scan:Width>60</scan:Width><scan:Height>70</scan:Height></scan:ScanSettings>'


class Fake:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, ep, action, populate, timeout):
        req = ET.Element(action)
        populate(req)
        self.calls.append((action, req))
        response = ET.Element(action + "Response")
        if action == "CreateScanJob":
            sc(response, "JobId", "42")
            sc(response, "JobToken", "known-own-token")
        return response, [JPEG_SENTINEL] if action == "RetrieveImage" and not self.fail else []


class Test(unittest.TestCase):
    def setUp(self):
        self.transport = Fake()
        self.wsd = WSD(endpoint("http://10.0.0.10:8080/wsd/test"), self.transport)
        self.server = Bridge(0, self.wsd)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def call(self, method, path, body=None, headers=None):
        con = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        try:
            if method == "POST" and headers is None:
                headers = {"Content-Type": "text/xml"}
            con.request(method, path, body=body, headers=headers or {})
            res = con.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            con.close()

    def new(self):
        code, headers, _ = self.call("POST", "/eSCL/ScanJobs", TICKET)
        self.assertEqual(201, code)
        return headers["Location"]

    def test_probe_caps_and_status_does_not_touch_wsd(self):
        for suffix in ("ScannerCapabilities", "ScannerStatus"):
            code, _, payload = self.call("GET", "/eSCL/" + suffix)
            self.assertEqual(200, code)
            ET.fromstring(payload)
        self.assertEqual([], self.transport.calls)

    def test_retrieval_is_once_and_bound_to_returned_job(self):
        location = self.new()
        self.assertEqual([], self.transport.calls)
        self.assertEqual(503, self.call("POST", "/eSCL/ScanJobs", TICKET)[0])
        code, headers, image = self.call("GET", location + "/NextDocument")
        self.assertEqual((200, "image/jpeg", JPEG_SENTINEL), (code, headers["Content-Type"], image))
        self.assertEqual(404, self.call("GET", location + "/NextDocument")[0])
        self.assertEqual(["CreateScanJob", "RetrieveImage"], [x[0] for x in self.transport.calls])
        self.assertEqual("known-own-token", self.transport.calls[1][1].findtext(f"{{{SCAN}}}JobToken"))
        self.assertEqual("200", self.transport.calls[0][1].findtext(f".//{{{SCAN}}}ScanRegionWidth"))

    def test_failure_cancels_only_own_wsd_job(self):
        self.transport.fail = True
        path = self.new()
        self.assertEqual(503, self.call("GET", path + "/NextDocument")[0])
        action, req = self.transport.calls[-1]
        self.assertEqual(("CancelJob", "42"), (action, req.findtext(f"{{{SCAN}}}JobId")))
        self.assertIn(b"Idle", self.call("GET", "/eSCL/ScannerStatus")[2])

    def test_unacknowledged_cancel_waits_for_physical_idle(self):
        actual_state = "Processing"
        self.transport.fail = True
        real = self.transport

        def transport(*args):
            response, attachments = real(*args)
            if args[1] == "CancelJob":
                raise OSError("cancel reply did not arrive")
            if args[1] == "GetScannerElements":
                if actual_state == "Unreachable":
                    raise OSError("status unavailable")
                sc(sc(response, "ScannerStatus"), "ScannerState", actual_state)
            return response, attachments

        self.wsd.transport = transport
        job = self.new()
        self.assertEqual(503, self.call("GET", job + "/NextDocument")[0])
        self.assertEqual(503, self.call("POST", "/eSCL/ScanJobs", TICKET)[0])
        self.assertIn(b">Processing<", self.call("GET", "/eSCL/ScannerStatus")[2])
        actual_state = "Unreachable"
        with self.server.lock:
            self.server.next_probe = 0.0
        self.assertEqual(503, self.call("POST", "/eSCL/ScanJobs", TICKET)[0])
        actual_state = "Idle"
        self.transport.fail = False
        with self.server.lock:
            self.server.next_probe = 0.0
        fresh = self.new()
        self.assertEqual(200, self.call("GET", fresh + "/NextDocument")[0])
        self.assertEqual(2, sum(a == "CreateScanJob" for a, _ in real.calls))
        self.assertEqual(1, sum(a == "CancelJob" for a, _ in real.calls))

    def test_lost_create_reply_recovers_without_guessing_a_job_id(self):
        real = self.transport
        def transport(*args):
            response, attachments = real(*args)
            if args[1] == "CreateScanJob":
                raise OSError("create reply did not arrive")
            if args[1] == "GetScannerElements":
                sc(sc(response, "ScannerStatus"), "ScannerState", "Idle")
            return response, attachments
        self.wsd.transport = transport
        first = self.new()
        self.assertEqual(503, self.call("GET", first + "/NextDocument")[0])
        self.assertIn(b">Idle<", self.call("GET", "/eSCL/ScannerStatus")[2])
        self.assertEqual(["CreateScanJob", "GetScannerElements"], [a for a, _ in real.calls])

    def test_delete_pending_job_makes_no_wsd_calls(self):
        path = self.new()
        self.assertEqual(204, self.call("DELETE", path)[0])
        self.assertEqual(404, self.call("GET", path + "/NextDocument")[0])
        self.assertEqual([], self.transport.calls)

    def cancel_during(self, operation):
        entered, resume = threading.Event(), threading.Event()
        reply = []
        real = self.transport
        def slow(*args):
            result = real(*args)
            if args[1] == operation:
                entered.set()
                if not resume.wait(4):
                    raise ValueError("test timeout")
            return result
        self.wsd.transport = slow
        path = self.new()
        worker = threading.Thread(target=lambda: reply.append(self.call("GET", path + "/NextDocument")), daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            expected_code = 202 if operation == "CreateScanJob" else 204
            self.assertEqual(expected_code, self.call("DELETE", path)[0])
            self.assertEqual(503, self.call("POST", "/eSCL/ScanJobs", TICKET)[0])
        finally:
            resume.set()
            worker.join(5)
        self.assertEqual(409, reply[0][0])
        self.assertEqual(b"", reply[0][2])
        calls = [a for a, _ in real.calls]
        expected = ["CreateScanJob", "CancelJob"] if operation == "CreateScanJob" else ["CreateScanJob", "RetrieveImage", "CancelJob"]
        self.assertEqual(expected, calls)
        self.assertEqual("42", real.calls[-1][1].findtext(f"{{{SCAN}}}JobId"))
        self.assertIn(b"Idle", self.call("GET", "/eSCL/ScannerStatus")[2])

    def test_delete_during_create_cancels_before_retrieve(self):
        self.cancel_during("CreateScanJob")

    def test_delete_during_retrieval_does_not_release_early(self):
        self.cancel_during("RetrieveImage")

    def test_cancel_reply_pending_blocks_new_jobs_after_retrieval_ends(self):
        fetching, cancelling = threading.Event(), threading.Event()
        allow_fetch, allow_cancel = threading.Event(), threading.Event()
        real, results = self.transport, {}
        def slow(*args):
            result = real(*args)
            event = {"RetrieveImage": (fetching, allow_fetch), "CancelJob": (cancelling, allow_cancel)}.get(args[1])
            if event:
                event[0].set()
                if not event[1].wait(4):
                    raise ValueError("test timeout")
            return result
        self.wsd.transport = slow
        path = self.new()
        fetch = threading.Thread(target=lambda: results.update(fetch=self.call("GET", path + "/NextDocument")[0]))
        cancel = threading.Thread(target=lambda: results.update(cancel=self.call("DELETE", path)[0]))
        fetch.start()
        try:
            self.assertTrue(fetching.wait(2))
            cancel.start()
            self.assertTrue(cancelling.wait(2))
            allow_fetch.set()
            fetch.join(0.1)
            self.assertTrue(fetch.is_alive())
            self.assertEqual(503, self.call("POST", "/eSCL/ScanJobs", TICKET)[0])
            self.assertEqual(202, self.call("DELETE", path)[0])
        finally:
            allow_fetch.set()
            allow_cancel.set()
            fetch.join(5)
            if cancel.ident is not None:
                cancel.join(5)
        self.assertEqual({"fetch": 409, "cancel": 204}, results)
        self.assertEqual(1, sum(a == "CancelJob" for a, _ in real.calls))

    def test_job_status_contains_apple_job_info_before_and_after_retrieval(self):
        location = self.new()
        def job_status():
            doc = ET.fromstring(self.call("GET", "/eSCL/ScannerStatus")[2])
            node = doc.find(".//{*}JobInfo")
            return tuple(node.findtext("{*}" + key) for key in ("JobUri", "JobState", "ImagesCompleted"))
        self.assertEqual((location, "Pending", "0"), job_status())
        self.assertEqual(200, self.call("GET", location + "/NextDocument")[0])
        self.assertEqual((location, "Completed", "1"), job_status())

    def test_xml_content_type_required_but_charset_allowed(self):
        self.assertEqual(415, self.call("POST", "/eSCL/ScanJobs", TICKET, {})[0])
        self.assertEqual(415, self.call("POST", "/eSCL/ScanJobs", TICKET, {"Content-Type": "text/plain"})[0])
        self.assertEqual(201, self.call("POST", "/eSCL/ScanJobs", TICKET, {"Content-Type": "application/xml; charset=utf-8"})[0])

    def test_browser_guard_and_ticket_validators(self):
        self.assertEqual(400, self.call("POST", "/eSCL/ScanJobs", TICKET, {"Origin": "http://example.test"})[0])
        self.assertEqual(400, self.call("GET", "/eSCL/ScannerStatus", headers={"Host":"example.test"})[0])
        self.assertEqual(400, self.call("POST", "/eSCL/ScanJobs", TICKET.replace(b">70<", b">999999<"))[0])
        self.assertEqual([], self.transport.calls)
        self.assertEqual(Settings(150, 0, 0, 60, 70), settings(TICKET))
        with self.assertRaises(ValueError):
            endpoint("http://203.0.113.12/wsd/test")


if __name__ == "__main__":
    unittest.main()
