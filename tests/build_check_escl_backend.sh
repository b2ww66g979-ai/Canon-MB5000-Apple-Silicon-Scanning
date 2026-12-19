#!/bin/bash
# Build the production state machine with only SANE's synthetic backend.
set -eu
src="$(cd "$(dirname "$0")/.." && pwd)"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
for f in airbuild.py compile.sh rebuild.sh patch.py hires.py reliability.py interpolation.h BridgeInfo.plist; do
    cp "$src/$f" "$scratch/"
done
for f in airsane.tar.gz sane.tar.gz libusb.tar.bz2 jpeg.tar.gz png.tar.xz; do
    ln -s "$src/$f" "$scratch/$f"
done
mkdir -p "$scratch/tools"
cp "$src/tools/check-build.sh" "$scratch/tools/"
cd "$scratch"
python3 - <<'PY'
from pathlib import Path
import os
port = int(os.environ.get("CANON_TEST_PORT", "28779"))
assert 1024 <= port <= 65535
p = Path("rebuild.sh")
s = p.read_text()
a = "BACKENDS=pixma PRELOADABLE_BACKENDS=pixma"
assert s.count(a) == 1
p.write_text(s.replace(a, "BACKENDS=test PRELOADABLE_BACKENDS=test"))
p = Path("airbuild.py")
s = p.read_text()
assert s.count("pixma:MB5000") == 1 and s.count("  waitForNetwork();") == 1
p.write_text(s.replace("pixma:MB5000", "test:").replace(":18612", f":{port}")
             .replace("  waitForNetwork();", ""))
PY
# Test build only: open a deterministic window after priming, before encoding.
cat >> reliability.py <<'PYTEST'
replace("server/server.cpp", [
    ('#include <functional>', '#include <functional>\n#include <thread>\n#include <chrono>'),
    ('        if (job->beginTransfer(&timing)) {', """        if (job->beginTransfer(&timing)) {
          std::clog << "TEST_PRIMED" << std::endl;
          std::this_thread::sleep_for(std::chrono::milliseconds(1200));"""),
])
replace("server/scanjob.cpp", [
    ('#include <chrono>', '#include <chrono>\n#include <cstdlib>\n#include <thread>'),
    ('      const auto status = mpSession->read(mFirstRow).status();',
     """      if (std::getenv("CANON_TEST_DELAY_FIRST_ROW")) {
        std::clog << "TEST_BEFORE_FIRST_ROW" << std::endl;
        std::this_thread::sleep_for(std::chrono::milliseconds(1200));
      }
      const auto status = mpSession->read(mFirstRow).status();"""),
    ('  const bool canceledByClient =\n', """  if (std::getenv("CANON_TEST_RACING_DISCONNECT") && mCancelRequested) {
    mState = aborted;
    os.setstate(std::ios_base::badbit);
  }
  const bool canceledByClient =
"""),
])
PYTEST
bash compile.sh
nm airsaned > symbols.txt
grep -q '_sane_test_init$' symbols.txt
if grep -q '_sane_pixma_init$' symbols.txt; then
    echo "Unexpected physical backend in synthetic test build" >&2
    exit 1
fi
python3 "$src/tests/check_escl_backend.py" "$scratch/airsaned" "$@"
