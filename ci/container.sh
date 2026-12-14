#!/bin/sh
set -eu

mode="${1:?lint or build required}"
case "$mode" in lint|build) ;; *) exit 1 ;; esac

container_ready=0
bootstrap_ready=0

cleanup_downloads() {
    if [ "$bootstrap_ready" = 1 ]; then
        sudo -Eu builder ./xbps-src clean-repocache ||
            echo "Warning: host XBPS cache cleanup failed" >&2
        if [ "$BOOTSTRAP" != "$ARCH" ] && [ -d "hostdir/repocache-$ARCH" ]; then
            sudo -Eu builder ./xbps-src -a "$ARCH" clean-repocache ||
                echo "Warning: target XBPS cache cleanup failed" >&2
        fi
    fi
    if [ "$container_ready" = 1 ]; then
        xbps-remove -c /var/cache/xbps -O ||
            echo "Warning: container XBPS cache cleanup failed" >&2
    fi
}
# Preserve the original build result, including on compilation failure.
trap 'status=$?; trap - EXIT; cleanup_downloads; exit "$status"' EXIT

# Same mirror and bootstrap procedure as the official Void workflow.
mkdir -p /etc/xbps.d
cp /usr/share/xbps.d/*-repository-*.conf /etc/xbps.d/
sed -i 's|repo-default|repo-ci|g' /etc/xbps.d/*-repository-*.conf
xbps-install -Syu xbps
container_ready=1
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

# Only download directories are restored/saved by the workflow. Keep the
# normal hostdir path and a fresh masterdir for the upstream chroot tools.
mkdir -p hostdir
chown -R builder:builder /download-cache
mount --bind /download-cache hostdir

sudo -Eu builder common/travis/set_mirror.sh
sudo -Eu builder common/travis/prepare.sh
bootstrap_ready=1
sudo -Eu builder bash /overlay/ci/build-packages.sh "$BOOTSTRAP" "$ARCH" "$TEST"
if [ -s /tmp/templates ]; then
    sudo -Eu builder common/travis/show_files.sh "$BOOTSTRAP" "$ARCH"
fi
bash /overlay/ci/collect.sh
