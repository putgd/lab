#!/bin/sh
# clean.sh NAME:TAG ...   removes old copies of our own images from the store of the machine that builds them.
# images/lib.sh sends it there after a push, while no other podman build runs. The registry still has every image.
# These stay: the ones named here, the newest of each name, put.gd's last two versions, whatever was built in the
# last two days or is in use, and every image that isn't ours, such as the base images.
set -eu
registry=localhost:30500

# Our images, newest first. Podman must not read standard input: the rest of this script comes from there.
own() {
  list=$(podman images --sort created "$@" --format '{{.Repository}}:{{.Tag}}' < /dev/null) || return
  echo "$list" | sed -nE "s|^$registry/([a-z0-9-]+:[A-Za-z0-9._-]+)\$|\1|p"
}
all=$(own)
old=$(own --filter until=48h)
newest=$(echo "$all" | awk -F: '!seen[$1]++')
versions=$(echo "$all" | sed -nE 's/^putgd:([0-9]+\.[0-9.]+)-.*/\1/p' | sort -Vu | tail -n 2)
keep=" $(echo $* $newest) "

removed=0
for image in $old; do
  case $keep in *" $image "*) continue ;; esac
  for version in $versions; do
    case $image in "putgd:$version"-*) continue 2 ;; esac
  done
  # A build that takes everything from the cache leaves an image with its old date.
  [ -z "$(find "$HOME/.lab-images/$image" -mmin -2880 2>/dev/null)" ] || continue
  # Without --force, Podman refuses while a container uses it.
  podman rmi "$registry/$image" < /dev/null > /dev/null || continue
  removed=$((removed + 1))
done
find "$HOME/.lab-images" -type f ! -name lock -mmin +2880 -delete
echo "Removed $removed old images from the builder"
