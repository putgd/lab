#!/bin/bash
# images/build.sh FOLDER [ARG=VALUE ...]
# Builds a committed image folder (wall, images/gnome ...) on a worker and pushes it to the lab registry.
# The tag is the Git hash of the folder and the arguments, so the same input always gives the same tag.
set -euo pipefail
cd "$(dirname "$0")/.."
. images/lib.sh

folder=${1:?Which folder?}; shift
git diff --quiet HEAD -- "$folder" && [ -z "$(git ls-files --others --exclude-standard "$folder")" ] || { echo "Commit $folder first." >&2; exit 1; }
tag=$( { git rev-parse "HEAD:$folder"; printf '%s\n' "$@"; } | sha256sum | cut -c1-12)
name=$(basename "$folder")
args=$(printf -- '--build-arg %q ' "$@")
[ $# -gt 0 ] || args=
git archive "HEAD:$folder" | build_and_push "$name:$tag" "$args"
echo "$name $tag"
