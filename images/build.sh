#!/bin/bash
# images/build.sh FOLDER [ARG=VALUE ...]
# Builds a committed image folder (wall, images/gnome ...) on a worker and pushes it to the lab registry.
# The tag is the Git hash of the folder and the arguments, so the same input always gives the same tag.
set -euo pipefail
cd "$(dirname "$0")/.."

folder=${1:?Which folder?}; shift
git diff --quiet HEAD -- "$folder" && [ -z "$(git ls-files --others --exclude-standard "$folder")" ] || { echo "Commit $folder first." >&2; exit 1; }
tag=$( { git rev-parse "HEAD:$folder"; printf '%s\n' "$@"; } | sha256sum | cut -c1-12)
name=$(basename "$folder")
image=localhost:30500/$name:$tag
args=$(printf -- ' --build-arg %q' "$@")
[ $# -gt 0 ] || args=
on_worker=(ssh -i ~/.ssh/awskey_110724 -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes
  -o UserKnownHostsFile=build/known_hosts "core@${WORKER:-192.168.68.66}")

git archive "HEAD:$folder" |
  "${on_worker[@]}" "set -e; d=\$(mktemp -d); trap 'rm -r \$d' EXIT; tar -x -C \$d; podman build$args -t $image -f \$d/Containerfile \$d"
kubectl --context lab -n registry get secret registry -o jsonpath='{.data.password}' | base64 -d |
  "${on_worker[@]}" "podman login --tls-verify=false -u lab --password-stdin localhost:30500 >/dev/null || exit 1
    podman push -q --tls-verify=false $image; r=\$?; podman logout localhost:30500 >/dev/null; exit \$r"
echo "$name $tag"
