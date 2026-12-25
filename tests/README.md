# Tests on fresh desktops

`run.sh` starts a new desktop container, installs the put.gd you name, runs one script in it, prints the output and
passes or fails with it. The desktop is on [the wall](../wall/README.md) while it runs, and is gone afterwards.

| Script | What it checks |
| --- | --- |
| [smoke.py](smoke.py) | whole screen and a dragged region by keyboard shortcut, and a screen recording |

A test script runs as the logged-in user when put.gd is ready. Exit code 0 is a pass. It should do what a user does,
or use `putgd-cli`, so that it works for a package and for an AppImage.

## Start one

Not from a workstation: nothing of put.gd's tests runs there. This starts it on `lab72`, which has the cluster's login:

```sh
git archive HEAD charts tests | ssh core@192.168.68.72 'd=$(mktemp -d /var/tmp/lab.XXXXXX); tar -x -C $d
  sudo podman run --rm --network host --security-opt label=disable -v $d:/lab -w /lab \
    -v /etc/rancher/k3s/k3s.yaml:/root/.kube/config:ro docker.io/alpine/k8s:1.37.4 \
    bash tests/run.sh gnome:034de0d0124b putgd:26.1224.11720-nightly-appimage tests/smoke.py; r=$?
  find $d -depth -delete; exit $r'
```

Several can run at once, up to 8 desktops on each worker. `-e NODE=lab71` picks the worker.
The first argument is a tag from `images/build.sh`, the second one from `images/putgd.sh`.
