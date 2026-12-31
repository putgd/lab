#!/bin/bash
# The idle queue: free machines run the checks that have waited longest (idle.py).
#   nightly/idle.sh status    what it does now, and its last rounds
#   nightly/idle.sh stop      ends it at once and keeps it off, also after a terraform apply
#   nightly/idle.sh start     turns it on again, within ten minutes
set -euo pipefail
nightly=(kubectl --context lab -n nightly) runs=(kubectl --context lab -n runs) queue=lab.put.gd/queue=idle

switch() { "${nightly[@]}" patch cronjob idle-queue -p "{\"spec\":{\"suspend\":$1}}"; }

case ${1:-} in
  status)
    "${nightly[@]}" get cronjob idle-queue
    echo; "${runs[@]}" get pods -l "$queue" -o custom-columns='MACHINE:.spec.nodeName,STATE:.status.phase,SINCE:.metadata.creationTimestamp,CHECKS:.metadata.annotations.lab\.put\.gd/name'
    for job in $("${nightly[@]}" get jobs -l app=idle-queue --sort-by=.metadata.creationTimestamp -o name | tail -n 2); do
      echo; echo "$job"; "${nightly[@]}" logs "$job" --tail=30 || true
    done ;;
  stop)
    switch true
    "${nightly[@]}" delete job -l app=idle-queue --cascade=foreground # the controller removes its desktops
    "${runs[@]}" delete job -l "$queue" --cascade=foreground          # and this any that it could not
    echo "The idle queue is off and has no desktops." ;;
  start) switch false ;;
  *) sed -n 2,5p "$0" >&2; exit 1 ;;
esac
