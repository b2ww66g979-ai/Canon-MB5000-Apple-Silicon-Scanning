# Canon MB5000 AirScan compatibility (source candidate)

Local Image Capture helper for a Canon MAXIFY MB5060. The helper listens on loopback only and publishes only to the local Mac. Use the scanner's IPv4 address in your own configuration; none is included.

## Verified on hardware

- Official Canon ICA 5.0.0 could scan to USB on an Apple-silicon Mac running macOS 26.7.1. The official Wi-Fi path returned no file in controlled retries on both 26.7.1 and 27.2.1, despite discovery working. A separate native GUI run on 27.2.1 succeeded. This does not identify the cause inside Canon's proprietary driver.
- The original helper loaded on 27.2.1, but crashed on 26.7.1 in libusb's event initialization. Its binary imported `pipe2`; the symbol exists on 27.2.1 and is absent on 26.7.1, where the faulting address was zero.
- Rebuilding libusb with the portable `pipe` fallback fixed the crash. The helper also spent time resolving its own hostname unnecessarily; use the fixed loopback hostname for publishing. Supplying the scanner's reachable IPv4 address avoided a separate discovery timeout. The resulting helper saved a decodable 300 dpi crop from the physical scanner through Apple's Image Capture framework.
- This is the **preset-resolution** configuration. Experimental custom-DPI advertisements did not work reliably in Image Capture and are not included. Above 1200 dpi, the flatbed helper interpolates; it does not recover additional optical detail.

## Build inputs

The build recipes expect the following unmodified upstream archives next to the scripts (rename as indicated): AirSane 0.4.16 (`airsane.tar.gz`), sane-backends 1.4.0 (`sane.tar.gz`), libusb 1.0.30 (`libusb.tar.bz2`), IJG JPEG 10 (`jpeg.tar.gz`), and libpng 1.6.59 (`png.tar.xz`). Use the official upstream downloads. No Canon binaries, scan images, machine logs or private configuration are provided.

With Apple Command Line Tools and Python 3, run `bash compile.sh` from a fresh directory. A fresh build from these archives completed on Apple silicon and passed the standalone binary checks. This builds the executable; it is not a macOS installer.

Create a directory with a `pixma.conf` declaring `auto_detection=no` and `bjnp://YOUR_SCANNER_IPV4:8612`. Then run `bash tools/run-local.sh "/path/to/scanner config"`. This starts the helper in the foreground on loopback, with the web UI off; it does not start a scan or install a background service. Do not run it alongside an already installed bridge on port 18612. Use Control-C when idle to stop. Grant local network access to the helper if macOS asks. Compare the original upstream licenses before redistributing binaries.

## Scan cancellation and failed previews

The bridge now cleans up a cancelled scan on the same worker that owns its
scanner session. A cancelled or disconnected client must not leave the job
counting as an active scan. The HTTP connection suppresses SIGPIPE on macOS
even if a linked library changes the process signal handler. A session that
fails to open or reports invalid image geometry fails before the response body
starts; an empty or incomplete transfer is not counted as a completed image.
If failure occurs after the streaming HTTP response has begun, the job status
and local logs indicate the failure (HTTP cannot change a status already sent).

Validate this on hardware by first getting an Overview, cancelling a second
Overview during transfer, and then verifying a fresh Overview and lossless PNG
scan. A successful compile alone does not verify the scan or the feeder.

### Hardware checks for this revision

With an MB5060 over Wi-Fi and Image Capture on an Apple-silicon MacBook Air:

- A scanner-side session refusal returned HTTP 503; the job reported Aborted
  with zero images instead of returning an empty success.
- After powering the printer off and on at its front panel, a 300 dpi crop
  returned a real PNG, and a full-bed Overview displayed the originals.
- Cancelling an in-progress Overview reported zero images. The next Overview
  completed without restarting the helper or the printer, and the helper
  returned to Idle. Image Capture can send DELETE to clean up a job after it
  has already read the image; the job may then say Canceled with one image.

