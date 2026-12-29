#!/bin/bash
# Runs on the stick, before the CoreOS installer: which machine is this, and may its disk be erased?
# When it fails, the installer doesn't run and the disk stays as it is.
set -euo pipefail

stop() {
  echo "putgd lab: $*. Nothing was erased. Remove the stick and restart." | tee /dev/tty1 >&2
  exit 1
}

show_usb_diagnostics() {
  echo 'USB devices (vendor:product, Mbit/s, configuration, interface drivers):'
  for device in /sys/bus/usb/devices/*; do
    [ -r "$device/idVendor" ] || continue
    vendor=$(cat "$device/idVendor" 2>/dev/null || echo '?')
    product=$(cat "$device/idProduct" 2>/dev/null || echo '?')
    speed=$(cat "$device/speed" 2>/dev/null || echo '?')
    configuration=$(cat "$device/bConfigurationValue" 2>/dev/null || true)
    drivers=()
    for interface in "$device":*/driver; do
      [ -L "$interface" ] || continue
      driver=$(readlink "$interface" 2>/dev/null) || continue
      drivers+=("${driver##*/}")
    done
    printf '  %s %s:%s %s cfg=%s %s\n' \
      "${device##*/}" "$vendor" "$product" "$speed" "${configuration:-none}" "${drivers[*]:-none}"
  done

  available=no
  loaded=no
  modinfo ax88179_178a >/dev/null 2>&1 && available=yes
  [ -d /sys/module/ax88179_178a ] && loaded=yes
  printf 'ax88179_178a for %s: exists=%s loaded=%s\n' "$(uname -r)" "$available" "$loaded"
  echo 'Recent Ethernet adapter messages:'
  dmesg --color=never 2>/dev/null | awk '
    match($0, /usb [0-9][0-9.-]*:/) {
      port = substr($0, RSTART, RLENGTH)
      usb[NR] = port
      lines[NR] = $0
      if ($0 ~ /idVendor=0b95/) asix[port] = 1
    }
    /ax88179|cdc_ncm|idVendor=0b95/ { match_line[NR] = 1; lines[NR] = $0 }
    END { for (i = 1; i <= NR; i++) if (match_line[i] || ((i in usb) && asix[usb[i]])) print lines[i] }
  ' | tail -n 10 || true
}

started=$SECONDS
deadline=$((started + 60))
udevadm settle --timeout=5 || true

settings=
drivers_requested=no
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
  if [ "$drivers_requested" = no ] && [ "$SECONDS" -ge "$((started + 20))" ]; then
    drivers_requested=yes
    timeout 4s modprobe ax88179_178a || true
    timeout 4s modprobe cdc_ncm || true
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
    show_usb_diagnostics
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
