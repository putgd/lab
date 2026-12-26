#!/bin/bash
# Runs in a fresh container. Never execute anything supplied by the build.
set -euo pipefail
cd /dev-cache
[[ -f /input/seed.tar && ! -L /input/seed.tar ]]
size=$(stat -c %s /input/seed.tar)
(( size > 0 && size <= 2 * 1024**3 ))
exec 9< .
flock --exclusive 9
read -r blocks unit < <(stat -f -c '%a %S' .)
(( blocks * unit - size >= 60 * 1024**3 ))
tmp=$(mktemp .ubuntu26.04.XXXXXXXX)
trap 'if [[ -f $tmp ]]; then rm -- "$tmp"; fi' EXIT
cp --reflink=auto /input/seed.tar "$tmp"
chmod 0444 "$tmp"
sha256sum "$tmp"
mv -T "$tmp" ubuntu26.04.tar
