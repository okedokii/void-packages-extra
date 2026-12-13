#!/bin/bash
set -euo pipefail

overlay=$PWD
revision=$(cat "$overlay/ci/void-packages-revision")
mkdir -p /build
chown builder:builder /build
cd /build
sudo -u builder git init void-packages
cd void-packages
sudo -u builder git remote add origin https://github.com/void-linux/void-packages.git
sudo -u builder git fetch --depth=1 origin "$revision"
sudo -u builder git checkout --detach FETCH_HEAD
test "$(sudo -u builder git rev-parse HEAD)" = "$revision"

# Include the entire overlay so packages can depend on one another.
# Do not silently overwrite an existing upstream package.
for entry in "$overlay"/srcpkgs/*; do
    [[ -e "$entry" || -L "$entry" ]] || continue
    name=${entry##*/}
    if [[ -e "srcpkgs/$name" || -L "srcpkgs/$name" ]]; then
        echo "Overlay conflicts with upstream: $name" >&2
        exit 1
    fi
    if [[ -L "$entry" ]]; then
        target=$(readlink "$entry")
        [[ "$target" =~ ^[a-zA-Z0-9][a-zA-Z0-9+_.-]*$ ]]
        [[ -f "$overlay/srcpkgs/$target/template" ]]
    else
        test -f "$entry/template"
    fi
    cp -a "$entry" srcpkgs/
    chown -hR builder:builder "srcpkgs/$name"
done

# Upstream changed_templates.sh needs a full void-packages Git history.
# Feed the equivalent package list from the overlay's own Git history.
printf '%s\n' "$PACKAGES" | jq -er '.[]' > /tmp/templates
while read -r name; do
    [[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9+_.-]*$ ]]
    test -f "srcpkgs/$name/template"
done < /tmp/templates
test -s /tmp/templates
