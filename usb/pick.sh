#!/bin/bash
# Runs on the stick, before the CoreOS installer: which machine is this, and may its disk be erased?
# When it fails, the installer doesn't run and the disk stays as it is.
set -euo pipefail

stop() {
  echo "putgd lab: $*. Nothing was erased. Remove the stick and restart." | tee /dev/tty1 >&2
  exit 1
}

deadline=$((SECONDS + 60))
udevadm settle --timeout=5 || true

settings=
while true; do
  for address in /sys/class/net/*/address; do
    [ -r "$address" ] || continue
    IFS= read -r card 2>/dev/null < "$address" || continue
    card=${card//:/-}
    if [ -f "/etc/lab/$card.yaml" ]; then
      settings=/etc/lab/$card.yaml
      break
    fi
  done
  if [ -n "$settings" ] || [ "$SECONDS" -ge "$deadline" ]; then
    break
  fi
  sleep 1
done

if [ -z "$settings" ]; then
  {
    echo "putgd lab: no listed network card appeared within 60 seconds. Cards seen:"
    for nic in /sys/class/net/*; do
      [ -d "$nic" ] || continue
      address=$(cat "$nic/address" 2>/dev/null || echo unknown)
      driver=$(readlink "$nic/device/driver" 2>/dev/null || echo none)
      state=$(cat "$nic/operstate" 2>/dev/null || echo unknown)
      carrier=$(cat "$nic/carrier" 2>/dev/null || echo unknown)
      printf '  %s  MAC=%s  driver=%s  state=%s  carrier=%s
'         "${nic##*/}" "$address" "${driver##*/}" "$state" "$carrier"
    done
  } | tee /dev/tty1 >&2
  stop "this machine is not in the machine list"
fi

disk=$(sed -n 's/^dest-device: //p' "$settings")
[ -b "$disk" ] || stop "this machine has no disk $disk"

# A stick that was left in would otherwise install again after every restart.
if lsblk -nro PARTLABEL "$disk" | grep -qx EFI-SYSTEM; then
  stop "CoreOS is already on $disk. To reinstall, run 'wipefs -a' on that disk first"
fi

cp "$settings" /etc/coreos/installer.d/90-machine.yaml
