# Lab plan, part 1: from two old installs to a k3s cluster

Status: draft, 2026-12-24. The state bucket exists and the USB installer has passed its
rehearsal in virtual machines. Both machines are installed:
k72 runs as `lab72`, the k3s server, and nixos66 as `lab66`, the first worker. This part is finished.
The second worker, `lab71` (the old aurora-amd), was installed the same day, see part 3.

This part ends with one USB stick that installs k72 as the k3s server and nixos66 as the first worker, with
everything described in this repository. What runs on the cluster comes in part 2.

## Decisions

| Question | Choice |
| --- | --- |
| OS on every machine | Fedora CoreOS, stable stream |
| Kubernetes | k3s, pinned version, one server |
| k3s server | k72, takes no test jobs |
| First worker | nixos66 |
| Infrastructure as code | Terraform for everything, plus Butane files for the machines |
| Not used | Ansible, Packer, a custom OS image |

### Why Fedora CoreOS and not Debian

Debian 13 was the first idea. It loses because of the "everything is code, no Ansible" rule. A Debian installer
sets a machine up once, and after that something has to log in and keep it correct. That something is Ansible or
our own scripts.

Fedora CoreOS is built for this case:

- One file describes the whole machine: users, SSH keys, files, services. The machine applies it on first boot.
  Terraform can write that file.
- The system itself is read-only and updates as one image, so machines don't drift apart.
- Its own installer tool makes an unattended USB image. We don't have to take an installer ISO apart.
- It already contains the Intel and AMD GPU drivers and firmware. Checked in the stable image `45.20261201.3.2`,
  kernel 7.3.6. On both machines the network card and the Intel GPU were found without any extra setup.

Changing a machine's install config means reinstalling it. Preserve the work and state from each old builder
before its first CoreOS install. Routine cluster jobs, GPU access and k3s upgrades go through Kubernetes.

### The alternative worth knowing about: Talos

Talos Linux fits "all Terraform, nothing custom" even better. It has an official Terraform provider, and it has no
shell or SSH at all. It isn't k3s, though: it runs standard Kubernetes. And without SSH, debugging a broken machine
is harder. This plan keeps k3s. If we would rather have Talos, the time to switch is before the USB is built.

## How it works

```
Terraform ──> one config per machine ──> USB image ──> k72 installs ──> nixos66 installs and joins
    │                                                        │
    └── state in a private S3 bucket                         └── Terraform then manages what runs on the cluster
```

### Repository layout

```
terraform/
  state/       the private bucket that holds Terraform's state (exists)
  machines/    machine list, tokens, host keys, and the config each machine boots with (written)
  secrets/     the secret in AWS that holds the test logins; its value is set in the AWS console
  cluster/     what runs on Kubernetes: the image registry, the wall and the desktops (part 2, started)
usb/
  build.sh     runs the official CoreOS tool to make the image (written)
  pick.sh      runs on the stick: which machine is this? (written)
lab            the command that builds and tests a working folder of put.gd on the cluster
lab.json       which desktops and packages there are
charts/        a desktop with one version of put.gd, always on or for one test; and a package build
tests/         tests that run on such a desktop
wall/          the wall: live desktops, machine health and cluster state
images/        desktops as container images, and the script that builds every image
docs/
```

Separate Terraform folders, because the cluster can't be managed before it exists, and a mistake in one
shouldn't be able to touch another.

### Terraform providers

| Provider | Used for |
| --- | --- |
| `poseidon/butane` 0.15.0 | turns the readable machine file into what CoreOS boots, and rejects mistakes |
| `hashicorp/random` | the k3s join tokens |
| `hashicorp/tls` | each machine's SSH host key, so we know it before first boot and never trust an unknown key |
| `hashicorp/aws` | the state bucket |
| `hashicorp/kubernetes` | what runs on the cluster |

### What a machine's config contains

The whole file is [machine.bu](../terraform/machines/machine.bu). The main parts:

