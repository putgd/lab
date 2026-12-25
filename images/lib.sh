# Shared by the scripts here. Images are built on a worker and kept in the lab's registry.
registry=localhost:30500
hosts=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")/build/known_hosts # also from a worktree
on_worker=(ssh -i ~/.ssh/awskey_110724 -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes
  -o UserKnownHostsFile=$hosts "core@${WORKER:-192.168.68.66}")

# build_and_push NAME:TAG [podman build options]   (a tar of the folder on standard input; FILE is its Containerfile)
build_and_push() {
  local image=$registry/$1; shift
  "${on_worker[@]}" "set -e; d=\$(mktemp -d); trap 'rm -r \$d' EXIT; tar -x -C \$d; podman build $* -t $image -f \$d/${FILE:-Containerfile} \$d"
  kubectl --context lab -n registry get secret registry -o jsonpath='{.data.password}' | base64 -d |
    "${on_worker[@]}" "podman login --tls-verify=false -u lab --password-stdin $registry >/dev/null || exit 1
      podman push -q --tls-verify=false $image; r=\$?; podman logout $registry >/dev/null; exit \$r"
}
