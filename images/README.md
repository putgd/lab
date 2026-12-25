# Desktop images

Each folder is one desktop as a container image: a real login, no monitor, put.gd running. Its screen is on VNC
port 5900, so [the wall](../wall/README.md) shows it by itself.

| Image | What is in it |
| --- | --- |
| [gnome](gnome/Containerfile) | Fedora 45 with GNOME on Wayland, one 1920x1080 screen, put.gd's RPM and GNOME extension |

Nothing in an image may wait for a person. So the user `lab` is logged in from the start, the keyring is open, the
screen never locks, GNOME starts on the desktop, and put.gd keeps its captures in `~/Documents/put.gd` because it has
no upload destination.

## Build one

```sh
git commit images/gnome                                        # only committed files are built
images/build.sh images/gnome PUTGD_VERSION=26.1224.11720-nightly
```

It builds on `lab66`, pushes to the lab's registry and prints the tag. Put the tag in
[cluster.auto.tfvars](../terraform/cluster/cluster.auto.tfvars) and apply `terraform/cluster`.
`PUTGD_VERSION` is any [put.gd release](https://github.com/putgd/put.gd-desktop/releases) without the `v`.

## Use one

[desktops.tf](../terraform/cluster/desktops.tf) runs the GNOME desktop that is always on the wall. A pod needs:

- the capabilities `SYS_ADMIN` and `SYS_NICE`. It isn't a privileged container.
- the limit `lab.put.gd/gpu: 1`, or GNOME draws on the CPU.
- memory at `/dev/shm`, and a port named `vnc` for the wall.

More copies: `kubectl -n desktops scale deploy/gnome --replicas=5`. The next `terraform apply` sets it back to one.

A test login: add an `ExternalSecret` that names the fields it needs. Only the `desktops` namespace may ask.

```yaml
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata: { name: s3-login, namespace: desktops }
spec:
  secretStoreRef: { kind: ClusterSecretStore, name: test-logins }
  data:
    - secretKey: accessKeyId
      remoteRef: { key: putgd-lab/test-logins, property: aws.accessKeyId }
```

A command inside the desktop:

```sh
kubectl -n desktops exec deploy/gnome -- runuser -u lab -- env XDG_RUNTIME_DIR=/run/user/1000 \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus WAYLAND_DISPLAY=wayland-0 HOME=/home/lab \
  putgd-cli operation.recent
```
