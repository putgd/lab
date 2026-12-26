#!/bin/bash
# Runs in a fresh container. Never execute anything supplied by the build.
set -euo pipefail
cd /dev-cache
[[ -f /input/seed.tar && ! -L /input/seed.tar ]]
size=$(stat -c %s /input/seed.tar)
(( size > 0 && size <= 2 * 1024**3 ))
exec 9< .
flock --exclusive --timeout 60 9
# A killed installer can leave one partial archive. Only reclaim our own
# staging name, under the directory lock, before checking free space.
tmp=.ubuntu26.04.tar.tmp
[[ ! -L $tmp && ! -L ubuntu26.04.tar ]]
if [[ -e $tmp ]]; then
  [[ -f $tmp ]]
  rm -- "$tmp"
fi
read -r blocks unit < <(stat -f -c '%a %S' .)
(( blocks * unit - size >= 60 * 1024**3 ))
umask 077
trap 'if [[ ! -L $tmp && -f $tmp ]]; then rm -- "$tmp"; fi' EXIT
cp -T --reflink=auto /input/seed.tar "$tmp"
chmod 0444 "$tmp"
sha256sum "$tmp"
mv -T "$tmp" ubuntu26.04.tar
