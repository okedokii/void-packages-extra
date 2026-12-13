#!/bin/bash
set -euo pipefail

host="${1:?host required}"
arch="${2:?target required}"
test_mode="${3:?test mode required}"
templates="${4:-/tmp/templates}"
[[ "$test_mode" == 0 || "$test_mode" == 1 ]]
args=()
if [[ "$host" != "$arch" ]]; then args+=(-a "$arch"); fi
if [[ "$test_mode" == 1 ]]; then args+=(-Q); fi

# xbps-src show evaluates the template in the correct target environment.
# Only declared restrictions justify a skip. Do not treat exit code 2 as
# universally harmless: xbps-src also uses it for unexpected failures.
eligible() {
    local meta="$1" pattern negative= matched= declared=0
    if grep -q '^broken:[[:space:]]*[^[:space:]]' <<< "$meta"; then return 1; fi
    if [[ "$host" != "$arch" ]] &&
       grep -q '^nocross:[[:space:]]*[^[:space:]]' <<< "$meta"; then return 1; fi
    # Match the ordered pattern semantics in upstream check_pkg_arch().
    while IFS= read -r pattern; do
        declared=1
        negative=
        if [[ "$pattern" == '~'* ]]; then negative=1; pattern="${pattern#\~}"; fi
        if [[ "$arch" == $pattern ]]; then matched=1; break; fi
    done < <(awk '$1 == "archs:" {print $2}' <<< "$meta")
    if (( declared )) && { [[ -n "$negative" && -n "$matched" ]] ||
                         [[ -z "$negative" && -z "$matched" ]]; }; then
        return 1
    fi
    return 0
}

value() {
    awk -v key="$1:" '$1 == key {print $2}' <<< "$2"
}

# Read metadata for all requested source packages before dependency sorting.
declare -A expected=()
selected=()
while IFS= read -r pkg; do
    [[ "$pkg" =~ ^[a-zA-Z0-9][a-zA-Z0-9+_.-]*$ ]]
    meta=$(./xbps-src -L "${args[@]}" -p broken,nocross show "$pkg")
    [[ "$(value pkgname "$meta")" == "$pkg" ]]
    version=$(value version "$meta")
    revision=$(value revision "$meta")
    [[ "$version" =~ ^[a-zA-Z0-9][a-zA-Z0-9.+~-]*$ && "$revision" =~ ^[0-9]+$ ]]
    if ! eligible "$meta"; then
        printf 'Skipping %s for %s (declared template restriction)\n' "$pkg" "$arch"
        continue
    fi
    selected+=("$pkg")
    expected["$pkg"]="$pkg-$version"_"$revision"
    while IFS= read -r subpkg; do
        [[ "$subpkg" =~ ^[a-zA-Z0-9][a-zA-Z0-9+_.-]*$ ]]
        expected["$pkg"]+=" $subpkg-$version"_"$revision"
    done < <(value subpackages "$meta")
done < "$templates"

# Keep the list for upstream show_files.sh aligned with actual builds.
if (( ! ${#selected[@]} )); then
    : > "$templates"
    echo "No supported packages for $arch."
    exit 0
fi
printf '%s\n' "${selected[@]}" > "$templates"

# Same sort and strict build flags as common/travis/build.sh, but enforce
# every exit status and verify the resulting local package files.
ordered=$(./xbps-src "${args[@]}" sort-dependencies "${selected[@]}")
diff -u <(printf '%s\n' "${selected[@]}" | sort) \
    <(printf '%s\n' "$ordered" | sort)
while IFS= read -r pkg; do
    ./xbps-src -j"$(nproc)" -s "${args[@]}" pkg "$pkg"
    for pkgver in ${expected[$pkg]}; do
        found=0
        for repo in hostdir/binpkgs hostdir/binpkgs/nonfree hostdir/binpkgs/bootstrap; do
            for suffix in "$arch" noarch; do
                if [[ -s "$repo/$pkgver.$suffix.xbps" ]]; then found=1; fi
            done
        done
        if (( ! found )); then
            echo "Missing expected package: $pkgver ($arch)" >&2
            exit 1
        fi
    done
done <<< "$ordered"
