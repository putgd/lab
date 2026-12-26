#!/bin/bash
set -euo pipefail
cd "$(mktemp -d)"
git clone -q --depth 1 --branch "${LAB_REF:-main}" https://github.com/putgd/lab
# The controller needs the driver and the files lab.checks sends to the guests.
# Avoid fetching release history and the rest of the documentation on every run.
git clone -q --depth 1 --branch nightly --no-checkout --filter=blob:none https://github.com/putgd/put.gd-desktop
cd put.gd-desktop
ref=${PUTGD_REF:-nightly}
if [[ $ref != nightly ]]; then
  git fetch -q --depth 1 --filter=blob:none origin "refs/heads/$ref:refs/remotes/origin/$ref"
fi
git sparse-checkout set tools tests schemas src docs/automation docs/user integrations config packaging
git checkout -q "origin/$ref"
exec python3 -B ../lab/nightly/nightly.py "$@"
