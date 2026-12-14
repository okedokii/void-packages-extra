#!/bin/bash
set -euo pipefail

mkdir -p .cache
archive="$PWD/.cache/void-packages.tar.gz"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

git init "$work/void-packages" >&2
git -C "$work/void-packages" remote add origin https://github.com/void-linux/void-packages.git
git -C "$work/void-packages" fetch --depth=1 origin refs/heads/master >&2
revision=$(git -C "$work/void-packages" rev-parse FETCH_HEAD)
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
git -C "$work/void-packages" checkout --detach "$revision" >&2
test "$(git -C "$work/void-packages" rev-parse HEAD)" = "$revision"
test -z "$(git -C "$work/void-packages" status --porcelain --untracked-files=all)"

# Preserve Git metadata, symlinks and executable modes.
tar -czf "$work/void-packages.tar.gz" -C "$work" void-packages
mv "$work/void-packages.tar.gz" "$archive"
printf '%s\n' "$revision"
