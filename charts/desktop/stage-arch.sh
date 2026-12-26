#!/bin/sh
# The source is a read-only image volume. Never follow links out of it as root.
set -eu
source=$1 stage=$2 package=$3
set -- "$source"/*
if [ "$#" -ne 1 ] || [ "$1" != "$source/$package" ] || [ -L "$1" ] || [ ! -f "$1" ]; then
  echo "Expected one regular file named $package in the Arch image" >&2
  exit 1
fi
install -m 0444 -- "$1" "$stage/"