These checks cover this flatbed workflow. The ADF and the MacBook Neo were
not retested for this revision. This is the AirScan bridge, not Canon's
proprietary ICA driver or a way to reboot the printer remotely.

### Quick verification without saving a scan

- `python3 tools/scan-check.py --status` reads the local bridge status without
  moving the scan head. **Idle is not proof that a physical scan will work.**
- `python3 tools/scan-check.py` performs one small 300 dpi corner scan and
  verifies the PNG pixels, dimensions, and checksums in memory. It saves no
  image, does not open Photos, and cancels only its own job for cleanup. Run
  it only when nobody else is using the scanner.
- `python3 tools/scan-check.py --dpi 1200` checks the BJNP bridge at its
  native flatbed maximum. It verifies the returned PNG pixels, approximate
  crop dimensions and the embedded resolution on both axes. This is not a
  full-bed scan and does not test the 600 dpi WSD fallback.
- `python3 -m unittest discover -s tests` tests the image checker without
  requiring a scanner.
- `bash tools/check-build.sh ./airsaned` also runs at the end of the source
  build. It checks the architecture, system-only linkage, and absence of
  runtime imports that broke compatibility in earlier builds. It is not a
  substitute for testing on another macOS version.

If the Mac can see the printer but the scan check reports that the device
was unavailable, there may be a printer-side session problem. A host-side
restart alone did not resolve one reproduced instance; restarting the
printer with its own power button did. In a later MB5060 test after a physical
restart, the installed BJNP bridge returned a complete 236 × 236 PNG with
1200 dpi metadata. Cancelling one active 1200 dpi job returned no image bytes,
and the next 1200 dpi crop succeeded without another restart. This single
test does not establish that the intermittent session refusal is fixed.
This tool does not power-cycle the printer.

### Diagnosing and timing optical scans

* `python3 tools/scan-diagnose.py` reads local status and recent macOS
  diagnostic codes without moving the scanner. `--json` gives the same
  information to other local tools. Image Capture may still show Apple's
  generic error; the diagnostic command reports the actual recorded stage
  (no reply, refused session, grant followed by TCP failure, or cancellation).
  Logs contain fixed reason codes, not scan contents or device addresses.
* `python3 tools/scan-check.py --dpi 1200 --timing-json --benchmark-write`
  times a tiny native-resolution crop and, if requested, the local temporary
  file write. Add `--photo-4x6` for a standard photo-sized region; it can take
  several minutes. The command
  leaves no scan file behind. Scanner motion, Wi-Fi and encoding overlap;
  the reported intervals are client observations, not separate hardware
  clocks. The temporary write does not include Image Capture export.

On one physical MB5060 over Wi-Fi, a nominal 4×6 inch, optical 1200 dpi
RGB PNG took 5m 24s: 14.2s before the first image byte and 309.4s for the
rest of the scan/transfer/encoding pipeline. Verifying the PNG took 0.22s;
writing and syncing the resulting 44.6 MB file took 0.02s. The bridge
spent most of a sampled interval waiting for Canon scan data. This is
one setup, not a benchmark of maximum Wi-Fi bandwidth or a split between
motor and Wi-Fi. Newer builds additionally report the durations of opening
SANE, starting the scan and waiting for its first image row.

### Offline BJNP checks

Run `python3 tests/check_bjnp_patch.py sane.tar.gz` against the unmodified SANE
1.4.0 archive. It applies the patch in a temporary directory and checks the
three milliseconds-to-`timeval` conversions, interrupted-wait handling, and
reset of the local session ID after the finish request. No printer is contacted.
The timing fix matters for non-whole-second values; it does not change the
default 10-second timeout or prove why a physical scanner sometimes refuses a
session.

Run `python3 tests/check_bjnp_connect.py sane.tar.gz` to check the bounded
TCP handshake using loopback and deterministic timeout/refusal cases.
This timeout applies only **after** the printer grants a BJNP session; it
does not bypass a printer that returns session ID zero.

### Offline eSCL cancellation check

