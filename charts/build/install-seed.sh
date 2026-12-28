#!/bin/bash
# Only install the archive whose digest the controller received from the build.
set -euo pipefail
cd /dev-cache
max_size=$((2 * 1024**3))
stream=${EXPECTED+x}
if [[ $stream ]]; then
  size=$max_size
else
  [[ -f /input/seed.tar && ! -L /input/seed.tar ]]
  size=$(stat -c %s /input/seed.tar)
  read -r EXPECTED < /input/collected
fi
[[ $EXPECTED =~ ^[0-9a-f]{64}$ ]]
(( size > 0 && size <= max_size ))
dest=ubuntu26.04-$EXPECTED.tar
exec 9< .
flock --exclusive --timeout 60 9
# A killed installer can leave one partial archive. Only reclaim our own
# staging name, under the directory lock, before checking free space.
tmp=.ubuntu26.04.tar.tmp
[[ ! -L $tmp && ! -L $dest ]]
if [[ -e $tmp ]]; then
  [[ -f $tmp ]]
  rm -- "$tmp"
fi
read -r blocks unit < <(stat -f -c '%a %S' .)
(( blocks * unit - size >= 60 * 1024**3 ))
umask 077
trap 'if [[ ! -L $tmp && -f $tmp ]]; then rm -- "$tmp"; fi' EXIT
if [[ $stream ]]; then
  head -c "$((max_size + 1))" > "$tmp"
  size=$(stat -c %s "$tmp")
  (( size > 0 && size <= max_size ))
else
  cp -T --reflink=auto /input/seed.tar "$tmp"
fi
printf '%s  %s\n' "$EXPECTED" "$tmp" | sha256sum --check --quiet
chmod 0444 "$tmp"
mv -T "$tmp" "$dest"
printf '%s  %s\n' "$EXPECTED" "$tmp"
