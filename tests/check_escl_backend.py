"""Offline test of the real eSCL server built with SANE's test backend only."""
import importlib.util
import os
from pathlib import Path
import socket
import signal
import re
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import concurrent.futures
from urllib.error import HTTPError

tool = Path(__file__).resolve().parents[1] / "tools/scan-check.py"
spec = importlib.util.spec_from_file_location("scan_check", tool)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
binary = Path(sys.argv[1]).resolve()
symbols = {line.split()[-1] for line in subprocess.check_output(
    ["nm", str(binary)], text=True).splitlines() if line.split()}
if "_sane_test_init" not in symbols or "_sane_pixma_init" in symbols:
    raise SystemExit("Refusing to run: need a test-only SANE build")
port = int(os.environ.get('CANON_TEST_PORT', '28779'))
base = f"http://127.0.0.1:{port}"

# Refuse to run if the test socket has already been assigned.
with socket.socket() as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    sock.bind(("127.0.0.1", port))

# Avoid changing scan-check.py's production endpoint.
from urllib.request import Request, urlopen
def call(path, method="GET", data=None, timeout=5):
    return urlopen(Request(base + path, data=data, method=method,
                           headers={"Content-Type": "text/xml"}), timeout=timeout)
check.call = call


def job_state(path):
    body = check.status()
    for job in body.findall(".//{*}JobInfo"):
        if job.findtext("{*}JobUri") == path:
            return job.findtext("{*}JobState"), job.findtext("{*}ImagesCompleted")
    raise AssertionError(f"No status for test job {path}")


def wait_for_primed(log):
    for _ in range(150):
        if "TEST_PRIMED" in log.read():
            return
        time.sleep(0.015)
    raise AssertionError("The offline scanner never reached the encode gate")


