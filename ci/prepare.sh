#!/bin/bash
set -euo pipefail

overlay=$PWD
source_overlay="${OVERLAY_SOURCE:-$overlay/srcpkgs}"
revision="${UPSTREAM_REVISION:?upstream revision required}"
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
mkdir -p /build
chown builder:builder /build
cd /build
# The plan job supplies a pristine shallow checkout, never a build tree.
archive="$overlay/.cache/void-packages.tar.gz"
test -s "$archive"
test ! -e void-packages
sudo -u builder tar -xzf "$archive" -C /build
cd void-packages
test "$(sudo -u builder git rev-parse HEAD)" = "$revision"
test -z "$(sudo -u builder git status --porcelain --untracked-files=all)"

# Include the entire overlay so packages can depend on one another.
# Do not silently overwrite an existing upstream package.
for entry in "$source_overlay"/*; do
    [[ -e "$entry" || -L "$entry" ]] || continue
    name=${entry##*/}
    if [[ -e "srcpkgs/$name" || -L "srcpkgs/$name" ]]; then
        echo "Overlay conflicts with upstream: $name" >&2
        exit 1
    fi
    if [[ -L "$entry" ]]; then
        target=$(readlink "$entry")
        [[ "$target" =~ ^[a-zA-Z0-9][a-zA-Z0-9+_.-]*$ ]]
        [[ -f "$source_overlay/$target/template" ]]
    else
        test -f "$entry/template"
    fi
    cp -a "$entry" srcpkgs/
    chown -hR builder:builder "srcpkgs/$name"
done

# Register overlay SONAME mappings before building any dependent package.
bash "$overlay/ci/merge-shlibs.sh" common/shlibs "$source_overlay"

# Upstream changed_templates.sh needs a full void-packages Git history.
# Feed the equivalent package list from the overlay's own Git history.
printf '%s\n' "$PACKAGES" | jq -er '.[]' > /tmp/templates
while read -r name; do
    [[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9+_.-]*$ ]]
    test -f "srcpkgs/$name/template"
done < /tmp/templates
test -s /tmp/templates
chown builder:builder /tmp/templates
