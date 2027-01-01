#!/bin/sh
# The source is a read-only image volume. Never follow links out of it as root.
set -eu
source=$1 stage=$2 package=$3
refuse() { echo "Expected a regular file named $package in the Arch image, and beside it at most the release's own lists" >&2; exit 1; }
found=
for file in "$source"/*; do
  [ ! -L "$file" ] && [ -f "$file" ] || refuse
  case ${file#"$source"/} in
    "$package") found=yes ;;
    SHA256SUMS|release-builds.json) ;;
    *) refuse ;;
  esac
done
[ -n "$found" ] || refuse
install -m 0444 -- "$source"/* "$stage/"
