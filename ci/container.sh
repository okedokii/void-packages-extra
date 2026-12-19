#!/bin/sh
set -eu

mode="${1:?lint, build or maintenance required}"
case "$mode" in lint|build|maintenance) ;; *) exit 1 ;; esac

# For maintenance stdout is reserved for the bounded JSON result.
if [ "$mode" = maintenance ]; then
    exec 3>&1 1>&2
fi

# Same mirror and bootstrap procedure as the official Void workflow.
mkdir -p /etc/xbps.d
cp /usr/share/xbps.d/*-repository-*.conf /etc/xbps.d/
sed -i 's|repo-default|repo-ci|g' /etc/xbps.d/*-repository-*.conf
xbps-install -Syu xbps
xbps-install -yu
xbps-install -y sudo bash grep curl git xtools jq
if [ "$mode" = maintenance ]; then
    xbps-install -y python3
fi
useradd -m -G xbuilder builder

bash /overlay/ci/prepare.sh
cd /build/void-packages
if [ "$mode" = maintenance ]; then
    # Update checks need no bootstrap. Checksum bootstraps only for fetch.
    # PR shell code runs only as builder, never with sudo/root.
    exec sudo -u builder env NO_COLOR=1 REQUEST="$REQUEST" \
        python3 /overlay/ci/maintenance.py compute >&3 3>&-
fi
if [ "$mode" = lint ]; then
    export LICENSE_LIST="$PWD/common/travis/license.lst"
    status=0
    while read -r pkg; do
        sudo -Eu builder xlint "srcpkgs/$pkg/template" || status=1
    done < /tmp/templates
    exit "$status"
fi

sudo -Eu builder common/travis/set_mirror.sh
sudo -Eu builder common/travis/prepare.sh
sudo -Eu builder bash /overlay/ci/build-packages.sh "$BOOTSTRAP" "$ARCH" "$TEST"
bash /overlay/ci/collect.sh
