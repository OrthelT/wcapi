#!/usr/bin/env bash
# Checks every deploy/*.service with systemd-analyze. Executables the units name are
# stubbed under a temporary root, so this runs on any machine (workstation or CI).
# Usage: verify-units.sh [deploy-dir]   (default: the directory this script is in)
# systemd-analyze exits 0 even for unknown keys and unparseable values, but prints a line
# for each, so any output counts as failure.
set -euo pipefail

deploy_dir="$(cd "${1:-$(dirname "${BASH_SOURCE[0]}")}" && pwd)"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT

units_dir="$root/etc/systemd/system"
mkdir -p "$units_dir"
cp "$deploy_dir"/*.service "$units_dir/"

# Older systemd (255, as on Ubuntu 24.04) looks up every unit under --root, so the standard
# targets the units depend on (sysinit.target, network-online.target, ...) must be there too.
for lib in /usr/lib/systemd/system /lib/systemd/system; do
    if [[ -d "$lib" ]]; then
        mkdir -p "$root$lib"
        cp "$lib"/*.target "$root$lib/" 2>/dev/null || true
    fi
done

stub() {
    mkdir -p "$root$(dirname "$1")"
    : >"$root$1"
    chmod 755 "$root$1"
}

# ExecStart=[-@+!]/abs/path ...  and  -exec /abs/path ...
while read -r path; do
    stub "$path"
done < <(
    {
        sed -n -E 's/^ExecStart=[-@+!:]*(\/[^[:space:]]+).*/\1/p' "$units_dir"/*.service
        grep -o -E -h -e '-exec /[^[:space:]]+' "$units_dir"/*.service | cut -d' ' -f2
    } | sort -u
)

units=()
for file in "$units_dir"/*.service; do
    units+=("$(basename "$file")")
done

status=0
output="$(systemd-analyze verify --root="$root" "${units[@]}" 2>&1)" || status=$?
if [[ -n "$output" ]]; then
    printf '%s\n' "$output" >&2
    [[ $status -ne 0 ]] || status=1
fi

# A JavaScript syntax error makes polkitd skip the rule file, refusing every admin action.
if command -v node >/dev/null 2>&1 && [[ -f "$deploy_dir/48-wcapi-admin.rules" ]]; then
    cp "$deploy_dir/48-wcapi-admin.rules" "$root/rules.js"
    node --check "$root/rules.js" || status=1
fi

exit "$status"
