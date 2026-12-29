# Shared by the scripts here. Images are built on a worker and kept in the lab's registry.
registry=localhost:30500
hosts=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")/build/known_hosts # also from a worktree
on_worker=(worker_ssh)

# worker_ssh COMMAND   runs it on the worker. Only a build needs LAB_WORKER_KEY and WORKER; the nightly pushes without them.
worker_ssh() {
  ssh -i "${LAB_WORKER_KEY:?Set it to the private key file for the lab workers}" -o BatchMode=yes -o IdentitiesOnly=yes \
    -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$hosts" \
    "core@${WORKER:?Set it to the address of the worker that builds images}" "$@"
}

# build_and_push NAME:TAG [podman build options]   (a tar of the folder on standard input; FILE is its Containerfile)
build_and_push() {
  local image=$registry/$1; shift
  local guard
  guard=$(cat charts/build/space.sh) && [ -n "$guard" ] || return 1
  "${on_worker[@]}" "set -e
    (set -- podman
$guard
    ) </dev/null
    d=\$(mktemp -d); trap 'rm -r \$d' EXIT; tar -x -C \$d; podman build $* -t $image -f \$d/${FILE:-Containerfile} \$d" || return 1
  kubectl --context lab -n registry get secret registry -o jsonpath='{.data.password}' | base64 -d |
    "${on_worker[@]}" "set -e; auth=\$(mktemp -d); trap 'rm -r \$auth' EXIT # its own login, as other builds may push too
      podman login --authfile \$auth/a --tls-verify=false -u lab --password-stdin $registry >/dev/null
      podman push -q --authfile \$auth/a --tls-verify=false $image"
}
