#!/bin/sh
set -eu
name="${1:?package required}"
case "$name" in
  handy) ;;
  *) echo "Unsupported package: $name" >&2; exit 1 ;;
esac
xbps-install -Suy xbps
xbps-install -uy
xbps-install -y git sudo bash curl
useradd -m -G xbuilder builder
mkdir -p /build
chown builder:builder /build
cd /build
sudo -u builder git init void-packages
cd void-packages
revision=$(cat /overlay/ci/void-packages-revision)
sudo -u builder git remote add origin https://github.com/void-linux/void-packages.git
sudo -u builder git fetch --depth=1 origin "$revision"
sudo -u builder git checkout --detach FETCH_HEAD
test "$(git -c safe.directory="$PWD" rev-parse HEAD)" = "$revision"
test ! -e "srcpkgs/$name"
cp -a "/overlay/srcpkgs/$name" srcpkgs/

# Initial checksum discovery: only the pinned commit archive is permitted.
# Never use this for a published package. Remove this block after pinning SHA256.
template="srcpkgs/$name/template"
if grep -qx 'checksum=BOOTSTRAP_CHECKSUM' "$template"; then
    commit=a822741f9c697b6f6a00c557e4817bf59ae70867
    test "$name" = handy
    test "$(git ls-remote https://github.com/cjpais/Handy.git refs/tags/v0.10.2 | cut -f1)" = "$commit"
    curl --fail --location --retry 3 "https://github.com/cjpais/Handy/archive/$commit.tar.gz" -o /tmp/handy-source.tar.gz
    digest=$(sha256sum /tmp/handy-source.tar.gz | cut -d ' ' -f1)
    printf '%s\n' "$digest" | tee /out/handy-source-sha256.txt
    sed -i "s/^checksum=BOOTSTRAP_CHECKSUM$/checksum=$digest/" "$template"
fi
chown -hR builder:builder "srcpkgs/$name"
printf '%s\n' XBPS_CHROOT_CMD=uchroot XBPS_MAKEJOBS=2 > etc/conf
chown builder:builder etc/conf
sudo -u builder ./xbps-src binary-bootstrap
sudo -u builder ./xbps-src pkg "$name"
repo="$PWD/hostdir/binpkgs"
pkgver=$(xbps-query --repository="$repo" -R -p pkgver "$name")
file="$pkgver.x86_64.xbps"
test -s "$repo/$file"
xbps-query --repository="$repo" -R -f "$name" > /tmp/package-files
cat /tmp/package-files
/bin/sh "/overlay/ci/check-$name.sh" /tmp/package-files
cp "$repo/$file" /out/
cd /out
sha256sum ./*.xbps > SHA256SUMS
chmod a+r ./*.xbps SHA256SUMS
