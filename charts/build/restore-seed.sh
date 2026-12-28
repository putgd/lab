#!/bin/bash
# Only this init container can see the read-only seed. Authenticate the
# private copy before extraction. The host file may be replaced at any time.
set -euo pipefail
cd /dependencies
[[ $EXPECTED =~ ^[0-9a-f]{64}$ ]]
src=/dev-cache/ubuntu26.04-$EXPECTED.tar
if [[ ! -e $src && ! -L $src ]]; then
  src=/dev-cache/ubuntu26.04.tar
fi
[[ -f $src && ! -L $src ]]
(( $(stat -c %s "$src") <= 2 * 1024**3 ))
if cp --reflink=always "$src" seed.tar 2>/dev/null; then
  echo "Reflinked development seed"
else
  cp --remove-destination --reflink=auto "$src" seed.tar
  echo "Copied development seed"
fi
printf '%s  seed.tar\n' "$EXPECTED" | sha256sum --check -
tar --no-same-owner -xf seed.tar image revision
[[ $(cat image) == "$IMAGE" && $(cat revision) =~ ^[0-9a-f]{40}$ ]]
tar --no-same-owner -xf seed.tar build
tar --no-same-owner -xf seed.tar --exclude=compiler/tmp --strip-components=1 -C /compiler compiler
rm -- seed.tar
echo "Seed from $(cat revision) ready at ${SECONDS}s"
