#!/bin/bash
set -euo pipefail

overlay=$PWD
mkdir -p "$overlay/artifacts"
cd /build/void-packages
export XBPS_TARGET_ARCH="$ARCH"
# Upstream build.sh skips templates excluded by archs, nocross or broken.
# Export all packages actually produced, including dependency packages
# and subpackages, without assuming any particular package names.
for repo in hostdir/binpkgs hostdir/binpkgs/nonfree hostdir/binpkgs/bootstrap; do
    for file in "$repo"/*."$ARCH".xbps "$repo"/*.noarch.xbps; do
        [[ -f "$file" ]] || continue
        cp "$file" "$overlay/artifacts/"
    done
done
cd "$overlay/artifacts"
shopt -s nullglob
packages=( *.xbps )
if (( ${#packages[@]} )); then
    sha256sum "${packages[@]}" > SHA256SUMS
    chmod a+r "${packages[@]}" SHA256SUMS
else
    printf 'No packages produced for %s (see upstream build log for skips).\n' "$ARCH" > build-status.txt
fi
