#!/usr/bin/env bash
# Each image gets exactly the store paths in its own closure. Keep the small, changing
# outputs (units, scripts and their parents) out of the layers that hold large packages.
set -euo pipefail
export LC_ALL=C
nix=(nix --extra-experimental-features 'nix-command flakes')
for desktop in plasma hyprland; do
  for target in "$desktop" "$desktop-closure"; do
    "${nix[@]}" --option sandbox false --option filter-syscalls false \
      --option extra-substituters 'file:///cache/nix-store?priority=10&trusted=1' \
      build --no-write-lock-file --out-link "/tmp/$target" "/src#$target"
  done
  "${nix[@]}" copy --no-check-sigs --to 'file:///cache/nix-store?compression=none' "/tmp/$desktop"
  sort -u "/tmp/$desktop-closure/store-paths" > "/tmp/$desktop.paths"
done

mkdir -p /shared/nix/store
comm -12 /tmp/plasma.paths /tmp/hyprland.paths > /tmp/shared.paths
for desktop in plasma hyprland; do
  root=/$desktop/system
  mkdir -p "$root" "/$desktop/packages/nix/store"
  cp -a "/tmp/$desktop/." "$root/"
  rm "$root/etc"
  mkdir -p "$root"/{proc,sys,dev,etc,nix/store}
  cp "/tmp/$desktop-closure/registration" "$root/nix-path-registration"
  # du reads the actual files, without following symlinks into other store paths.
  tr '\n' '\0' < "/tmp/$desktop.paths" | du -sbl --files0-from=- > "/tmp/$desktop.sizes"
  while read -r bytes path; do
    case ${path#*-} in
      nixos-system-*|system-path|etc|*-units) layer=$root ;;
      *)
        if (( bytes < 131072 )); then
          layer=$root
        elif grep -Fxq "$path" /tmp/shared.paths; then
          [[ $desktop == plasma ]] || continue
          layer=/shared
        else
          layer=/$desktop/packages
        fi ;;
    esac
    cp -a --reflink=auto "$path" "$layer/nix/store/"
  done < "/tmp/$desktop.sizes"
  rm "/tmp/$desktop" "/tmp/$desktop-closure"
done
# Nix already normalizes store timestamps. Normalize the parent directories we made too.
touch -d @1 /{shared,plasma/packages,hyprland/packages}{,/nix,/nix/store}
nix-collect-garbage -d
