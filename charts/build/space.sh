#!/bin/sh
# Also sent over SSH by images/lib.sh. Use the worker's name, never the SSH alias or pod hostname.
set -eu
refuse() { echo "Build refused: $*" >&2; exit 1; }

if [ "$1" = podman ]; then
  node=$(uname -n) || refuse "cannot identify the Podman worker."
else
  node=${NODE_NAME-}
fi
[ -n "$node" ] || refuse "cannot identify the build worker."
[ "${node%%.*}" = lab66 ] || exit 0

if [ "$1" = podman ]; then
  root=$(podman info --format '{{.Store.GraphRoot}}' 2>/dev/null) ||
    refuse "cannot find the Podman store on lab66."
  case "$root" in /*) set -- "$root" ;; *) refuse "invalid Podman store on lab66." ;; esac
fi

for path do
  # Blocks available to the caller, times the filesystem's fundamental block size.
  stats=$(stat -f -c '%a %S' "$path") || refuse "cannot check available space on lab66 at $path."
  blocks=${stats% *} size=${stats#* }
  [ "$blocks" != "$stats" ] && [ "$blocks" -ge 0 ] && [ "$size" -gt 0 ] ||
    refuse "invalid space reading on lab66 at $path."
  gib=$((blocks * size / (1024 * 1024 * 1024)))
  [ "$gib" -ge 60 ] ||
    refuse "lab66 has $gib GiB available at $path. Retry when at least 60 GiB is available."
done
