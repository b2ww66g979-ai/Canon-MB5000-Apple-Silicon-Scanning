"""Offline check against the official SANE 1.4.0 source archive."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

project = Path(__file__).resolve().parents[1]
relative = Path("backend/pixma/pixma_bjnp.c")
with TemporaryDirectory() as directory, tarfile.open(sys.argv[1]) as archive:
    root = Path(directory)
    path = root / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(archive.extractfile(f"sane-backends-1.4.0/{relative}").read())
    subprocess.run([sys.executable, project / "patch.py"], cwd=root, check=True)
    source = path.read_text()
    matches = re.findall(r"timeout.tv_usec = (\(device\[(?:devno|dev_no)\]"
                         r"\.bjnp_ip_timeout %1000\) \* BJNP_USLEEP_MS);", source)
    assert len(matches) == 3
    assert "&& resp-> seq_no != cmd->seq_no" not in source
    assert re.search(r"bjnp_finish_job \(devno\);\s*device\[devno\]\.session_id = 0;"
                     r"\s*close \(device\[devno\]\.tcp_socket\);", source)
    c = root / "timeout.c"
    c.write_text("""#include <assert.h>
#define BJNP_USLEEP_MS 1000
int main(void) {
    int dev_no = 0, devno = 0;
    struct device { int bjnp_ip_timeout; } device[1];
    int inputs[] = {0, 1, 999, 1000, 1500, 10000, 10500};
    for (int i = 0; i < sizeof(inputs)/sizeof(inputs[0]); ++i) {
        int ms = device[0].bjnp_ip_timeout = inputs[i];
""" + "\n".join(f"        assert(ms/1000*1000000 + {expr} == ms*1000);" for expr in matches)
        + "\n    }\n    return 0;\n}\n")
    exe = root / "timeout-test"
    subprocess.run([os.environ.get("CC", "cc"), c, "-o", exe], check=True)
    subprocess.run([exe], check=True)
print("Verified all three timeval conversions, EINTR guard and close-state reset.")
