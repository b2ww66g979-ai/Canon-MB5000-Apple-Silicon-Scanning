set -eu
cd "$(dirname "$0")"
base="$PWD"
prefix="$base/sane-local"
mkdir -p alternate
tar -xzf sane.tar.gz -C alternate
cd alternate/sane-backends-1.4.0
python3 "$base/patch.py"
export CPPFLAGS="-I$prefix/include" LDFLAGS="-L$prefix/lib"
export USB_CFLAGS="-I$prefix/include/libusb-1.0" USB_LIBS="-L$prefix/lib -lusb-1.0 -framework CoreFoundation -framework IOKit -framework Security"
export CFLAGS="-O2 -std=gnu17 -Wno-error=incompatible-function-pointer-types"
BACKENDS=pixma PRELOADABLE_BACKENDS=pixma ./configure --prefix="$prefix" --with-usb --disable-nls --disable-dynamic --disable-ipv6 --disable-dependency-tracking --enable-static --disable-shared > "$base/configure-usb.log" 2>&1
make -j6 SUBDIRS="include lib sanei backend frontend" > "$base/make-usb.log" 2>&1
