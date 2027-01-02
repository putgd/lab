# Desktop images

Each folder is one desktop as a container image: a real login and no monitor. Its screen is on VNC
port 5900, so [the wall](../wall/README.md) shows it by itself.

| Image | What is in it |
| --- | --- |
| [gnome](gnome/Containerfile) | Fedora 45 (or 44 with `FEDORA_VERSION=44`) with GNOME on Wayland and one 1920x1080 screen |
| [kde](kde/Containerfile) | Fedora 45 with KDE Plasma on Wayland and one 1920x1080 screen |
| [ubuntu](ubuntu/Containerfile) | Ubuntu 26.04 (`ubuntu`) or 26.10 (`ubuntu2610`) with its GNOME desktop on Wayland and one 1920x1080 screen |
| [gnome-x11](gnome-x11/Containerfile) | Ubuntu 24.04 with GNOME 46 on X11 and one 1920x1080 screen |
| [kubuntu](kubuntu/Containerfile) | Kubuntu 26.04 (`kubuntu`) or 26.10 (`kubuntu2610`) with KDE Plasma on Wayland and one 1920x1080 screen |
| [kde-x11](kde-x11/Containerfile) | Kubuntu 26.04 with KDE Plasma on X11 and one 1920x1080 screen |
| [mint](mint/Containerfile) | Linux Mint 22.3 with Cinnamon on X11 and one 1920x1080 screen |
| [aurora](aurora/Containerfile) | Aurora 45 (Universal Blue) with KDE Plasma on Wayland and one 1920x1080 screen, AppImage only |
| [omarchy](omarchy/Containerfile) | Omarchy 4.6 (Arch Linux) with Hyprland on Wayland and one 1920x1080 screen |
| [debian](debian/Containerfile) | Debian 13 with KDE Plasma on Wayland and one 1920x1080 screen |
| [hml](hml/Containerfile) | Hannah Montana Linux v26.1.1 with the PrettyPink theme, Hannah Montana icons and wallpaper, and KDE Plasma on Wayland at 1920x1080 |
| [neon](neon/Containerfile) | KDE neon User and Unstable (Plasma on Wayland, Ubuntu 24.04 base) and one 1920x1080 screen, AppImage only |
| [budgie](budgie/Containerfile) | Fedora 45 (and Fedora 44 with `FEDORA=44`) with Budgie on labwc Wayland and one 1920x1080 screen |
| [budgie-ubuntu](budgie-ubuntu/Containerfile) | Ubuntu Budgie 26.04 with Budgie on labwc Wayland and one 1920x1080 screen |
| [budgie-x11](budgie-x11/Containerfile) | Ubuntu Budgie 24.04 with Budgie 10.9 on X11 and one 1920x1080 screen |
| [nixos](nixos/Containerfile) | NixOS 26.11 with KDE Plasma 6 (`DESKTOP=plasma`) or Hyprland + Waybar (`DESKTOP=hyprland`) on Wayland and one 1920x1080 screen |

Nothing in an image may wait for a person. So the user `lab` is logged in from the start, the keyring is open, the
screen never locks, no welcome window or permission prompt opens, GNOME starts on the desktop, and put.gd keeps its
captures in `~/Documents/put.gd` because it has no upload destination.

## Tools and drivers in every image

Every desktop image includes these tools and drivers so tests never download anything at run time. Copy
`common/files/` so Firefox gets `/etc/firefox/policies/policies.json` (no first-run page, default-browser prompt or
telemetry notice) and `lab-putgd` enables AT-SPI before put.gd starts.

Take Firefox from the distribution where it ships as a native package. Where the distribution only provides Firefox as a
Snap or Flatpak (Ubuntu, Kubuntu, Aurora), install Mozilla's own Linux package instead (Mozilla's `.deb` on Ubuntu and
Kubuntu; Mozilla's `.tar.xz` archive on Aurora).

Fedora's stock VA-API drivers (`libva-intel-media-driver` on Intel and `mesa-dri-drivers` / `mesa-va-drivers` on AMD)
omit patent-encumbered H.264/HEVC encoding, so put.gd falls back to `openh264enc` there. Ubuntu, Kubuntu, Mint and
Aurora ship H.264 VA-API encoding on both Intel and AMD.

