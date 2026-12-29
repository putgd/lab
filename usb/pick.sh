#!/bin/bash
# Runs on the stick, before the CoreOS installer: which machine is this, and may its disk be erased?
# When it fails, the installer doesn't run and the disk stays as it is.
set -euo pipefail

stop() {
  echo "putgd lab: $*. Nothing was erased. Remove the stick and restart." | tee /dev/tty1 >&2
  exit 1
}

udevadm settle || stop "network devices did not finish starting"

settings=
for address in /sys/class/net/*/address; do
  card=$(tr : - < "$address")
  if [ -f "/etc/lab/$card.yaml" ]; then settings=/etc/lab/$card.yaml; fi
done
[ -n "$settings" ] || stop "this machine is not in the machine list"

disk=$(sed -n 's/^dest-device: //p' "$settings")
[ -b "$disk" ] || stop "this machine has no disk $disk"

# A stick that was left in would otherwise install again after every restart.
if lsblk -nro PARTLABEL "$disk" | grep -qx EFI-SYSTEM; then
  stop "CoreOS is already on $disk. To reinstall, run 'wipefs -a' on that disk first"
fi

cp "$settings" /etc/coreos/installer.d/90-machine.yaml
