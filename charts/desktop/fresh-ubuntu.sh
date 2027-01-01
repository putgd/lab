#!/bin/sh
# Runs as the entry point of a disposable desktop, before put.gd is installed.
set -eu
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
umask 022

work=/var/tmp/lab-fresh-ubuntu
mkdir "$work"
cd "$work"
. /etc/os-release
test "$ID:$VERSION_ID" = ubuntu:26.04
test "$(dpkg --print-architecture)" = amd64

inventory() {
    dpkg-query -W -f='${binary:Package}\t${db:Status-Status}\n' >dpkg-status
    awk '$2 == "installed" {sub(/:amd64$/, "", $1); print $1}' dpkg-status >dpkg-installed
    sort -u dpkg-installed
}

case "$FRESH_PACKAGE" in
    ubuntu26.04) filename=putgd-$FRESH_VERSION-ubuntu26.04-x86_64.deb ;;
    appimage) filename=putgd-$FRESH_VERSION-x86_64.AppImage ;;
    *) echo 'Expected the Ubuntu DEB or the AppImage' >&2; exit 1 ;;
esac
case "$FRESH_OPENGL_CONTROL" in
    true|false) ;;
    *) echo 'Expected the OpenGL control flag to be true or false' >&2; exit 1 ;;
esac
printf '%s\n' "$FRESH_VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+(-nightly)?$'
upstream=https://github.com/putgd/put.gd-desktop/releases/download
if test -f /putgd/SHA256SUMS; then
    # A stable release can still be a draft, which needs a login to download. Its image carries the release's own list.
    cp /putgd/SHA256SUMS sums
    extra=2
    test -f /putgd/release-builds.json
else
    curl -fsSL --max-time 45 -o sums "$upstream/v$FRESH_VERSION/SHA256SUMS"
    extra=0
fi
digest=$(awk -v name="$filename" '$2 == name || $2 == "*" name {print $1}' sums)
printf '%s\n' "$digest" | grep -Exq '[a-f0-9]{64}'
test "${#digest}" -eq 64
set -- /putgd/*
test "$#" -eq "$((1 + extra))"
printf '%s  %s\n' "$digest" "/putgd/$filename" | sha256sum -c

if [ "$FRESH_OPENGL_CONTROL" = true ]; then
    test "$FRESH_PACKAGE" = appimage
    curl -fsSL --max-time 180 -o control.AppImage "$upstream/v26.1221.9027/putgd-26.1221.9027-x86_64.AppImage"
    printf '%s  control.AppImage\n' d2ce772234c7deec8d3f3500a7f73a6364df2a79629967eebe26b0895f8f77a2 | sha256sum -c
    chmod 0755 control.AppImage
fi

manifest=https://releases.ubuntu.com/26.04/ubuntu-26.04.1-desktop-amd64.manifest
curl -fsSL --max-time 45 -o ubuntu.manifest "$manifest"
printf '%s  ubuntu.manifest\n' b887fd582f5cf1b78a1282c81223f2f9d8aec89a64c8898ef19afe4af6def10a | sha256sum -c
awk 'NF >= 2 && $1 !~ /^snap:/ {sub(/:amd64$/, "", $1); print $1}' ubuntu.manifest | sort -u >official
inventory >before
if grep -qx putgd before; then
    echo 'put.gd is already installed' >&2
    exit 1
fi

# LLVM and Z3 are dependencies of the distro's updated Mesa. GRD was rebuilt
# with VNC enabled. The x11vnc screen relay brings Tk and libXss.
printf '%s\n' libllvm22 libtk8.6 libvncserver1 libxss1 libz3-4 tk tk8.6 x11vnc >allow
comm -23 before official >extra
comm -12 extra allow >retained
comm -23 extra allow >purge
if test -s purge; then
    set -- $(cat purge)
    apt-get -s purge -- "$@" >plan 2>&1 || { tail -35 plan >&2; exit 1; }
    awk '/^(Remv|Purg) / {sub(/:amd64$/, "", $2); print $2}' plan | sort -u >planned-removals
    if grep -Eq '^(Inst|Conf) ' plan || ! cmp -s purge planned-removals; then
        echo 'APT cannot remove only the extra packages' >&2
        diff -u purge planned-removals >&2 || :
        exit 1
    fi
    apt-get -y purge -- "$@" >apt-purge 2>&1 || { tail -35 apt-purge >&2; exit 1; }
fi
comm -23 before purge >expected
inventory >after
if ! cmp -s expected after; then
    echo 'The installed packages differ from the verified purge plan' >&2
    diff -u expected after >&2 || :
    exit 1
fi
ldconfig -p >loader
find /usr/lib /usr/local/lib -name 'libOpenGL.so.0*' -print >opengl-files
if grep -q 'libOpenGL\.so\.0' loader || test -s opengl-files; then
    echo 'Host libOpenGL.so.0 remains after cleanup' >&2
    exit 1
fi
: >retained-files
while IFS= read -r package; do
    dpkg-query -L "$package" >>retained-files
done <retained
awk '/\.so(\.|$)/' retained-files >retained-libraries
printf 'Removed %s extra packages. Retained extras:\n' "$(wc -l <purge)"
cat retained

if [ "$FRESH_OPENGL_CONTROL" = true ]; then
    install -d -m 0700 -o lab -g lab control-home
    status=0
    runuser -u lab -- env -i PATH=/usr/bin:/bin HOME="$work/control-home" timeout 35 ./control.AppImage --version-json >control.log 2>&1 || status=$?
    if [ "$status" -eq 127 ] && grep -Fq 'libOpenGL.so.0: cannot open shared object file' control.log; then
        echo 'Historical AppImage failed for missing libOpenGL.so.0 as expected'
    else
        echo 'Historical AppImage did not reach the expected loader failure' >&2
        tail -8 control.log >&2
        exit 1
    fi
fi

exec /usr/local/sbin/lab-init
