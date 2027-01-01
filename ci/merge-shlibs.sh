#!/bin/bash
set -euo pipefail

map=${1:?upstream shlibs file required}
srcpkgs=${2:?overlay srcpkgs directory required}
fragments=()
for f in "$srcpkgs"/*/shlibs; do
    [[ -L "${f%/*}" ]] && continue
    [[ -e "$f" || -L "$f" ]] || continue
    if [[ ! -f "$f" || -L "$f" ]]; then
        echo "Invalid overlay shlibs fragment: $f" >&2
        exit 1
    fi
    fragments+=("$f")
done
(( ${#fragments[@]} )) || exit 0

tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
# Reject collisions with upstream or another package; never override mappings.
awk '
    FILENAME == ARGV[1] {
        if (NF && $1 !~ /^#/) seen[$1] = 1
        next
    }
    !NF || $1 ~ /^#/ { next }
    NF != 2 || $1 !~ /^[A-Za-z0-9_+.-]+\.so(\.[A-Za-z0-9_+.-]+)*$/ ||
        $2 !~ /^[A-Za-z0-9_+.-]+-[0-9][A-Za-z0-9_+.-]*_[0-9]+$/ {
        print "Invalid overlay shlibs entry: " FILENAME ":" FNR > "/dev/stderr"
        exit 1
    }
    seen[$1]++ {
        print "Overlay SONAME conflicts: " $1 > "/dev/stderr"
        exit 1
    }
    { print $1, $2 }
' "$map" "${fragments[@]}" > "$tmp"
if [[ -s "$tmp" ]]; then
    printf '\n' >> "$map"
    cat "$tmp" >> "$map"
fi
