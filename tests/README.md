# Tests on fresh desktops

[`lab`](../lab) tries your put.gd changes before you commit or push them. Set the [checkout variables](../docs/bug-checks.md#set-up-once) and run from an app checkout or worktree. Shared builds may publish development packages to the internal registry. Use the [private workflow](../docs/bug-checks.md#build-and-run-the-branch) for unpublished changes.

```sh
"$LAB/lab" test                  # build the package, install it on a fresh desktop, run the smoke test
"$LAB/lab" test my_test.py       # run your own script instead; name several to run them at the same time
"$LAB/lab" test --putgd putgd:26.1224.11720-nightly-appimage     # test a package from images/putgd.sh
```

It sends the files as they are now, uncommitted and new ones included, except what Git ignores. Your checkout and its
Git data stay untouched. Nothing is compiled or tested on your own computer. Exit code 0 means everything passed, 1
that a test failed, and 2 that the package did not build or the lab had a problem. All output is kept in
`~/.cache/putgd-lab`.

Several people and agents can use it at once. A build or a desktop that finds no free place waits for one. The desktop
is on [the wall](../wall/README.md) while a test runs, and is gone afterwards.

## Tests

| Script | What it checks |
| --- | --- |
| [smoke.py](smoke.py) | whole screen and a dragged region by keyboard shortcut, and a screen recording |
| [parity.py](parity.py) | ten desktop-readiness checks: GPU video encoding, system sound and virtual microphone, tray host and menu, notifications and keyring, file manager integration, Firefox on screen, AT-SPI, two screens, logout/login survival, and clipboard |
| [mcp_tools.py](mcp_tools.py) | put.gd's own tests of its MCP tools, from the commit of the installed package. For Ubuntu and Kubuntu with the `.deb` |

Run `parity.py` against a desktop image with `./lab test tests/parity.py --desktop NAME --putgd TAG`. It runs all ten
checks before exiting, prints one `ok` or `FAIL` line for each, and exits 1 if any failed.

A test script runs as the logged-in user when put.gd is ready. Exit code 0 is a pass. It should do what a user does,
or use `putgd-cli`, so that it works for a package and for an AppImage.

## Desktop checks on a published build

Run `lab checks` in a clean [test-harness](https://github.com/putgd/test-harness) checkout.
The controller sends the committed driver files and the matching source manifest to each
fresh desktop. Uncommitted changes are excluded.

```sh
cd "$HARNESS"
"$LAB/lab" checks 26.1225.11794-nightly settings_folders.config_file --desktop kubuntu
"$LAB/lab" checks 26.1225.11794-nightly scroll.hotkey_and_drag --desktop kubuntu --package appimage
```

Stage the release packages and matching catalog in the registry with `images/putgd.sh VERSION FORMAT catalog`.
Use a desktop with a checks profile in [lab.json](../lab.json). Tests run in sequence on each desktop.
The results, logs and pictures in `~/.cache/putgd-lab` are private. A `couldnt-run` outcome means the
driver could not judge the behavior. A deliberate `--red` trial must miss the intended assertion.
Neither provides passing evidence.

A measurement needs a machine without other work. An administrator marks it with the taint
`lab.put.gd/quiet=NAME:NoSchedule`, which keeps new jobs away and makes the [idle queue](../nightly/README.md) leave.
`lab checks` with `--node MACHINE --quiet NAME` still starts its desktops there. NAME can have lowercase letters,
digits, dots and hyphens. Jobs that already run on the machine
stay, so check that it is empty first.

[checks.py](checks.py) is the part that runs on the desktop.

## Which desktops and packages

[lab.json](../lab.json) lists the desktops, which package each one installs, and how that package is built. An AppImage
or Nix package is not built here: GitHub's AppImage and put.gd's Nix binary cache (`images/putgd.sh VERSION nix`) can
be tested with `--putgd` (required for `aurora`, `nixos-plasma` and `nixos-hyprland`).

## Builds

[build.sh](../charts/build/build.sh) runs the same commands as put.gd's own CI, in the image that CI uses. If a branch
changes put.gd's build dependencies, that image exists only after CI has run for the branch once.

The following caches apply only to shared builds. Private branch checks start with a disposable filesystem. Four things keep a build short. The first is in the registry. The others
are in `/var/lib/lab/build-cache` on each worker, so a worker's very first build takes long:

- The same files are never built twice. The package from the first time is used again.
- A build starts from the folder of the last good build, so only what changed since then is compiled.
- Files that were compiled for another branch lately on the same worker come from `ccache`.
- The AWS SDK, the Proton helper and ONNX Runtime (for Ubuntu 24.04) are made again only when put.gd's pinned versions
  or the build image change.

Packages built this way are named `dev/putgd:...` in the registry. They go after a week without use.

## The login

`lab` uses `~/.kube/lab-agent`, which [Terraform](../terraform/cluster/runs.tf) writes. It can start and remove jobs in
the namespace `runs` and read their output, and nothing else.

## Isolated fixtures

See [isolating services and test data](../docs/fixture-checks.md) for receiver,
storage, Quick redact and GUI fuzzing requirements and the limits of each check.
