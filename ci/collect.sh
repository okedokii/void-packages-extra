#!/bin/bash
set -euo pipefail

output=/out
mkdir -p "$output"
cd /build/void-packages
export XBPS_TARGET_ARCH="$ARCH"
# build-packages.sh explicitly skips declared architecture restrictions.
# Export all packages actually produced, including dependency packages
# and subpackages, without assuming any particular package names.
for repo in hostdir/binpkgs hostdir/binpkgs/nonfree hostdir/binpkgs/bootstrap; do
    for file in "$repo"/*."$ARCH".xbps "$repo"/*.noarch.xbps; do
        [[ -f "$file" ]] || continue
        cp "$file" "$output/"
    done
done
cd "$output"
shopt -s nullglob
packages=( *.xbps )
if (( ${#packages[@]} )); then
    sha256sum "${packages[@]}" > SHA256SUMS
    chmod a+r "${packages[@]}" SHA256SUMS
else
    test ! -s /tmp/templates
    printf 'No supported packages for %s.\n' "$ARCH" > build-status.txt
fi
