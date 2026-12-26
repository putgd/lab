#!/bin/sh
# pacman -U skips the installer. Give the desktop the same repository settings
# after the local transaction, without importing a key or syncing any databases.
set -eu
root=${1:?expected the installation root}
etc=${root%/}/etc
source=${root%/}/usr/share/putgd/repo/putgd-nightly.conf
repo=$etc/pacman.d/putgd.conf
if [ ! -f "$source" ] || [ -L "$source" ] || [ ! -s "$source" ]; then
  echo 'Expected the bundled nightly Arch repository file' >&2
  exit 1
fi
test -f "$etc/pacman.conf"
test ! -L "$etc/pacman.conf"
test ! -L "$repo"
if [ ! -e "$repo" ]; then
  install -m 0644 "$source" "$repo"
else
  # Preserve an existing choice, as the installer does.
  test -f "$repo"
  chmod 0644 "$repo"
fi
if ! grep -Eq '^[[:space:]]*Include[[:space:]]*=[[:space:]]*/etc/pacman\.d/putgd\.conf[[:space:]]*(#.*)?$' "$etc/pacman.conf"; then
  printf '\nInclude = /etc/pacman.d/putgd.conf\n' >> "$etc/pacman.conf"
fi
