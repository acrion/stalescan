#!/bin/sh
# Builds stalescan_VERSION_all.deb from a staging tree.
# Usage: packaging/debian/build-deb.sh VERSION [OUTDIR]
set -eu
umask 022

version=${1:?usage: build-deb.sh VERSION [OUTDIR]}
repo=$(cd "$(dirname "$0")/../.." && pwd)
outdir=${2:-$repo/dist}

actual=$(python3 "$repo/stalescan.py" --version)
if [ "$actual" != "stalescan $version" ]; then
    echo "build-deb.sh: stalescan.py reports \"$actual\", not version $version" >&2
    exit 1
fi

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
chmod 755 "$stage"
doc="$stage/usr/share/doc/stalescan"

install -Dm755 "$repo/stalescan.py" "$stage/usr/bin/stalescan"
sed -i '1s|^#!/usr/bin/env python3$|#!/usr/bin/python3|' "$stage/usr/bin/stalescan"
install -Dm644 "$repo/README.md" "$doc/README.md"
{
    printf 'Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n'
    printf 'Upstream-Name: stalescan\n'
    printf 'Source: https://github.com/acrion/stalescan\n\n'
    printf 'Files: *\n'
    printf 'Copyright: 2026 acrion innovations GmbH\n'
    printf 'License: Expat\n'
    sed -e 's/^[[:space:]]*$/./' -e 's/^/ /' "$repo/LICENSE"
} > "$doc/copyright"

mkdir -p "$stage/DEBIAN"
cat > "$stage/DEBIAN/control" <<EOF
Package: stalescan
Version: $version
Architecture: all
Maintainer: Stefan Zipproth <s.zipproth@acrion.ch>
Depends: python3 (>= 3.9)
Section: utils
Priority: optional
Homepage: https://github.com/acrion/stalescan
Installed-Size: $(du -sk --apparent-size "$stage/usr" | cut -f1)
Description: check whether a drive reads old data much more slowly than fresh data
 Some SSDs read data that has not been written for weeks or months many
 times more slowly than fresh data. stalescan reads the first few MiB of a
 sample of files on one filesystem with O_DIRECT, groups the read speeds by
 the age of the data and tells whether old data reads much more slowly. It
 names the drive and its firmware, runs without root and writes nothing.
EOF

mkdir -p "$outdir"
dpkg-deb -Zxz --root-owner-group --build "$stage" "$outdir/stalescan_${version}_all.deb"