| Need | Commands / modules | Fedora (`dnf`) | Debian / Ubuntu / Mint (`apt`) | Arch (`pacman`) | NixOS (`nixpkgs`) |
| --- | --- | --- | --- | --- | --- |
| VA-API drivers | `vainfo`, Intel & AMD drivers | `libva-utils`, `libva-intel-media-driver`, `mesa-dri-drivers` (`mesa-va-drivers` on F44) | `vainfo`, `intel-media-va-driver`, `mesa-va-drivers` | `libva-utils`, `intel-media-driver`, `mesa` | `libva-utils`, `intel-media-driver`, `mesa` |
| Browser | `firefox` | `firefox` | `firefox` (Mint/Debian) or Mozilla `.deb` (Ubuntu/Kubuntu) | `firefox` | `firefox` |
| Second browser, on the desktops the scrolling checks use | `google-chrome-stable` or `chromium` | Google's `.rpm`, `chromium` on Aurora | Google's `.deb` | `chromium` | `chromium` |
| Audio | `pactl`, `parec` | `pulseaudio-utils` | `pulseaudio-utils` | `libpulse` | `pulseaudio` |
| Media grading | `ffmpeg`, `ffprobe`, `gst-launch-1.0`, `gtksink` | `ffmpeg-free`, `gstreamer1-plugins-good-gtk` | `ffmpeg`, `gstreamer1.0-tools`, `gstreamer1.0-gtk3`, `gir1.2-gstreamer-1.0` | `ffmpeg`, `gstreamer`, `gst-plugins-base`, `gst-plugins-good`, `gst-plugin-gtk` | `ffmpeg`, `gst_all_1.gstreamer`, `gst_all_1.gst-plugins-base`, `gst_all_1.gst-plugins-good` |
| Accessibility | `org.a11y.Bus`, `pyatspi`, `Atspi`, `dbus` | `at-spi2-core`, `gobject-introspection`, `python3-pyatspi`, `python3-dbus`, `python3-gobject` | `at-spi2-core`, `gir1.2-atspi-2.0`, `python3-pyatspi`, `python3-dbus`, `python3-gi` | `at-spi2-core`, `python-atspi`, `python-dbus`, `python-gobject` | `at-spi2-core`, `python3Packages.pyatspi`, `python3Packages.dbus-python`, `python3Packages.pygobject3` |
| Clipboard | `wl-copy`, `wl-paste`, `xclip` | `wl-clipboard`, `xclip` | `wl-clipboard`, `xclip` | `wl-clipboard`, `xclip` | `wl-clipboard`, `xclip` |
| Barcodes | `zbarimg`, `ZXingReader` / `zxingcpp` | `zbar`, `python3-zxing-cpp` | `zbar-tools`, `zxing-cpp-tools` | `zbar`, `zxing-cpp` | `zbar`, `zxing-cpp` |
| OCR (en/de/fr) | `tesseract` | `tesseract`, `tesseract-langpack-deu`, `tesseract-langpack-fra` | `tesseract-ocr`, `tesseract-ocr-deu`, `tesseract-ocr-fra` | `tesseract`, `tesseract-data-eng`, `tesseract-data-deu`, `tesseract-data-fra` | `tesseract` (`eng`, `deu`, `fra`) |
| Python UI & imaging | `PIL`, `PyQt6.QtGui`, `cairo`, `Gtk` 3 & 4 | `python3-pillow`, `python3-pyqt6`, `python3-gobject`, `gtk3`, `gtk4` | `python3-pil`, `python3-pyqt6`, `python3-gi-cairo`, `gir1.2-gtk-3.0`, `gir1.2-gtk-4.0`, `libqt6keychain1` | `python-pillow`, `python-pyqt6`, `python-cairo`, `gtk3`, `gtk4`, `qtkeychain-qt6` | `python3Packages.pillow`, `python3Packages.pyqt6`, `python3Packages.pycairo`, `gtk3`, `gtk4`, `qt6Packages.qtkeychain` |
| Window & session tools | `xdotool`, `xprop`, `xwininfo`, `xrandr`, `gdbus`, `notify-send`, `secret-tool` | `xdotool`, `xprop`, `xwininfo`, `xrandr`, `glib2`, `dbus-tools`, `libnotify`, `libsecret` | `xdotool`, `x11-utils`, `x11-xserver-utils`, `libglib2.0-bin`, `libnotify-bin`, `libsecret-tools` | `xdotool`, `xorg-xprop`, `xorg-xwininfo`, `xorg-xrandr`, `glib2`, `libnotify`, `libsecret` | `xdotool`, `xorg.xprop`, `xorg.xwininfo`, `xorg.xrandr`, `glib`, `libnotify`, `libsecret` |

