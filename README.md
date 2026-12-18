# Canon MB5000 AirScan compatibility (source candidate)

Local Image Capture helper for a Canon MAXIFY MB5060. The helper listens on loopback only and publishes only to the local Mac. Use the scanner's IPv4 address in your own configuration; none is included.

## Verified on hardware

- Official Canon ICA 5.0.0 could scan to USB on an Apple-silicon Mac running macOS 26.7.1. The official Wi-Fi path returned no file in controlled retries on both 26.7.1 and 27.2.1, despite discovery working. A separate native GUI run on 27.2.1 succeeded. This does not identify the cause inside Canon's proprietary driver.
- The original helper loaded on 27.2.1, but crashed on 26.7.1 in libusb's event initialization. Its binary imported `pipe2`; the symbol exists on 27.2.1 and is absent on 26.7.1, where the faulting address was zero.
- Rebuilding libusb with the portable `pipe` fallback fixed the crash. The helper also spent time resolving its own hostname unnecessarily; use the fixed loopback hostname for publishing. Supplying the scanner's reachable IPv4 address avoided a separate discovery timeout. The resulting helper saved a decodable 300 dpi crop from the physical scanner through Apple's Image Capture framework.
- This is the **preset-resolution** configuration. Experimental custom-DPI advertisements did not work reliably in Image Capture and are not included. Above 1200 dpi, the flatbed helper interpolates; it does not recover additional optical detail.

## Build inputs

The build recipes expect the following unmodified upstream archives next to the scripts (rename as indicated): AirSane 0.4.16 (`airsane.tar.gz`), sane-backends 1.4.0 (`sane.tar.gz`), libusb 1.0.30 (`libusb.tar.bz2`), IJG JPEG 10 (`jpeg.tar.gz`), and libpng 1.6.59 (`png.tar.xz`). Use the official upstream downloads. No Canon binaries, scan images, machine logs or private configuration are provided.

With Apple Command Line Tools and Python 3, run `bash compile.sh` from a fresh directory. The tested binary was assembled by relinking the patched AirSane objects with the portable libusb static library; the repaired build recipe now compiles from a fresh directory on Apple silicon. The resulting binary declares macOS 11.0 as its deployment target and has no pipe2 or eventfd imports; this is not a tested promise of support on macOS 11. The first test with an isolated configuration did not discover the scanner. A repeat on the same Mac with the known-working SANE configuration did: the candidate reported Idle and a 150 dpi Photo scan ticket with no explicit ColorMode returned a decodable three-channel RGB image. The candidate remained loopback-only and returned HTTP 400 for a request with a disallowed Host. This retest did not replace the installed application or exercise the native Image Capture UI, ADF, or high-DPI interpolation. This recipe does not yet generate the signed app or LaunchAgent used in the working installation.

Point `SANE_CONFIG_DIR` to a directory with a `pixma.conf` declaring `auto_detection=no` and `bjnp://YOUR_SCANNER_IPV4:8612`. Run the helper with the defaults in the build recipe (loopback only). Grant local network access to the helper if macOS asks. Compare with the original upstream licenses before redistributing binaries.
