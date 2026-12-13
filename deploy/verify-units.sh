#!/usr/bin/env bash
# Checks every deploy/*.service with systemd-analyze. Executables the units name are
# stubbed under a temporary root, so this runs on any machine (workstation or CI).
set -euo pipefail

deploy_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT

units_dir="$root/etc/systemd/system"
mkdir -p "$units_dir"
cp "$deploy_dir"/*.service "$units_dir/"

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

systemd-analyze verify --root="$root" "${units[@]}"