Desktop-specific requirements:

- **Fedora GNOME** installs `gnome-shell-extension-appindicator` and enables `appindicatorsupport@rgcjonas.gmail.com` in dconf so put.gd has a tray host.
- **KDE Plasma** ensures `pipewire-pulse.service` runs at login (via `plasma-pa` and/or `systemctl --global enable pipewire-pulse.service`) so PipeWire's Dummy Output sink exists before any test connects to PulseAudio.
- **Wayland wlroots desktops** (Hyprland, Budgie) also include `grim` (and `wlr-randr` on Budgie).
- **Budgie on Wayland can't take a second screen reliably.** Its window manager, labwc, stops with `head_send_state: Assertion 'found' failed` within one or two times of switching a screen on, and the whole session ends. It does so without put.gd, without the VNC server, and on both GPUs. So parity check 8 (and 9 and 10 after it) can fail on `budgie`, `budgie44` and `budgie-ubuntu`.

## The screen on port 5900

On GNOME and KDE the picture goes from the desktop's own VNC server through x11vnc to port 5900. Left alone, that pair
gives checks wrong pictures or gets in their way. Each problem has its fix in the images:

| Without the fix | Fix |
| --- | --- |
| Colours are slightly off, because x11vnc asks for a lossy picture. | `lab-lossless-vnc` |
| The first picture after nobody watched is up to 10 seconds old. | `lab-lossless-vnc` keeps one silent viewer connected |
| On KDE the last row and column never change, and now and then a whole window is missing. | `kde/krfb-whole-screen.c` |
| On GNOME the pointer leaves the window under it by itself, because no mouse is plugged in. | the `lab@put.gd` extension |
| On GNOME the viewer joins the next capture anyone starts after a display change, and that capture gets no picture. | `lab-vnc.service` and the extension |

### Extra screens on ports 5901–5905

`omarchy`, `budgie`, `budgie-ubuntu` and `nixos` (`DESKTOP=hyprland`) also run `lab-wall-screens.service`. With one
screen active it sleeps on core `wl_output` events with no extra `wayvnc` processes and port `5909` closed, so
single-screen timing and capture runs do not change (set `LAB_WALL_SCREENS=0` to turn it off completely; the helper
exits with status `78`, which `RestartPreventExitStatus=78` keeps stopped). When two or more screens are active it
serves the extra outputs at `nice +10` on ports `5901`–`5905` and their layout on `5909 /screens.json`. Note that
Budgie on Wayland remains subject to the `labwc` second-screen crash noted above.

KDE and GNOME on Wayland stay on port `5900` only (port `5909` stays closed, so the wall never touches their internal
port `5901`):

- **KDE Plasma on Wayland** (`kde`, `kubuntu`, `debian`, `hml`, `aurora`, `neon`, `nixos` Plasma): KWin does not implement
  `zwlr_screencopy_manager_v1` (so `wayvnc` cannot connect); `krfb` is a single-instance server reading one `krfbrc` with
  no per-output flag or headless portal selector for a second screen, and `krfb-virtualmonitor` creates a new virtual
  output instead of sharing an existing `kscreen-doctor` output.
- **GNOME on Wayland** (`gnome`, `ubuntu`): Mutter does not implement `zwlr_screencopy_manager_v1`, and
  `gnome-remote-desktop-daemon` is a single-instance service with one VNC port in dconf and no per-monitor VNC server mode.
- **X11 desktops** (`gnome-x11`, `kde-x11`, `budgie-x11`, `mint`) already serve the combined root framebuffer across all
  outputs on port `5900` through `x11vnc`.

## Which put.gd

A desktop image holds no put.gd. Each version is a small image of its own with one package in it, and the desktop
installs that package when it starts, before anybody is logged in. An RPM is installed with `dnf`, a DEB with
`apt-get`, an Arch package with `pacman`, and a Nix package by copying its cached store closure into `/nix/store`
and installing it into `/nix/var/nix/profiles/default`. An AppImage goes to `~/.local/bin`, and the desktop logs out
and in again once, because GNOME loads its extension only then.

