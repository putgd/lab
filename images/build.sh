#!/bin/bash
# images/build.sh FOLDER [ARG=VALUE ...]
# Builds a committed image folder (wall, images/gnome ...) on a worker and pushes it to the lab registry.
# A desktop's Containerfile may copy from any folder in images/, such as common/. The tag is the Git hash of the
# folders it uses and of the arguments, so the same input always gives the same tag.
set -euo pipefail
cd "$(dirname "$0")/.."
. images/lib.sh

folder=${1:?Which folder?}; shift
name=$(basename "$folder") from=$folder uses=(.)
if [[ $folder == images/* ]]; then
  from=images
  mapfile -t uses < <({ echo "$name"; sed -nE 's|^COPY ([a-z0-9.-]+)/.*|\1|p' "$folder/Containerfile"; } | sort -u)
fi
cd "$from"
git diff --quiet HEAD -- "${uses[@]}" && [ -z "$(git ls-files --others --exclude-standard "${uses[@]}")" ] ||
  { echo "Commit $folder and what it copies first." >&2; exit 1; }
# Fedora variants share a recipe. Use the promoted base unless the caller supplied one.
if [[ $from == images && ( $name == gnome || $name == budgie ) ]]; then
  version=45
  for arg in "$@"; do
    case "$arg" in
      FEDORA_VERSION=*|FEDORA=*) version=${arg#*=} ;;
      BASE=*) version=; break ;;
    esac
  done
  pin="$name/$name${version%45}.base"
  if [[ $version =~ ^(44|45)$ && -f $pin ]]; then
    set -- "$@" "BASE=$(cat "$pin")"
  fi
elif [[ $from == images && $name == hml ]]; then
  base=$(cat hml/hml.base)
  for arg in "$@"; do
    [[ $arg != BASE=* ]] || base=
  done
  if [[ -n $base ]]; then
    set -- "$@" "BASE=$base"
  fi
fi
tag=$( { for used in "${uses[@]}"; do git rev-parse "HEAD:./$used"; done; printf '%s\n' "$@"; } | sha256sum | cut -c1-12)
args=$(printf -- '--build-arg %q ' "$@")
[ $# -gt 0 ] || args=
file=Containerfile; [ "$from" != images ] || file=$name/Containerfile
git archive HEAD "${uses[@]}" | (cd "$OLDPWD" && FILE=$file build_and_push "$name:$tag" "$args")
echo "$name $tag"
