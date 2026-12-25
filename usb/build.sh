#!/bin/bash
# Makes build/lab.iso from the files that terraform/machines rendered. Write it to the stick with dd.
set -euo pipefail
cd "$(dirname "$0")/.."

release=45.20261201.3.2
iso=fedora-coreos-$release-live-iso.x86_64.iso
url=https://builds.coreos.fedoraproject.org/prod/streams/stable/builds/$release/x86_64/$iso

installer() {
  podman run --rm --security-opt label=disable -v "$PWD:/lab" -w /lab quay.io/coreos/coreos-installer:release "$@"
}

[ -f build/usb/stick.ign ] || { echo "Run terraform apply in terraform/machines first." >&2; exit 1; }
[ -f "build/$iso" ] || installer download --image-url "$url" --directory build # checks Fedora's signature

chmod 700 build # the image holds the join tokens
rm -f build/lab.iso
installer iso customize \
  --live-ignition build/usb/stick.ign \
  --installer-config usb/installer.yaml \
  --pre-install usb/pick.sh \
  -o build/lab.iso "build/$iso"
ls -l build/lab.iso
