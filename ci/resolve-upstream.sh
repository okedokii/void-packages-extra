#!/bin/bash
set -euo pipefail

revision=$(git ls-remote --exit-code https://github.com/void-linux/void-packages.git refs/heads/master | cut -f1)
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
printf '%s\n' "$revision"