```sh
images/putgd.sh 26.1224.11720-nightly fedora45 ubuntu26.04 appimage nix        # a release
images/putgd.sh b0d6bbc4a58f986d7400365a6b99a15703f74f50 fedora45 appimage     # a commit
```

GitHub builds these packages. It has them for every release and for each commit on `nightly` of the last month. For
changes that are not on GitHub yet, [`lab test`](../tests/README.md) builds the package on the cluster instead.

## Build a desktop

```sh
git commit images/gnome                                        # only committed files are built
images/build.sh images/gnome PUTGD_VERSION=26.1224.11720-nightly
images/build.sh images/ubuntu BASE="$(cat images/ubuntu/ubuntu2610.base)" PUTGD_VERSION=27.101.13331
images/build.sh images/kubuntu BASE="$(cat images/ubuntu/ubuntu2610.base)" PUTGD_VERSION=27.101.13331
images/build.sh images/nixos DESKTOP=plasma                    # or DESKTOP=hyprland
```

It builds on a worker, pushes to the lab's registry and prints the tag. Set `WORKER` to that worker's address and
`LAB_WORKER_KEY` to the private key file for the workers first; the script says which one is missing. `PUTGD_VERSION`
only decides which dependencies are downloaded into the image in advance. If a newer put.gd needs more, the desktop gets
it from the network.

Ubuntu and Kubuntu default to 26.04. For 26.10 both builds use the same [pinned base](ubuntu/ubuntu2610.base).
The cache step can read an older DEB without downloading the retired `libzxing3` dependency.
The original DEB still has to install at login. On 26.10 use a build with the bundled ZXing reader,
or select the AppImage for older releases such as 27.101.13331.

After the push, [clean.sh](clean.sh) removes our own old images from that worker's disk, not from the registry.
The images in `lab.json`, the newest of each name, put.gd's last two versions and everything from the last two days stay.

## Refresh desktop images

Run this by hand from a clean branch off current `origin/main`. There is no timer. Use the
same worker SSH access and registry push access as `images/build.sh`, the lab context for
reading nightly jobs, the restricted lab agent for smoke, Helm and GitHub CLI. Choose a
quiet period with enough time and worker disk for the batch. The tool checks before each
build and smoke and refuses to start during 12:15–13:10 UTC or while a nightly job is active.
It does not stop a running build when the window starts.

```sh
git fetch origin main
git switch -c refresh-budgie origin/main
report=$(mktemp -d)/budgie
python3 images/refresh.py budgie "$report"
cat "$report/budgie.json"
git apply --check "$report/promotion.patch"
```

Use any desktop key in [lab.json](../lab.json) or `all` for all 22 in sequence. Give every run a
new output directory outside the checkout. The tool selects the newest published nightly once
and checks that the registry has its packages. If one is missing, run the printed
`images/putgd.sh` command first. Omarchy and NixOS use their AppImage checks package.

For each desktop the worker resolves the current manifest digest on the existing release
channel, pulls it again and builds without cached layers. A random 12-digit hexadecimal tag
also goes in the image label. The tool refuses tags already live or in the repository.
A fresh package install follows the distribution's repositories. Aurora keeps the packages
its stable base ships, and Omarchy still synchronizes to its own stable repository and
pinned Arch mirror, including downgrades. NixOS updates nixpkgs once on the existing flake
branch. The two desktops share that lock. Fedora variants keep separate `.base` pins which
`images/build.sh` reads. For a manual rebuild of Neon Unstable use
`images/build.sh images/neon BASE="$(cat images/neon/neon-unstable.base)"` after its first promotion.

The private JSON files include the old and new package inventories, their diff, the nightly
package and the smoke outcome. NixOS reports store paths by package version. Several versions
can coexist. The smoke job runs [the usual shortcuts and recording checks](../tests/smoke.py)
in a fresh desktop with the candidate tag. Nothing is published to evidence. If any step
fails, inspect the private logs and retry with a new directory. No promotion patch is issued
for a partial batch. Leave unused registry tags to retention.

### Promote a passing batch

