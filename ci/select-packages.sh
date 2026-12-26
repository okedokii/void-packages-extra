#!/bin/bash
set -euo pipefail

base=${1:-}
all=0
if [[ -z "$base" || "$base" =~ ^0+$ ]]; then
    all=1
fi

if (( ! all )); then
    # Compare against the actual base tree, including files/ and patches/.
    changes=$(mktemp)
    trap 'rm -f "$changes"' EXIT
    git diff --name-only --no-renames -z "$base" HEAD > "$changes"
    while IFS= read -r -d '' path; do
        case "$path" in
            # These paths do not change package build or packaging logic.
            # Check build still runs Validate infrastructure and Verify build.
            # Selection logic is covered by infrastructure tests; unknown
            # paths or changes to shared build logic select all packages.
            .github/workflows/maintenance.yml|.github/workflows/update-readme.yml|\
            ci/auto_update.py|ci/auto_update_write.py|ci/maintenance.py|\
            ci/update-readme.py|ci/tests/test_maintenance.py|\
            ci/tests/test_auto_update_write.py|ci/tests/test_update_readme.py|\
            ci/tests/fixtures/auto-update/*|\
            .github/workflows/publish-fixture.yml|ci/publish-fixture.py|\
            .github/workflows/publish.yml|ci/publish.py|ci/tests/test_publish.py|\
            ci/select-packages.sh|ci/tests/test_infrastructure.py) ;;
            .github/workflows/*|ci/*) all=1 ;;
        esac
    done < "$changes"
fi

if (( all )); then
    for template in srcpkgs/*/template; do
        [[ -f "$template" && ! -L "${template%/template}" ]] || continue
        name=${template#srcpkgs/}
        printf '%s\n' "${name%/template}"
    done | sort -u
else
    while IFS= read -r -d '' path; do
        case "$path" in
            srcpkgs/*)
                name=${path#srcpkgs/}
                name=${name%%/*}
                if [[ -L "srcpkgs/$name" ]]; then
                    name=$(readlink "srcpkgs/$name")
                fi
                [[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9+_.-]*$ ]] || continue
                [[ -f "srcpkgs/$name/template" ]] || continue
                printf '%s\n' "$name"
                ;;
        esac
    done < "$changes" | sort -u
fi