`bash tests/build_check_escl_backend.sh` uses the same source archives as
the regular build, but compiles SANE's test backend instead of Canon's.
It binds only a spare loopback port and does not contact a printer or
announce a Bonjour service. It cancels a job after SANE has primed a row,
but before the encoder writes, and checks for HTTP 409 with no bytes and
a successful next scan. The same check disconnects a test client both
before and after HTTP response headers and verifies the same daemon
can deliver a new scan. The production bridge does not add that test
delay. On the physical MB5060, a 1200 dpi cancellation during startup
returned 409 with no image, showed Canceled (0 images), and the next 1200 dpi
PNG verified without restarting the printer. That test used a temporary
AirScan instance, not a macOS Image Capture button click.

Once actual image bytes have been sent, HTTP cannot replace the
status of that response; a later cancel may still interrupt its body.

Image Capture also sends DELETE after downloading a scan. This cleanup
does not turn a Completed or Aborted job into Canceled; the device still
reports the actual final state and image count. If the backend errors in the
first read while an explicit cancellation is already pending, the job
is recorded as Canceled rather than Aborted. The same rule applies when
a client disconnects and then cancels while that job is still active.

### Alternate Wi-Fi path: WS-Scan (WSD)

If a WSD job request or its cancellation cannot be confirmed, the bridge
checks the scanner's own WSD status before allowing another scan. If
the scanner is busy or unreachable it waits instead of stacking requests.
The recovery check was exercised with a live MB5060 status reply and a
decoded 600 dpi crop; ambiguous replies were simulated offline.

The physical MB5060 advertises a separate WSD scanner service. On one tested
printer, WSD continued to work while Image Capture's Canon driver and the
BJNP backend could not start a scan. [Canon documents WSD scan in the MB5000
LAN settings](https://ij.manual.canon/ij/webmanual/Manual/M/MB5000%20series/EN/UG/ug_changing_settings0300.html).

```sh
# Read scanner state without moving the scan head.
python3 tools/wsd_scan.py 'http://PRINTER_IPV4/wsd/scanservice.cgi'
# Explicitly request a small flatbed scan, only when no one else is scanning.
python3 tools/wsd_scan.py 'http://PRINTER_IPV4/wsd/scanservice.cgi' --scan --dpi 300
```

Use the WSD scanner-service URL advertised by your own device, not its
discovery metadata URL. The check verifies a returned JPEG decodes and removes
its temporary files. It cancels only the job it requested if retrieval fails.

Physical checks returned real JPEGs at 150, 300 and 600 dpi. This does not
prove WSD fixes BJNP or that it can provide 1200 dpi or lossless originals.
The command-line check is separate from the Image Capture bridge.

#### Optional WSD adapter for Image Capture on macOS

Run the Python 3 adapter in the foreground, using your own advertised WSD
scanner-service URL:

```sh
python3 tools/escl_wsd.py 'http://PRINTER_IPV4/wsd/scanservice.cgi' --bonjour
```

In Image Capture, choose **Canon MB5000 WSD** under **Shared**. Its eSCL
listener binds to loopback and Bonjour registration is local to that Mac.
There is no automatic device search or remote administration. For an
endpoint-only check, omit `--bonjour`. Stop with Control-C when the scanner
is idle. The standard AirScan/BJNP bridge uses a different port and can be
kept installed, but only one path should scan at a time.

This fallback is single-image, RGB, flatbed-only and relays the scanner's
JPEG at 150, 300 or 600 dpi. Setting a lossless output format in Image
Capture does not turn the JPEG source into a lossless acquisition. Keep the
original path or use USB for higher-resolution/lossless work.

On the MB5060 and MacBook Air, Image Capture displayed a real full-bed
Overview using WSD. In a separate eSCL test, deleting an in-flight preview
returned 204, the printer released it with zero images, and the next WSD
scan returned a decodable JPEG without restarting the printer. This does
not imply every hardware failure is fixed; the previous BJNP connection
still sometimes refuses new jobs. Tests under `tests/` exercise the local
adapter without a physical scanner.
