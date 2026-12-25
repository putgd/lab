#!/bin/bash
# images/putgd.sh VERSION|COMMIT FORMAT...       for example: images/putgd.sh 26.1224.11720-nightly fedora45 appimage
# Puts put.gd's own packages into the lab registry, one small image each, for desktops to install at startup.
# VERSION is a published release. COMMIT is a full Git commit whose packages GitHub's CI has built: every commit
# on nightly, and any branch after `gh workflow run CI --ref BRANCH`.
# FORMAT is appimage, or a package's distribution: fedora44, fedora45, ubuntu24.04, ubuntu26.04, debian13, archlinux.
set -euo pipefail
cd "$(dirname "$0")/.."
. images/lib.sh

repo=putgd/put.gd-desktop
what=${1:?Which version or commit?}; shift
[ $# -gt 0 ] || { echo "Which formats?" >&2; exit 1; }
run=
if [[ $what =~ ^[0-9a-f]{40}$ ]]; then
  for id in $(gh api "repos/$repo/actions/runs?head_sha=$what&status=success" --jq '.workflow_runs[].id'); do
    [ "$(gh api "repos/$repo/actions/runs/$id/artifacts?name=release-appimage" --jq .total_count)" = 0 ] || { run=$id; break; }
  done
  [ -n "$run" ] || { echo "GitHub has no finished packages for $what." >&2; exit 1; }
fi

one() {
  local format=$1 dir artifact pattern files
  dir=$(mktemp -d "$PWD/build/putgd.XXXXXX")
  mkdir "$dir/package"
  printf 'FROM scratch\nCOPY package/ /\n' > "$dir/Containerfile"
  case $format in
    appimage) artifact=release-appimage pattern="*.AppImage" ;;
    *) artifact=release-native-$format pattern="*$format*" ;;
  esac
  if [ -n "$run" ]; then
    gh run download "$run" -R "$repo" -n "$artifact" -D "$dir/all"
  else
    gh release download "v$what" -R "$repo" -p "$pattern" -p SHA256SUMS -D "$dir/all"
    (cd "$dir/all" && sha256sum --quiet --check --ignore-missing SHA256SUMS)
  fi
  files=$(find "$dir/all" -type f \( -name '*.AppImage' -o -name '*.rpm' -o -name '*.deb' -o -name '*.pkg.tar.zst' \))
  [ "$(wc -l <<< "$files")" = 1 ] && [ -n "$files" ] || { echo "$format: expected one package, got: $files" >&2; exit 1; }
  mv "$files" "$dir/package/"
  tar -c -C "$dir" Containerfile package | build_and_push "putgd:$what-$format" >&2
  find "$dir" -depth -delete
  echo "putgd:$what-$format"
}
mkdir -p build
pids=()
for format in "$@"; do one "$format" & pids+=($!); done
for pid in "${pids[@]}"; do wait "$pid"; done