```yaml
variant: fcos
version: 1.5.0
storage:
  files:
    - path: /usr/local/bin/k3s                # official binary, pinned version, checksum verified
      mode: 0755
      contents:
        source: https://github.com/k3s-io/k3s/releases/download/v1.37.4%2Bk3s1/k3s
        verification: { hash: sha256-ad6b0a99... }
    - path: /etc/rancher/k3s/config.yaml      # server or worker settings and the join token
      mode: 0600
systemd:
  units:
    - name: k3s.service                       # k3s's own service file, "server" or "agent"
      enabled: true
```

It also sets the machine's name, SSH key, SSH host key and update window. Adding a machine later means one more
entry in the [machine list](../terraform/machines/lab.auto.tfvars).

- **Server:** jobs are kept off it with the standard control-plane taint. Traefik and k3s's load balancer are off,
  because nothing here serves web traffic.
- **Worker:** gets a token that can only join workers, not the server's own token.
- **Network:** both machines get their current addresses from DHCP, `.72` and `.66`. The worker finds the server by
  address, so the router needs a fixed reservation for both.
- **OS updates:** CoreOS updates itself and reboots. That is limited to a weekly window, with the server and the
  workers on different days. The times are set in the machine list.
- **k3s upgrades:** the version is one value in Terraform. Part 2 adds Rancher's upgrade controller, which reads the
  same value, so an upgrade doesn't need a reinstall.
- **SELinux:** stays on for the host. k3s runs without its own SELinux policy, which is its default. The policy needs
  an extra package, and CoreOS discourages adding packages.

### Secrets

This repository is public, so these never go in it:

- **Terraform state.** It contains the join tokens and SSH host keys. It lives in a private, encrypted, versioned S3
  bucket with Terraform's built-in locking.
- **The USB image and the stick.** They contain the same secrets. The image is built in an ignored folder. Erase the
  stick when both machines are up.
- **Network addresses.** Put each card address in the `macs` map in the untracked `macs.auto.tfvars` on the
  workstation. For entries without an inline IP, add the router reservation to `reserved_ips` in the same file.
  `ip link` shows the card address if the file is lost.
- **The cluster login (kubeconfig).** It was copied once from lab72 over SSH to `~/.kube/config` on the workstation, as
  the context `lab`.

Pull requests from the public must never run on this cluster. GitHub's own runners keep that job.

## The USB stick

One stick does both machines.

### What it does

1. The machine boots the stick. Nobody has to press anything after that.
2. `pick.sh` compares the machine's network card with the machine list and selects that machine's config and disk.
3. **If it doesn't know the machine, it stops and erases nothing.** The stick can't wipe the workstation or a laptop
   by accident.
4. **If CoreOS is already on that disk, it also stops.** A stick left plugged in can't reinstall in a loop.
5. Otherwise it erases the disk, installs, and reboots into the new system.
6. First boot downloads k3s, checks it and starts it. k72 becomes the server; nixos66 joins it.

`pick.sh` is the only custom logic in the install, about 30 lines with its comments. It uses a documented hook of the
CoreOS installer (`--pre-install`).

Keep the tracked `stick` set empty in the [machine list](../terraform/machines/lab.auto.tfvars). Once Patrick clears
a worker, pass only its name at apply time, for example `-var='stick=["lab70"]'`. After the worker joins, apply with
the default empty selection and clear the rendered installer files and USB stick.

### Making it

On the workstation. Terraform and Podman are already installed, and the CoreOS tool runs from its official container.

1. `terraform -chdir=terraform/machines apply` creates the tokens and machine configs.
2. `usb/build.sh` downloads the CoreOS live image, verifies its signature and builds `build/lab.iso` with
   `coreos-installer iso customize`.
3. Find the stick with `lsblk`. Check that it is a USB device and that its model and size match. It needs about 2 GB,
   and everything on it is lost.
4. Write the image with `dd`, read it back and compare.

The stick we use is the 29 GB PNY one that is plugged into nixos66. It holds only the old NixOS installer and may be
erased. It can be written right there: the workstation sends the image over SSH straight to the stick, so no copy
with secrets stays on nixos66's disk.

**Write it last, when the machine is cleared for erasing, and pull it out right after.** From then on the stick erases
that machine without asking.

### Using it