1. Review the reports and patch. Check the live branch and published nightly are still current
   and the candidate tags are still in Zot. Rerun if stale. Apply the patch with
   `git apply --index "$report/promotion.patch"`, inspect `git diff --cached`, commit and open
   a PR against `main`. Only the patch changes the checkout. Include the version changes and
   smoke result in the PR. Keep raw logs private.
2. Before merging, fetch the published and proposed branches into the Terraform checkout.
   Follow the pin procedure below. Verify both old and proposed tags are in
   `python3 terraform/cluster/desktop-pins.py` output. Check the plan privately and wait for
   an idle registry before applying. Confirm Zot is ready and both tags still pull.
3. After review and merge, retain the previous pins until old jobs drain. Roll back by
   reverting the promotion while the previous tags are still protected. Once obsolete
   branches, worktrees and other pins no longer reference them, replan and apply when idle.
   The 24-hour retention and GC intervals are not a deletion deadline. The latest three
   pushes and layers shared with retained tags can stay longer.

## Hannah Montana Linux

The `hml` image uses the lab's Debian 13 Plasma Wayland setup and the upstream
[v26.1.1 desktop assets](https://gitlab.com/DecaCagle/hannahmontanalinux26/-/tree/26.1.1).
Its release file identifies it as `ID=hml` and reports `VERSION_ID=26.0` and
`DEBIAN_VERSION_FULL=13.5`, as shipped upstream.

Run a private smoke check with a published Debian 13 package:

```sh
./lab test --desktop hml --putgd putgd:VERSION-debian13
```

The desktop appears on the wall while the check runs. The matrix controllers use
the Debian KDE Wayland checks profile for HML. `matrix-weekly` and `matrix-nightly`
pick it up from `lab.json` and report HML in their private summaries. The public
map keeps the Debian KDE Wayland profile for results from Debian itself. The
`nightly` job still uses its explicit ten-desktop list. Refresh HML with
`python3 images/refresh.py hml NEW_REPORT_DIR`. The refresh updates the Debian
base in `images/hml/hml.base` and keeps the upstream HML revision pinned in
`images/hml/import-theme`.

## Keeping a desktop image

The registry keeps the last three pushes to each desktop repository, anything pushed in the past day and
each tag pinned by [Terraform](../terraform/cluster/registry.tf). The pins include every desktop in
[lab.json](../lab.json), including both variants when they share a repository. Terraform also reads
the published list, unmerged branches and the worktrees of the lab checkout where it runs.

After testing a new image, change its tag in `lab.json`. Before publishing the change, fetch the lab
branches, run `terraform init` and `terraform plan` in `terraform/cluster`, and apply the updated registry
settings when no build or test is using the registry. Check the plan first. Changing the pins restarts
the registry. Zot reads the pins at deployment, so editing `lab.json` alone does not protect a new tag
indefinitely. Zot reclaims unreferenced layers during garbage collection.

When adding a new desktop repository such as `hml`, run the registry plan from a checkout whose
`lab.json` includes that desktop. The pin scanner reads other refs for tags, and Terraform creates retention
rules for the repository names in its own checkout. Verify the new tag and repository rule in the private plan
before coordinating a rollout in an idle registry window.

The NixOS build packs the store paths shared by Plasma and Hyprland together, then adds the large
packages unique to the desktop and a final layer for its configuration and small outputs. In a test
on 2026-12-25 the desktops shared 2.28 GB of compressed packages. A one-line comment change in the
installed Hyprland configuration added 6.58 MB. A package update can change the large layers too.

Both desktops passed smoke and all ten parity checks with the native Nix package from
`26.1224.11720-nightly`. With the `26.1225.11794-nightly` AppImage on the Intel worker, both the
previous and layered images passed smoke and nine parity checks. Recording used the software encoder.

## Use one

The chart [charts/desktop](../charts/desktop/values.yaml) describes a desktop: which image, which put.gd, and
optionally a test to run. [Tests](../tests/README.md) use it. A desktop runs only while something uses it, so there are no
permanent ones. To look around on one, start it, open [the wall](../wall/README.md), and delete it afterwards:

```sh
helm template look charts/desktop --set image=kde:TAG,putgd=PUTGD_TAG | kubectl --context lab -n runs create -f -
kubectl --context lab -n runs delete deployment look
```

A test login: add an `ExternalSecret` that names the fields it needs. Only `desktops`, `nightly` and `nightly-providers` may ask.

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
