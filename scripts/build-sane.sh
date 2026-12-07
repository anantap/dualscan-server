#!/bin/bash
# Builds the SANE driver for the Dimage Scan Dual IV into a prefix (default /opt/dualscan/sane):
# libsane.so plus only the avision backend (loaded through dll.conf), against the system libusb.
# The Dual IV is in SANE master (November 2026), not in a release yet, so this builds a pinned commit.
# Skips the build when the prefix already holds this commit and these patches.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PREFIX="${1:-/opt/dualscan/sane}"
WORK="${WORK:-/var/tmp/dualscan-sane-build}"

SANE_COMMIT=7bf6abe2bd1b1cb916aa87b6a377a7ee70313eb3
PATCHES=("$HERE"/sane-patches/*.patch)
STAMP="$SANE_COMMIT $(cat "${PATCHES[@]}" | sha1sum | cut -c1-12)"

if [ "$(cat "$PREFIX/.commit" 2>/dev/null)" = "$STAMP" ] && [ -f "$PREFIX/lib/libsane.so.1" ]; then
  echo "SANE $SANE_COMMIT is already built in $PREFIX."
  exit 0
fi

rm -rf "$WORK"
git init -q "$WORK"
git -C "$WORK" remote add origin https://gitlab.com/sane-project/backends.git
git -C "$WORK" fetch -q --depth 1 origin "$SANE_COMMIT"
git -C "$WORK" checkout -q FETCH_HEAD
for p in "${PATCHES[@]}"; do git -C "$WORK" apply "$p"; done

cd "$WORK"
# A shallow checkout has no tags to take the version from.
echo "1.4.0.352-7bf6" > .tarball-version
./autogen.sh >/dev/null 2>&1
# Newer GCC turns some of SANE's pointer casts into errors.
./configure --prefix="$PREFIX" BACKENDS="avision" \
  CFLAGS="-O2 -Wno-error=incompatible-pointer-types -Wno-incompatible-pointer-types" \
  --enable-shared --disable-static \
  --with-usb --without-snmp --without-avahi --without-libcurl --without-poppler-glib \
  --without-usb-record-replay --without-gphoto2 --without-v4l --without-systemd \
  --without-libjpeg --without-libtiff --without-libpng \
  --disable-locking --disable-nls >/dev/null
make -j"$(nproc)" >/dev/null
rm -rf "$PREFIX"
make install >/dev/null
# Only avision; the Dual IV keeps its own firmware.
printf 'avision\n' > "$PREFIX/etc/sane.d/dll.conf"
echo "$STAMP" > "$PREFIX/.commit"
rm -rf "$WORK"
echo "Built SANE $STAMP into $PREFIX"
