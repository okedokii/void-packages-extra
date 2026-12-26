#!/bin/bash
set -euo pipefail

host="${1:?host required}"
arch="${2:?target required}"
test_mode="${3:?test mode required}"
templates="${4:-/tmp/templates}"
publication="${5:-}"
if [[ -n "$publication" ]]; then
    [[ "$arch" == x86_64 ]]
    : > "$publication"
fi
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
declare -A expected=() restricted_sources=()
properties=broken,nocross
if [[ -n "$publication" ]]; then properties+=,restricted; fi
selected=()
while IFS= read -r pkg; do
    [[ "$pkg" =~ ^[a-zA-Z0-9][a-zA-Z0-9+_.-]*$ ]]
    meta=$(./xbps-src -L "${args[@]}" -p "$properties" show "$pkg")
    [[ "$(value pkgname "$meta")" == "$pkg" ]]
    version=$(value version "$meta")
    revision=$(value revision "$meta")
    [[ "$version" =~ ^[a-zA-Z0-9][a-zA-Z0-9.+~-]*$ && "$revision" =~ ^[0-9]+$ ]]
    if ! eligible "$meta"; then
        printf 'Skipping %s for %s (declared template restriction)\n' "$pkg" "$arch"
        if [[ -n "$publication" ]]; then
            printf '%s\tunsupported\t-\t-\n' "$pkg" >> "$publication"
        fi
        continue
    fi
    selected+=("$pkg")
    expected["$pkg"]="$pkg-$version"_"$revision"
    if [[ -n "$publication" ]]; then
        state=built
        if [[ -n "$(value restricted "$meta")" ]]; then
            restricted_sources["$pkg"]=1
            state=restricted
        fi
        printf '%s\t%s\t-\t-\n' "$pkg" "$state" >> "$publication"
    fi
    while IFS= read -r subpkg; do
        [[ "$subpkg" =~ ^[a-zA-Z0-9][a-zA-Z0-9+_.-]*$ ]]
        expected["$pkg"]+=" $subpkg-$version"_"$revision"
    done < <(value subpackages "$meta")
done < "$templates"

# Keep the list of eligible packages for artifact collection.
if (( ! ${#selected[@]} )); then
    : > "$templates"
    echo "No supported packages for $arch."
    exit 0
fi
printf '%s\n' "${selected[@]}" > "$templates"

# Build selected overlay packages in dependency order using standard
# xbps-src dependency resolution.
ordered=$(./xbps-src "${args[@]}" sort-dependencies "${selected[@]}")
diff -u <(printf '%s\n' "${selected[@]}" | sort) \
    <(printf '%s\n' "$ordered" | sort)
while IFS= read -r pkg; do
    if ./xbps-src -j"$(nproc)" -s "${args[@]}" pkg "$pkg"; then
        printf 'Build completed: %s (%s)\n' "$pkg" "$arch"
    else
        status=$?
        printf 'Package build or cleanup failed: %s (%s), exit %s\n' \
            "$pkg" "$arch" "$status" >&2
        exit "$status"
    fi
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
        if [[ -z "$publication" || -n "${restricted_sources[$pkg]:-}" ]]; then
            continue
        fi
        # restricted is a source-template property in xbps-src, not a
        # subpackage variable. Use the already evaluated source metadata.
        # Only selected overlay packages, never dependencies or bootstrap.
        candidate=
        for repo in hostdir/binpkgs hostdir/binpkgs/nonfree; do
            for suffix in "$arch" noarch; do
                file="$repo/$pkgver.$suffix.xbps"
                [[ -s "$file" ]] || continue
                if [[ -n "$candidate" ]]; then
                    printf 'Ambiguous publication package: %s and %s\n' \
                        "$candidate" "$file" >&2
                    exit 1
                fi
                candidate="$file"
            done
        done
        if [[ -z "$candidate" ]]; then
            printf 'No publishable repository file for %s (%s)\n' \
                "$pkgver" "$arch" >&2
            exit 1
        fi
        if ! digest=$(sha256sum "$candidate"); then
            printf 'Could not hash publication file: %s\n' "$candidate" >&2
            exit 1
        fi
        printf '%s\tpackage\t%s\t%s\n' "$pkg" "${candidate##*/}" \
            "${digest%% *}" >> "$publication"
        printf 'Publication candidate: %s\n' "${candidate##*/}"
    done
done <<< "$ordered"