1. Move the stick from nixos66 to k72. While its old system still runs, set the next boot to USB over SSH with
   `efibootmgr --bootnext`. If the firmware ignores that, press F12 at the Lenovo logo.
2. Reboot. **Pull the stick when the installer restarts the machine.** If it stays in, the machine may start from it
   again. The stick then refuses to reinstall and waits, so nothing is lost, but the new system doesn't start.
3. Check that the k3s server is ready.
4. Move the stick back to nixos66, write it again for that machine, and do the same there (F12 at the Dell logo if
   needed). Check that it joined.

## Before a machine is erased

Patrick approved wiping f44 first and d69 second on 2026-12-29 after saving the agreed files. Ask for his
final go for each install after checking that no session is still using the machine.

The private preservation set contains the selected scroll replay inputs, unpublished Git work and source changes,
earlier builders' Git and keep archives, text results and recovery indexes, and the old Aurora map archive.
Keep the copies and their SHA-256 manifests on separate workers. Patrick approved retiring the remaining data and
old workloads, including the VM disks, old Proton keep-alive and package-sharing demo. The cluster uses its own
provider sessions and publisher.

## Order of work

1. **State bucket.** Done: `terraform/state`.
2. **Machine configs and USB image.** Done: `terraform/machines` and `usb/`.
3. **Rehearse in virtual machines.** Done on 2026-12-24, on f44, with three throwaway VMs and the same code:

   | Check | Result |
   | --- | --- |
   | A machine that isn't in the list | refused with a message; its disk was byte for byte the same afterwards |
   | Server and worker | both installed with no key pressed |
   | Stick left in after the install | refused on the second boot, no reinstall |
   | First boot without the stick | both nodes ready after about a minute, SSH host keys as expected |
   | Six test jobs | all ran on the worker, none on the server; cluster DNS, internet and the API answered |
   | Restart of both machines at once | both came back, and six more jobs ran |

4. **k72.** Done on 2026-12-24. It installed from the stick and came up as `lab72`: k3s ready, closed to test jobs, no
   failed services, SELinux on, GPU present. About three minutes passed between the installer's restart and the first
   start from its own disk, most likely because the stick was still in. It starts in legacy BIOS mode, not UEFI, which
   CoreOS supports. One k3s add-on, `helm-install-gateway-api-crd`, waits until there is a worker to run on.
5. **nixos66.** Done on 2026-12-24. It was back as `lab66`, joined to the cluster, 13 minutes after the restart into the
   stick. The stick stayed in the whole time, and the machine still started from its own disk, because the stick had
   been moved to the end of the firmware's boot order first. Do that on the other machines too.
6. **Prove it.** Done on 2026-12-24. Six test jobs all ran on `lab66`, with cluster DNS and internet. A container on it
   opened the Intel GPU (UHD Graphics 770, OpenGL 4.6). That container was privileged; sharing the GPU properly is
   part 2. After a restart `lab66` was back with k3s running in 33 seconds, and six more jobs ran. The stick and the
   image with the secrets are erased.

If k72 dies later, reinstall it from the stick and apply Terraform again. Workers must then be reinstalled too,
because a new server has new certificates. That is the price of one server instead of three.

## Not proven yet

- lab66's Wi-Fi and Bluetooth. CoreOS doesn't have their firmware. The lab uses the network cable, so this is fine.

## Later parts

