#!/bin/sh
set -eu

mode="${1:?lint or build required}"
case "$mode" in lint|build) ;; *) exit 1 ;; esac

# Same mirror and bootstrap procedure as the official Void workflow.
mkdir -p /etc/xbps.d
cp /usr/share/xbps.d/*-repository-*.conf /etc/xbps.d/
sed -i 's|repo-default|repo-ci|g' /etc/xbps.d/*-repository-*.conf
xbps-install -Syu xbps
xbps-install -yu
xbps-install -y sudo bash grep curl git xtools jq
useradd -m -G xbuilder builder

bash /overlay/ci/prepare.sh
cd /build/void-packages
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
if [ -s /tmp/templates ]; then
    sudo -Eu builder common/travis/show_files.sh "$BOOTSTRAP" "$ARCH"
fi
bash /overlay/ci/collect.sh
