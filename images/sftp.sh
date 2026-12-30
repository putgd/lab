#!/bin/bash
# images/sftp.sh HARNESS COMMIT
# Builds the test harness's own SFTP server and pushes it to the lab registry. HARNESS is a checkout of putgd/test-harness that has COMMIT.
# Its place in lab.json is "sftp". The tag is the Git hash of the server's folder, so the same files always give the same tag.
set -euo pipefail
cd "$(dirname "$0")/.."
. images/lib.sh

harness=${1:?Which checkout of the test harness?} commit=${2:?Which commit of it?}
tree=$(git -C "$harness" rev-parse --verify "$commit:tools/lab/storage_servers")
git -C "$harness" archive "$tree" | FILE=sftp.Containerfile build_and_push "sftp:${tree:0:12}"
echo "sftp ${tree:0:12}"
