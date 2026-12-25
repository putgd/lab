#!/bin/bash
set -euo pipefail
cd "$(mktemp -d)"
git clone -q --depth 1 --branch "${LAB_REF:-main}" https://github.com/putgd/lab
git clone -q --filter blob:none https://github.com/putgd/put.gd-desktop
cd put.gd-desktop
git checkout -q "origin/${PUTGD_REF:-nightly}"
exec python3 -B ../lab/nightly/nightly.py "$@"
