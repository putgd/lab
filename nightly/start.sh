#!/bin/bash
set -euo pipefail
cd "$(mktemp -d)"
git clone -q --depth 1 --branch "${LAB_REF:-main}" https://github.com/putgd/lab
# The controller runs with publishing access. Only fetch the exact reviewed driver.
revision=$(cat lab/nightly/harness.rev)
[[ $revision =~ ^[a-f0-9]{40}$ ]]
git init -q test-harness
cd test-harness
git fetch -q --no-tags --depth 1 https://github.com/putgd/test-harness.git "$revision"
git checkout -q --detach "$revision"
exec python3 -B ../lab/nightly/nightly.py "$@"
