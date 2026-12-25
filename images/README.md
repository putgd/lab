# Desktop images

Each folder is one desktop as a container image: a real login and no monitor. Its screen is on VNC
port 5900, so [the wall](../wall/README.md) shows it by itself.

| Image | What is in it |
| --- | --- |
| [gnome](gnome/Containerfile) | Fedora 45 (or 44 with `FEDORA_VERSION=44`) with GNOME on Wayland and one 1920x1080 screen |
| [kde](kde/Containerfile) | Fedora 45 with KDE Plasma on Wayland and one 1920x1080 screen |
| [ubuntu](ubuntu/Containerfile) | Ubuntu 26.04 with its GNOME desktop on Wayland and one 1920x1080 screen |
| [kubuntu](kubuntu/Containerfile) | Kubuntu 26.04 with KDE Plasma on Wayland and one 1920x1080 screen |
| [mint](mint/Containerfile) | Linux Mint 22.3 with Cinnamon on X11 and one 1920x1080 screen |
| [aurora](aurora/Containerfile) | Aurora 45 (Universal Blue) with KDE Plasma on Wayland and one 1920x1080 screen, AppImage only |

Nothing in an image may wait for a person. So the user `lab` is logged in from the start, the keyring is open, the
screen never locks, no welcome window or permission prompt opens, GNOME starts on the desktop, and put.gd keeps its
captures in `~/Documents/put.gd` because it has no upload destination.

## Which put.gd

A desktop image holds no put.gd. Each version is a small image of its own with one package in it, and the desktop
installs that package when it starts, before anybody is logged in. An RPM is installed with `dnf`, and a DEB with
`apt-get`. An AppImage goes to `~/.local/bin`, and the desktop logs out and in again once, because GNOME loads its
extension only then.

```sh
images/putgd.sh 26.1224.11720-nightly fedora45 ubuntu26.04 appimage           # a release
images/putgd.sh b0d6bbc4a58f986d7400365a6b99a15703f74f50 fedora45 appimage     # a commit
```

GitHub builds these packages. It has them for every release and for each commit on `nightly` of the last month. For
changes that are not on GitHub yet, [`lab test`](../tests/README.md) builds the package on the cluster instead.

## Build a desktop

```sh
git commit images/gnome                                        # only committed files are built
images/build.sh images/gnome PUTGD_VERSION=26.1224.11720-nightly
```

It builds on `lab66`, pushes to [the lab's registry](http://192.168.68.72:30500) and prints the tag. `PUTGD_VERSION`
only decides which dependencies are downloaded into the image in advance. If a newer put.gd needs more, the desktop gets
it from the network.

## Use one

The chart [charts/desktop](../charts/desktop/values.yaml) describes a desktop: which image, which put.gd, and
optionally a test to run. [Tests](../tests/README.md) use it. A desktop runs only while something uses it, so there are no
permanent ones. To look around on one, start it, open [the wall](../wall/README.md), and delete it afterwards:

```sh
helm template look charts/desktop --set image=kde:TAG,putgd=PUTGD_TAG | kubectl --context lab -n runs create -f -
kubectl --context lab -n runs delete deployment look
```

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
kubectl -n desktops exec deploy/gnome-rpm -- runuser -u lab -- env XDG_RUNTIME_DIR=/run/user/1000 \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus WAYLAND_DISPLAY=wayland-0 HOME=/home/lab \
  putgd-cli operation.recent
```
