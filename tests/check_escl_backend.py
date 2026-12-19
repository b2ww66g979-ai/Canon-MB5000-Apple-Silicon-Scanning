"""Offline test of the real eSCL server built with SANE's test backend only."""
import importlib.util
import os
from pathlib import Path
import socket
import signal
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
port = 28779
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


def run(status, expected_status, expected_job, check_delete):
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
            ], env={**os.environ, "SANE_CONFIG_DIR": temp},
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
                path = check.start(60, 150)
                try:
                    with call(path + "/NextDocument") as response:
                        assert response.status == expected_status
                        check.verify_png(response.read())
                except HTTPError as error:
                    assert expected_status != 200 and error.code == expected_status
                assert job_state(path) == expected_job, job_state(path)
                with call(path, "DELETE"):
                    pass
                if check_delete:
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
                            for _ in range(150):
                                if "TEST_PRIMED" in observer.read():
                                    break
                                time.sleep(0.015)
                            else:
                                raise AssertionError("The offline scanner never reached the encode gate")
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


terminal_delete_fixed = "--terminal-delete-fixed" in sys.argv[2:]
run("SANE_STATUS_INVAL", 503, ("Aborted", "0"), terminal_delete_fixed)
run("Default", 200, ("Completed", "1"), terminal_delete_fixed)
