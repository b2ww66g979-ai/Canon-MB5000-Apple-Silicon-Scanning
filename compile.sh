#!/bin/bash
set -eu
export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-11.0}"

cd "$(dirname "$0")"
prefix="$PWD/sane-local"
for archive in jpeg.tar.gz libusb.tar.bz2 png.tar.xz airsane.tar.gz; do
 tar -xf "$archive"
done
for folder in jpeg-10 libusb-1.0.30 libpng-1.6.59; do
 (
 cd "$folder"
 if [ "$folder" = libusb-1.0.30 ]; then
   ac_cv_func_pipe2=no ac_cv_func_eventfd=no ./configure --prefix="$prefix" --disable-shared --enable-static
 else
   ./configure --prefix="$prefix" --disable-shared --enable-static
 fi
 make -j4
 make install
 )
done
bash rebuild.sh
python3 airbuild.py
bash tools/check-build.sh airsaned
