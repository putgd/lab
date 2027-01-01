#!/bin/bash
# images/putgd.sh VERSION|COMMIT FORMAT...       for example: images/putgd.sh 26.1224.11720-nightly fedora45 appimage
# Puts put.gd's own packages into the lab registry, one small image each, for desktops to install at startup.
# VERSION is a release. It can be a draft if your gh login may see it, and that login never leaves this machine.
# COMMIT is a full Git commit whose packages GitHub's CI has built: every commit on nightly, and any branch after
# `gh workflow run CI --ref BRANCH`.
# FORMAT is appimage, nix, catalog (pictures of every window, which put.gd's own desktop checks compare with),
# or a package's distribution: fedora44, fedora45, ubuntu24.04, ubuntu26.04, debian13, archlinux.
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

# push_folder DIR NAME:TAG   makes an image of the files in DIR/package
push_folder() {
  if command -v crane >/dev/null; then # in the nightly, which has no way to a worker
    tar -czf "$1/layer.tar.gz" -C "$1/package" .
    crane append --oci-empty-base --insecure -f "$1/layer.tar.gz" -t "192.168.68.72:30500/$2"
  else
    printf 'FROM scratch\nCOPY package/ /\n' > "$1/Containerfile"
    tar -c -C "$1" Containerfile package | build_and_push "$2"
  fi
}

one() {
  local format=$1 dir artifact pattern files
  dir=$(mktemp -d "$PWD/build/putgd.XXXXXX")
  if [ "$format" = nix ]; then
    local ref="v$what"
    [[ $what =~ ^[0-9a-f]{40}$ ]] && ref=$what
    cat > "$dir/Containerfile" <<'EOF'
FROM docker.io/nixos/nix@sha256:c6d705b3a31501522d4492c4c136d785618a593ea0f30a6be1cbf3e5d8e0fc90 AS builder
ARG REF
RUN --mount=type=cache,id=nixos-lab-store,target=/cache/nix-store \
    --mount=type=cache,id=nixos-lab-eval,target=/root/.cache/nix \
    set -eu; \
    out=$(nix --extra-experimental-features 'nix-command flakes' \
        --option sandbox false --option filter-syscalls false \
        --option max-jobs 0 \
        --option narinfo-cache-negative-ttl 0 \
        --option extra-substituters 'file:///cache/nix-store?priority=10&trusted=1 https://putgd.cachix.org' \
        --option extra-trusted-public-keys 'putgd.cachix.org-1:+oejJEmBvrMmbYFKuDmumlKjeWm3P3+AWiiFTr7Y0oI=' \
        build --no-link --print-out-paths "github:putgd/put.gd-desktop/${REF}#putgd"); \
    mkdir -p /pkg; \
    printf '%s\n' "$out" > /pkg/nix-package; \
    nix --extra-experimental-features nix-command \
        copy --no-check-sigs --to 'file:///pkg/nix-cache?compression=zstd' "$out"; \
    nix --extra-experimental-features nix-command \
        copy --no-check-sigs --to 'file:///cache/nix-store?compression=none' "$out"; \
    nix-collect-garbage -d
FROM scratch
COPY --from=builder /pkg/ /
EOF
    tar -c -C "$dir" Containerfile | build_and_push "putgd:$what-$format" --build-arg "REF=$ref" >&2
    find "$dir" -depth -delete
    echo "putgd:$what-$format"
    return
  fi
  if [ "$format" = catalog ]; then
    local commit=$what found=
    [ -n "$run" ] || commit=$(gh api "repos/$repo/commits/v$what" --jq .sha)
    for id in $(gh api "repos/$repo/actions/runs?head_sha=$commit&per_page=100" --jq '.workflow_runs[].id'); do
      gh run download "$id" -R "$repo" -n ui-catalog -D "$dir/package" 2>/dev/null && found=$id && break
    done
    [ -n "$found" ] || { echo "GitHub has no catalog for $what." >&2; exit 1; }
    [ "$(jq -r '"\(.build.gitCommit) \(.build.dirty)"' "$dir/package/manifest.json")" = "$commit false" ] ||
      { echo "The catalog is of another build." >&2; exit 1; }
    push_folder "$dir" "putgd:$what-$format" >&2
    find "$dir" -depth -delete
    echo "putgd:$what-$format"
    return
  fi
  mkdir "$dir/package"
  case $format in
    appimage) artifact=release-appimage pattern="*.AppImage" ;;
    *) artifact=release-native-$format pattern="*$format*" ;;
  esac
  if [ -n "$run" ]; then
    gh run download "$run" -R "$repo" -n "$artifact" -D "$dir/all"
  else
    gh release download "v$what" -R "$repo" -p "$pattern" -p SHA256SUMS -p release-builds.json -D "$dir/all"
  fi
  files=$(find "$dir/all" -type f \( -name '*.AppImage' -o -name '*.rpm' -o -name '*.deb' -o -name '*.pkg.tar.zst' \))
  [ "$(wc -l <<< "$files")" = 1 ] && [ -n "$files" ] || { echo "$format: expected one package, got: $files" >&2; exit 1; }
  if [ -z "$run" ]; then
    # BusyBox has no --ignore-missing. Require one digest for each exact file we use.
    local expected actual file
    for file in "$files" "$dir/all/release-builds.json"; do
      expected=$(awk -v name="${file##*/}" '$2 == name || $2 == "*" name {print $1}' "$dir/all/SHA256SUMS")
      actual=$(sha256sum < "$file")
      [[ $expected =~ ^[a-f0-9]{64}$ && $expected == "${actual%% *}" ]] ||
        { echo "$format: missing, duplicate or mismatched release checksum" >&2; exit 1; }
    done
  fi
  # A restrictive download umask otherwise leaves root as the only reader in the image.
  # Keep the enclosing temporary directory private.
  if [ "$format" = archlinux ]; then
    chmod 0755 "$dir/package"
    chmod 0644 "$files"
  fi
  mv "$files" "$dir/package/"
  # A desktop has no login and can't download from a stable draft. Its checks take these two from here instead.
  # Nightlies are public, and their clean-install and comparison checks accept the package alone.
  if [ -z "$run" ] && [[ $what != *-nightly ]]; then
    install -m 0644 "$dir/all/SHA256SUMS" "$dir/all/release-builds.json" "$dir/package/"
    chmod 0755 "$dir/package"
    chmod 0644 "$dir/package/"*
  fi
  push_folder "$dir" "putgd:$what-$format" >&2
  find "$dir" -depth -delete
  echo "putgd:$what-$format"
}
mkdir -p build
pids=()
for format in "$@"; do one "$format" & pids+=($!); done
for pid in "${pids[@]}"; do wait "$pid"; done
