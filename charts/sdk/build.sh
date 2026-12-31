#!/bin/bash
# Builds the AWS SDK with put.gd's own scripts, as its CI does, and waits until nightly/sdk.py has collected it.
set -euo pipefail
umask 022
export LC_ALL=C.UTF-8 LANG=C.UTF-8 # as in a check
mkdir /work/src && cd /work/src # the same path as in a check: it is part of the key
git init -q
git fetch -q --depth 1 "$REPOSITORY" "$COMMIT"
git -c advice.detachedHead=false checkout -q "$COMMIT"
key=$(python3 tools/ci/sdk_cache.py key --contract tools/ci/provision-linux-sdk.sh)
PUTGD_SDK_JOBS=8 bash tools/ci/provision-linux-sdk.sh
python3 tools/ci/sdk_cache.py seal --key "$key"
tar -czf /work/sdk.tar.gz --owner=0 --group=0 build/sdk build/sdk-cache.json
echo "== Ready $(sha256sum < /work/sdk.tar.gz | cut -d' ' -f1)"
sleep 600