- **Part 2, the cluster.** Running since 2026-12-24:
  - **The wall**, on port 30080 of every machine. It replaces the display wall and the health monitor that ran on the
    workstation, adds a cluster page, and shows every test pod that has a port named `vnc`. See
    [wall/README.md](../wall/README.md).
  - **An image registry**, on port 30500 of every machine. Anyone on the network can pull from it; pushing needs a
    password. Packages built from a working folder go after a week without use. The registry keeps
    [pinned and recent desktop images](../images/README.md#keeping-a-desktop-image). The release packages,
    wall and nightly images stay.
  - **Twenty-two desktops**: GNOME, KDE Plasma, Cinnamon, Budgie and Hyprland, on Fedora 44 and 45,
    Ubuntu 24.04, 26.04 and 26.10, Kubuntu 26.04 and 26.10, Mint, Debian 13, KDE neon, Aurora, Arch with Omarchy, and NixOS, with Wayland and
    X11. See [images/README.md](../images/README.md). They ask for nothing.
  - **Any version of put.gd.** A desktop installs the RPM, DEB, Arch package, Nix package or AppImage it is given when
    it starts: a release, or any commit that GitHub has built packages for.
  - **Tests that pass or fail by themselves.** One command starts a fresh desktop, installs that put.gd, runs a script
    and returns its result. The smoke test takes about 30 seconds. The parity test, about a minute, checks that a
    container has what put.gd's checks used from the old machines: a GPU encoder, sound and a microphone, a tray,
    notifications and a keyring, a second screen, logging out and in, and more. See [tests/README.md](../tests/README.md).
  - **Changes that are not on GitHub yet.** `lab test` in a put.gd worktree sends the files as they are, builds the
    Fedora RPM on the cluster and runs the smoke test with it. A build starts from the last one, so it only compiles
    what changed. Builds and desktops spread over the workers, and each worker keeps its own build cache. The command
    uses its own login that can start jobs in one namespace and see no secrets.
  - **GPU sharing.** Up to 8 containers per worker use its GPU at once, without being privileged.
  - **Desktop checks.** [lab checks](../tests/README.md) runs put.gd's own checks on a release with the driver
    from a committed [test-harness](https://github.com/putgd/test-harness) checkout. The [nightly controller](../nightly/README.md) runs the local checks on ten desktops
    from inside the cluster. Both trials on 2026-12-25 with the corrected driver passed all 120 checks.
    The second run took 17 minutes without a retry. Kubernetes took over the public report at 12:30 UTC daily.
    The cutover run of 26.1225.11794-nightly passed all 120 checks after one retry on Aurora, both long
    recording checks and all six live destinations.

  - **Test logins.** External Secrets can deliver selected fields from the test-login secret to
    `desktops`, `nightly` and `nightly-providers`. A separate Secrets Manager entry holds the three
    drive sessions. One private Mint desktop at a time can check them out. The transfer helper verifies
    write-back before accepting the result. See the [renewal and recovery instructions](../nightly/README.md).

  Still to do are checks for each new commit on nightly, the remaining desktop checks (part 4) and k3s upgrades.
- **Part 3, the other four machines:** same stick, more entries in the machine list.
  - **aurora-amd is now `lab71`,** installed on 2026-12-24 after Patrick's go. It restarted into the stick before the
    planned one-time boot entry was set, and before the stick's checksum had been checked on that machine. The
    checksum matched afterwards. Its first start from its own disk was at 8:21 PM Central.
  - Seen on `lab71`: Ready in the cluster, no failed services, SELinux enforcing, CoreOS 45.20261201.3.2, k3s
    v1.37.4+k3s1, the AMD Radeon 740M as `/dev/dri/renderD128`, and the `gpu` pod offering 8 shares. Three test jobs
    on it reached cluster DNS, the internet and the API. After one restart, with the stick still in, it was Ready
    again in under a minute, from its own disk.
  - The USB entry is at the end of its boot order, apart from the firmware's own CD, removable and network entries.
    The first 1 GiB of the stick is zeroed. The stick is still plugged into `lab71`.
  - **Its network link still runs at 100 Mbit.** Its card offers gigabit and the other end offers only 10 and 100, so
    check the cable first, then the switch or router port. It slows `lab66` as well: while `lab71` downloads from the
    registry, the switch makes `lab72` pause, and `lab66` drops from 116 to 13 MB/s.
  - The old Aurora builder's map results and scripts were archived on f44. Preserve that archive before retiring
    f44.
  - **m74 is now lab74.** The registry moved to its 1 TB SSD. The service still answers on port 30500
    on every node. All 118 tags matched after the move. The old volume on lab72 was released.
  - **Install f44 as `lab70` first.** The pinned CoreOS ISO has a legacy BIOS boot entry. Its live and
    installed initramfs both contain the `ax88179_178a` USB Ethernet driver. Keep the adapter connected and
    confirm its router reservation. If the onboard card also appears, the installer still looks for the registered USB MAC. To use
    the onboard card instead, update the reservation and the private machine inputs before rebuilding the stick.
  - **Install d69 as `lab69` second.** It uses the onboard gigabit card and boots in UEFI mode. Lab72 owns the
    [package publisher](../jobs/signer/README.md), its signing access and its repository volume. The public
    [December 28 nightly receipt](https://pkg.put.gd/receipts/v26.1228.11926-nightly.json) records a successful
    publication. The old signer, archive and raw backup timers are disabled. The cluster nightly has its own
    evidence deploy access and runs the anonymous Imgur check. Before retiring d69's frozen rollback copy,
    verify a [private S3 copy of the current publisher state](../jobs/signer/README.md#back-up-current-publisher-state).
  - Add both MACs and router reservations to the untracked machine inputs. Keep the tracked `stick` set empty.
    For each approved install, build the stick with only the selected worker, then have Patrick choose USB from
    that machine's boot menu. Pull the stick when the installer restarts it.
  - **Wall cutover.** After `lab70` is Ready, remove only the old f44 entry from the
    [wall's builder list](../terraform/cluster/cluster.auto.tfvars). After `lab69` is Ready, remove only the old
    d69 entry. Apply the reviewed change with `terraform -chdir=terraform/cluster apply` and confirm the wall
    shows the new node and has stopped polling the old desktop after each change.
- **Parity check, 2026-12-25:** the smoke test and the ten checks in `tests/parity.py` ran on all 19 desktops, on both
  machines. 75 of the 76 runs passed. Budgie on Ubuntu failed on `lab66`, because its window manager crashes when a
  second screen is added. The whole set takes about seven minutes per machine.
- **Disks, 2026-12-31:** old images had filled `lab66`'s disk to 71 percent. Now each image push also
  [removes our own old ones there](../images/README.md#build-a-desktop).
- **Part 4, switching over:** run old and new checks side by side, then retire the VMs and desktop locks. On 2026-12-25
  three short trials ran put.gd's own checks in these containers, on branches that were not pushed:

  | Checks | Ran | Outcome |
  | --- | --- | --- |
  | Map recipes | about 60 runs on KDE, Mint, GNOME and Omarchy | most passed, and a deliberate break was caught |
  | Install, update and login checks | 19 passed on Ubuntu, Fedora and KDE | a clean desktop takes seconds, a VM took minutes |
  | Nightly check | 10 of its checks on Kubuntu, Aurora and Ubuntu | all 30 passed, with no assertion changed |

  None of them found a bug in put.gd. The checks themselves mostly stay as they are. What changes is the layer that
  started VMs, logged in over SSH and held desktop locks: a small one that talks to a container replaces it.

  What a container can't do, and what to do instead:

  - **The picture on a real monitor.** These screens are virtual, so nothing here tests a display cable or panel.
  - **Changing the clock.** Containers share their machine's clock. One check moves it 16 minutes on, past the first
    look for an update. It can wait those minutes instead.
  - **Text consoles.** The one check that switches to one can run Sway without a screen instead.
  - **Input through `/dev/uinput`.** Such a device belongs to the whole machine. The scrolling checks use the desktop's
    own remote control instead, and run in containers since 2026-12-25.
  - **Fractional scaling on X11 (Mint).** The X server's dummy display can't do it. The kernel's virtual display driver
    (`vkms`) might.
  - **Snap.** Kubuntu's Firefox is Mozilla's DEB here.
  - **A second screen on Budgie with Wayland.** Its window manager crashes, see [images/README.md](../images/README.md).

## Sources

- [Customizing a CoreOS install](https://coreos.github.io/coreos-installer/customizing-install/)
- [CoreOS updates](https://docs.fedoraproject.org/en-US/fedora-coreos/auto-updates/)
- [k3s configuration](https://docs.k3s.io/installation/configuration) and
  [requirements](https://docs.k3s.io/installation/requirements)
- [Terraform Butane provider](https://github.com/poseidon/terraform-provider-butane)
- [Talos](https://docs.siderolabs.com/)
