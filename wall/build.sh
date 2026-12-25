#!/bin/bash
# Builds the committed wall/ on a worker, runs its tests there, and pushes the image to the lab registry.
# The tag is the Git hash of the folder: the same files always give the same tag.
set -euo pipefail
cd "$(dirname "$0")/.."

worker=${1:-192.168.68.66}
git diff --quiet HEAD -- wall || { echo "Commit wall/ first." >&2; exit 1; }
image=localhost:30500/wall:$(git rev-parse --short=12 HEAD:wall)
on_worker=(ssh -i ~/.ssh/awskey_110724 -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes
  -o UserKnownHostsFile=build/known_hosts "core@$worker")

git archive HEAD:wall | "${on_worker[@]}" "set -e; d=\$(mktemp -d); trap 'rm -r \$d' EXIT; tar -x -C \$d; podman build -q -t $image -f \$d/Containerfile \$d"
kubectl --context lab -n registry get secret registry -o jsonpath='{.data.password}' | base64 -d |
  "${on_worker[@]}" "podman login --tls-verify=false -u lab --password-stdin localhost:30500 >/dev/null || exit 1
    podman push -q --tls-verify=false $image; r=\$?; podman logout localhost:30500 >/dev/null; exit \$r"
echo "Set wall_version = \"${image##*:}\" in terraform/cluster/cluster.auto.tfvars, then apply."
