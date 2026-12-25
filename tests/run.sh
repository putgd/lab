#!/bin/bash
# tests/run.sh DESKTOP PUTGD SCRIPT
# Runs a script on a fresh desktop with that put.gd, prints its output, and passes or fails with it.
# The desktop is on the wall while it runs. NODE=lab66 picks the machine.
# Run it on a lab machine, never on a workstation: see README.md here.
set -euo pipefail
cd "$(dirname "$0")/.."
k=(kubectl -n desktops)
name=test-$(date +%H%M%S)-$RANDOM

helm template "$name" charts/desktop --set-file "test=$3" --set "image=$1,putgd=$2,node=${NODE:-}" \
  --set "title=$(basename "$3") on ${1%:*}\, ${2#putgd:}" | "${k[@]}" create -f - >&2
until result=$("${k[@]}" get job "$name" -o jsonpath='{.status.conditions[?(@.status=="True")].type}')
      [[ $result =~ Complete|Failed ]]; do
  sleep 1
done
"${k[@]}" logs "job/$name" --tail=40 | grep -v '^\[' || true
"${k[@]}" delete "job/$name" "configmap/$name" >/dev/null
[[ $result =~ Complete ]]
