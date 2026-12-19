"""Offline assertions for the messages in patched SANE 1.4.0."""
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

root = Path(__file__).resolve().parents[1]
rel = "backend/pixma/pixma_bjnp.c"
with tempfile.TemporaryDirectory() as tmp, tarfile.open(sys.argv[1]) as archive:
    p = Path(tmp, rel)
    p.parent.mkdir(parents=True)
    p.write_bytes(archive.extractfile("sane-backends-1.4.0/" + rel).read())
    subprocess.run([sys.executable, root / "patch.py"], cwd=tmp, check=True)
    text = p.read_text()
    assert "return device[devno].session_id != 0;" in text
    assert "return resp_len > 0 ? -2 : -1;" in text
    for marker in [
        "MB5000_NO_SESSION: Printer returned session ID zero before TCP",
        "MB5000_UNEXPECTED_REPLY: No recognized session grant before TCP",
        "MB5000_NO_REPLY: No BJNP session reply before TCP",
        "MB5000_TCP_TIMEOUT: Printer granted a session",
        "MB5000_TCP_CONNECT: Printer granted a session",
    ]:
        assert text.count(marker) == 1, marker
        code = marker.split(":")[0]
        assert text.count(f'bjnp_log_scan_event ("{code}");') == 1
    assert 'if (transport_error == ETIMEDOUT)\n    {\n      bjnp_log_scan_event ("MB5000_TCP_TIMEOUT");' in text
    assert 'os_log_create ("local.canon.mb5000.airscan", "scan-diagnostics")' in text
    assert 'os_log_error (bjnp_scan_log, "%{public}s", code)' in text
print("Verified separate diagnostics for zero grant, missing/invalid reply, and granted TCP failure.")