def disconnect_and_retry(config, proc, after_headers, also_cancel=False):
    with (config / "log").open() as observer:
        observer.seek(0, 2)
        job = check.start(700, 150)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.sendall(f"GET {job}/NextDocument HTTP/1.1\r\n"
                         f"Host: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
            wait_for_primed(observer)
            if after_headers:
                with conn.makefile("rb") as response:
                    assert response.readline() == b"HTTP/1.1 200 OK\r\n"
            # Abort only our own legitimate local test request, not the server.
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    if also_cancel:
        check.cancel(job)
        assert job_state(job) == ("Canceled", "0"), job_state(job)
    for _ in range(90):
        assert proc.poll() is None
        try:
            check.idle()
            break
        except ValueError:
            time.sleep(0.1)
    else:
        raise AssertionError("Client disconnect left the scanner busy")
    retry = check.start(60, 150)
    with call(retry + "/NextDocument") as response:
        assert response.status == 200
        check.verify_png(response.read())
    assert job_state(retry) == ("Completed", "1")
    check.cancel(retry)
    assert job_state(retry) == ("Completed", "1")
    print("stream disconnected", "after headers" if after_headers else "before headers",
          "– same process, next scan: complete PNG")


def two_clients(config):
    first, second = [check.start(60, 150) for _ in range(2)]
    assert first != second

    def get(job):
        try:
            with call(job + "/NextDocument") as response:
                assert response.status == 200
                check.verify_png(response.read())
                return response.status
        except HTTPError as error:
            return error.code

    with (config / "log").open() as observer, concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        observer.seek(0, 2)
        scanning = pool.submit(get, first)
        wait_for_primed(observer)
        assert pool.submit(get, second).result(timeout=5) == 503
        assert scanning.result(timeout=5) == 200
    assert job_state(first) == ("Completed", "1")
    assert job_state(second) == ("Aborted", "0")
    check.idle()
    print("overlapping clients: second got 503, first completed, daemon idle")


def run(status, expected_status, expected_job, early_cancel=False, raced_disconnect=False):
    with TemporaryDirectory(prefix="canon-escl-test-") as temp:
        config = Path(temp)
        (config / "dll.conf").write_text("test\n")
        (config / "test.conf").write_text(
            f'number_of_devices 1\nread-status-code "{status}"\n'
            'test-picture "Color pattern"\n'
        )
        with (config / "log").open("w+") as logfile:
            proc = subprocess.Popen([
                binary, "--interface=lo0", f"--listen-port={port}",
                "--mdns-announce=false", "--web-interface=false",
                "--hotplug=false", "--network-hotplug=false", "--debug=true",
            ], env={**os.environ, "SANE_CONFIG_DIR": temp,
                       **({"CANON_TEST_DELAY_FIRST_ROW": "1"} if early_cancel else {}),
                       **({"CANON_TEST_RACING_DISCONNECT": "1"} if raced_disconnect else {})},
                stdout=logfile, stderr=logfile)
            try:
                for _ in range(100):
                    assert proc.poll() is None
                    try:
                        check.idle()
                        break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("Isolated test server did not start")
                # Verify the deterministic backend is reported, not a physical Canon.
                with call("/eSCL/ScannerCapabilities") as response:
                    assert b"Noname" in response.read()
                if raced_disconnect:
                    disconnect_and_retry(config, proc, after_headers=False, also_cancel=True)
                    print("overlapping disconnect and active DELETE retained Canceled/0")
                    return
                path = check.start(60, 150)
                if early_cancel:
                    def read_early():
                        try:
                            with call(path + "/NextDocument") as response:
                                return response.status, len(response.read())
                        except HTTPError as exc:
                            return exc.code, len(exc.read())
                    with (config / "log").open() as observer, concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                        observer.seek(0, 2)
                        future = pool.submit(read_early)
                        for _ in range(150):
                            if "TEST_BEFORE_FIRST_ROW" in observer.read():
                                break
                            time.sleep(0.015)
                        else:
                            raise AssertionError("No active first-row read to cancel")
                        check.cancel(path)
                        assert future.result(timeout=5) == (409, 0)
                    assert job_state(path) == ("Canceled", "0"), job_state(path)
                    check.idle()
                    print("cancel raced with a failing first read: 409/0, Canceled instead of Aborted")
                    return
                try:
                    with call(path + "/NextDocument") as response:
                        assert response.status == expected_status
                        timing = response.getheader("Server-Timing")
                        assert re.fullmatch(r"sane-open;dur=\d+,\s*sane-start;dur=\d+,\s*sane-first-row;dur=\d+", timing), timing
                        check.verify_png(response.read())
                except HTTPError as error:
                    assert expected_status != 200 and error.code == expected_status
                assert job_state(path) == expected_job, job_state(path)
                with call(path, "DELETE"):
                    pass
                assert job_state(path) == expected_job, job_state(path)
                print(f"{status}: HTTP {expected_status}, job {expected_job}")
                if expected_status == 200:
                    with (config / "log").open() as observer:
                        observer.seek(0, 2)
                        active = check.start(60, 150)
                        def read_next():
                            try:
                                with call(active + "/NextDocument") as response:
                                    return response.status, len(response.read())
                            except HTTPError as error:
                                return error.code, len(error.read())
                        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                            pending_read = pool.submit(read_next)
                            wait_for_primed(observer)
                            with call(active, "DELETE"):
                                pass
                            assert pending_read.result(timeout=5) == (409, 0)
                            assert job_state(active) == ("Canceled", "0")
                    retry = check.start(60, 150)
                    with call(retry + "/NextDocument") as response:
                        assert response.status == 200
                        check.verify_png(response.read())
                    assert job_state(retry) == ("Completed", "1")
                    print("cancel after priming: 409/0, next scan: complete PNG")
                    for after_headers in (False, True):
                        disconnect_and_retry(config, proc, after_headers)
                    two_clients(config)
                pending = check.start(60, 150)
                assert job_state(pending) == ("Pending", "0"), job_state(pending)
                with call(pending, "DELETE"):
                    pass
                assert job_state(pending) == ("Canceled", "0"), job_state(pending)
                try:
                    with call(pending + "/NextDocument"):
                        raise AssertionError("Canceled job could still be read")
                except HTTPError as error:
                    assert error.code == 404, error.code
            except Exception:
                logfile.seek(0)
                print(logfile.read(), file=sys.stderr)
                raise
            finally:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


run("SANE_STATUS_INVAL", 503, ("Aborted", "0"))
run("Default", 200, ("Completed", "1"))

run("SANE_STATUS_INVAL", 409, ("Canceled", "0"), early_cancel=True)

run("Default", 409, ("Canceled", "0"), raced_disconnect=True)
