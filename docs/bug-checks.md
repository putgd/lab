# Check a bug fix on Kubernetes

Start from the issue. Record the app revision, desktop, display protocol, package, input steps and the visible difference that would prove the fix. Use made-up data in a fresh session. Keep the failed baseline even when the branch passes.

For a walkthrough without a reported defect, use the recipe's own assertion. A passing pair proves that the workflow ran on both builds. It cannot demonstrate a bug fix by itself.

## Set up once

Use a workstation with Git, Python 3, Helm, kubectl, jq and the lab's restricted agent configuration. The [agent role](../terraform/cluster/runs.tf) is limited to the runs namespace. Use the provisioned login. No administrator context, registry credentials or provider session is needed.

From your **app branch**, set the three checkout locations. These examples assume sibling repositories. Adjust the paths to the lab and harness if your worktree is elsewhere. Use the nightly pin for ordinary checks. [Comparisons](#compare-nightly-and-a-branch) use a separate clean checkout. Never switch another worker's branch.

```sh
APP=$(git rev-parse --show-toplevel)
LAB=$(cd ../lab && pwd)
HARNESS=$(cd ../test-harness && pwd)
git -C "$APP" fetch origin nightly
git -C "$APP" status --short
git -C "$LAB" status --short --branch
PIN=$(cat "$LAB/nightly/harness.rev")
git -C "$HARNESS" fetch origin trunk
git -C "$HARNESS" rev-parse HEAD
printf 'Expected harness %s\n' "$PIN"
```

If the harness commit differs, make a separate checkout. The directory must be new. Keep the original checkout unchanged.

```sh
CHECKOUT=$(mktemp -d)
git -C "$HARNESS" worktree add --detach "$CHECKOUT/harness" "$PIN"
HARNESS="$CHECKOUT/harness"
git -C "$HARNESS" status --short --branch
```

Review changed, staged and untracked files before sending a working tree. The lab includes all of them except ignored files. Keep unrelated work and credentials out. Use a full commit SHA to ignore working changes. The source report distinguishes the branch head, snapshot commit and tree. A dirty snapshot does not prove that a published build passed.

## Test the code first

Run from the app checkout. Only the controller runs locally. Choose a focused target from the app's CMake registrations. For example, this runs one scrolling test with the normal build and then with Clang AddressSanitizer and UndefinedBehaviorSanitizer.

```sh
cd "$APP"
"$LAB/lab" verify unit --target test_scroll_tracker --test scroll_tracker_contract_kwin
"$LAB/lab" verify sanitizers --target test_scroll_tracker --test scroll_tracker_contract_kwin
```

Omit both selectors for a complete dev preset or the default sanitizer contract preset.

To exercise process communication under CPU load, use the same private dev build. From the app checkout, run one of these commands.

```sh
"$LAB/lab" verify stress                                  # Current files
"$LAB/lab" verify stress --commit "$(git rev-parse origin/nightly)"  # Last fetched nightly
```

The [nine CTest cases](../charts/build/stress-tests.txt) cover capture, session and UI communication, local sockets, settings reload, history and storage. Six load workers share the pod’s six CPUs with CTest during the test phase. Each case runs up to ten times and stops on its first failure. The job also fails if a worker exits early, the report is missing or invalid, or a case is missing, duplicated, skipped or unexpected. The check uses the app’s stock capture fixture and covers no live account or physical desktop.

Use the following command for the four Python groups, release, lab, Proton and evidence. It attempts each group even if another fails. These groups do not include every standalone desktop recipe test.

```sh
"$LAB/lab" verify contracts
```

The controller prints the job and private log location. Keep the first failing test name and the relevant assertion. A missing dependency, resource timeout or skipped test is not a pass. Check the hosted CI result separately.

### Read a weekly stress failure

The [weekly-stress CronJob](../terraform/cluster/weekly-stress.tf) in `nightly` is **suspended** in Terraform. Its Wednesday 03:00 UTC schedule requires separate activation. Overlapping runs are forbidden. Each start fetches the lab’s `main` and the app’s `nightly`, then sets `LAB_WEEKLY_STRESS=1` and runs `verify stress --commit` with the full app SHA. The manual commands above leave the schedule and weekly reports alone.

On failure the weekly controller logs a sanitized summary and tries to save it with the app commit in `runs`. Only known test names and fixed diagnostics appear in the summary. Raw output stays private. Up to two reports survive job cleanup in ConfigMaps labeled `app=weekly-stress`. The controller fills an empty slot first. When both are full, it deletes and recreates the older one by creation time. It refuses to replace an unrelated ConfigMap. A successful run leaves both slots alone.

The restricted agent can read each ConfigMap by name. It cannot list ConfigMaps or read the controller logs in `nightly`. To see the time, commit and summary for each saved failure, run the following command.

```sh
for name in weekly-stress-failure-0 weekly-stress-failure-1; do
  kubectl --kubeconfig "$HOME/.kube/lab-agent" -n runs get configmap "$name" --ignore-not-found -o json |
    jq -r 'select(.metadata.labels.app == "weekly-stress") | .metadata.creationTimestamp, .data.commit, .data.summary'
done
```

Use the timestamp to identify the newest report. An empty result does not prove a pass. If the controller cannot save a report, it logs `could not retain the failure report` and exits with status 2.

## Find the desktop and recipe

Use the short desktop key for the lab and the full profile for the planner. Both come from [lab.json](../lab.json). The following example tests **Settings → Show in folder** on Kubuntu. Change the search term to a word from the issue. Check the recipe's assertions in the [driver](https://github.com/putgd/test-harness/tree/trunk/tools/lab/surface_driver/recipes) before relying on it.

```sh
cd "$HARNESS"
DESKTOP=kubuntu
PROFILE=$(jq -er --arg d "$DESKTOP" '.desktops[$d].checks' "$LAB/lab.json")
python3 -B suite_plan.py --desktop "$PROFILE" --tier commit --seed 0 |
  jq -r '.recipes[] | select(.category=="local") | [.id, (.interactions|join(","))] | @tsv' |
  grep -i folder
RECIPE=settings_folders.config_file
```

Only an exact local recipe or a comma-separated list of distinct local IDs is allowed for private builds. Check each profile independently. If a recipe doesn't cover the issue, add a focused check in the harness. A different passing interaction cannot close the bug.

## Run a gated check by name

A gated check stays out of the automatic rotation. Read its requirements first. Private branch checks accept only local recipes. The following checks use a published nightly in a fresh container and a simulated update feed. They need no live destination. Do not use a provider or destructive test this way.

Use a separate checkout for the update recipes if the earlier harness pin predates [the update checks](https://github.com/putgd/test-harness/pull/12). The example fixes the harness and build to a tested pair. Substitute a newer verified pair if the images have expired.

```sh
UPDATES=$(mktemp -d)
git -C "$HARNESS" worktree add --detach "$UPDATES/harness" 766d0d166469e69097fe6b4223c8be55adbf8843
cd "$UPDATES/harness"
VERSION=26.1225.11794-nightly
"$LAB/lab" checks "$VERSION" update_browser.update_links,update_browser.update_notification \
  --desktop kubuntu --package appimage --minutes 75
```

Use `--desktop gnome44` for Fedora 44 GNOME. The test opens the release and download links and clicks the update banner. Check each result independently. It does not establish unattended delivery after a day.

For the native Arch package, use the lab version with [Omarchy repository setup](https://github.com/putgd/lab/pull/30). Check that the displayed command matches the clipboard. Never run the update command in the test.

```sh
"$LAB/lab" checks "$VERSION" update_buttons.open_updater --desktop omarchy --package archlinux
cd "$HARNESS"
```

## Build and run the branch

Return to the pinned harness checkout after any optional update checks. This single command builds your app snapshot and matching UI catalog in the cluster, transfers them privately and installs the package in a new desktop. It does not publish the package. The desktop deadline starts separately from the build.

```sh
cd "$HARNESS"
"$LAB/lab" checks --source "$APP" "$RECIPE" --desktop "$DESKTOP"
```

For an exact commit, supply `--commit` with the full local app SHA. To check an open, trusted product pull request, use `--pr` and the pull request number instead. An issue number is not a pull request number.

For multiple desktops, repeat the desktop flag in **one invocation**. Ubuntu and Kubuntu share a native package, so this builds once. Use this instead of starting an identical check twice.

```sh
"$LAB/lab" checks --source "$APP" --commit "$(git -C "$APP" rev-parse HEAD)" \
  "$RECIPE" --desktop kubuntu --desktop ubuntu
```

Private source checks require a native package the lab builds. For an AppImage, Omarchy (Arch Linux) or NixOS desktop, follow the [published build instructions](../tests/README.md#desktop-checks-on-a-published-build). Record the actual package tested. Never present a published package as your unpublished branch.

## Compare nightly and a branch

Run this **instead of** the single desktop command. Keep the app branch unchanged. The controller resolves the app's `refs/remotes/origin/nightly` once, builds that baseline, then snapshots the branch. Both runs use the same harness, desktop profile, worker, package format and recipe in fresh sessions.

The nightly pin `8c38027` ignores `comparisonTheme`. Use a harness with [comparison support](https://github.com/putgd/test-harness/pull/45) so each side records its dark theme and assertion steps. The private worktree below leaves `nightly/harness.rev` unchanged.

```sh
COMPARE_REV=dc84b7d3cc23faaef6f55ee1759b74e5faa3a272
COMPARE_DIR=$(mktemp -d) &&
git -C "$HARNESS" worktree add --detach "$COMPARE_DIR/harness" "$COMPARE_REV" &&
(
  cd "$COMPARE_DIR/harness" &&
  python3 -B "$LAB/compare.py" --source "$APP" --desktop "$DESKTOP" \
    --recipe "$RECIPE" --frame 01-folder.png
)
```

`01-folder.png` shows the open folder in the Kubuntu `settings_folders.config_file` example. For another check, omit `--frame` or name the exact picture. An explicit filename must appear at the same step on both sides. The controller never substitutes another frame.

Without `--frame`, a failure paired with a pass needs a unique match for the failed interaction. The filenames can differ. A failure paired with `couldnt-run` has no match. Otherwise the controller tries the first shared numbered action, skipping `before` and `after`.

The command prints the private manifest path at startup. Wait for it to finish before reading the final verdicts and matched frame. Confirm the baseline SHA in the manifest, then check the branch revision, the shared action and the files alongside it.

```sh
read -r -p 'Comparison manifest: ' REPORT
jq '{baseline,harness,desktop,package,node,recipe,frame,before,after,problem}' "$REPORT"
PAIR=$(dirname "$REPORT")
if jq -e '.frame and .before.picture and .after.picture' "$REPORT" >/dev/null; then
  sha256sum "$PAIR/before.png" "$PAIR/after.png"
else
  jq '{problem, before: .before.result, after: .after.result}' "$REPORT"
fi
```

If the manifest lists a pair, open both pictures in a trusted private viewer and look for the expected change. If you need OCR, run it in a private lab pod. Never run OCR on the workstation. File hashes alone cannot verify the visible change.

Read both results in the manifest. The comparison directory keeps each side's logs and receipts.

- `0` — Both checks passed and the controller saved a pair. Inspect it to judge the change.
- `1` — At least one check returned `failed` or `couldnt-run`, with or without a pair.
- `2` — Setup, controller or evidence integrity errors take priority over a failed check. Two passes without a pair also return `2`.

## Compare both scrolling bugs

For every scrolling change, run the two reports and their controls on each build. Use one worker and the same Kubuntu Plasma Wayland image at 1920 × 1080 and 100% scale. Use [the setup above](#set-up-once) and the lab controller with [verified transfers](https://github.com/putgd/lab/pull/45). These private checks need a newer harness than the general comparison example. Use the commit that added both checks in a clean checkout. Leave the app tree and its origin/nightly reference unchanged throughout.

```sh
SCROLL_DIR=$(mktemp -d) &&
SCROLL_REV=daf8f73b71dbdd53ab8a7015fc0b7569ea6456c9 &&
git -C "$HARNESS" worktree add --detach "$SCROLL_DIR/harness" "$SCROLL_REV" &&
(
  cd "$SCROLL_DIR/harness" || exit 2
  test -f tools/lab/surface_driver/recipes/scroll_dolphin.py || exit 2
  printf 'Harness %s, nightly %s\n' "$SCROLL_REV" "$(git -C "$APP" rev-parse origin/nightly)"
  status=0
  for recipe in scroll_dolphin.numbered scroll_dolphin.varied_sizes \
                scroll_pane.chrome scroll_pane.chrome_body \
                scroll_pane.firefox scroll_pane.firefox_body
  do
    printf '\nComparing %s\n' "$recipe"
    python3 -B "$LAB/compare.py" --source "$APP" --desktop kubuntu --node lab71 \
      --recipe "$recipe" --frame 03-saved.png || {
        code=$?
        if [ "$code" -ne 1 ]; then exit "$code"; fi
        status=1
      }
  done
  exit "$status"
)
```

Each comparison runs one exact ID in fresh desktops for nightly and the branch. Keep all six manifest paths. The loop continues after a failed or blocked check and returns 1 if any occurred. A controller error stops it. Use the [manifest inspection commands](#compare-nightly-and-a-branch) for each pair. Check both source trees, harness, node, image and browser versions before comparing. If the app tree or desktop changed, report the difference. The container uses its native DEB and browsers in place of the original Aurora AppImage and browser packages.

- [#2822](https://github.com/putgd/put.gd-desktop/issues/2822) uses 200 identical 15-byte files with one fixed timestamp in a new Dolphin Details window. Only `0000 Test file.txt` starts selected. The 1418 × 905 selection includes the headings and status strip. The independent mouse replays 77 wheel pulses in bursts, reversing on pulses 8 and 9. The recipe checks that Dolphin shows `0199` and asks for manual Done. Compare `01-start.png`, `02-end.png` and `03-saved.png`. The saved image must be 1418 × 10460 with every name once in order. A correctly warned short prefix still fails. Read the prefix length, end reason, skips and recovery count in the receipt. The separate `varied_sizes` control changes only the file sizes.
- [#2706](https://github.com/putgd/put.gd-desktop/issues/2706) uses the local Harbour page `/chat.html?ruler&n=240` and automatic scrolling from the top in native Google Chrome and Firefox. The full selection `[120,114,1620,892]` includes header, footer and side panes. Each `_body` control selects just the scrolling client. Compare `01-source-body.png` and `02-source-pane.png` with `03-saved.png`. Expect 9718 px for the full pane or 9600 px for the body, 240 readable codes, no stray header pixels and an untruncated `end_of_content` with zero skips. One stray `#161b26` pixel fails even with every number readable. Wrong dimensions fail separately because a shifted footer can look like bleed.

Each side's `receipt` path is relative to the manifest directory. Read `.interactions[].note` for measurements and `.interactions[].reason` for the failure. Open the pictures privately. A missing pair, blocked gesture or passing control cannot show that the reported bug is fixed. Keep both failures when both sides fail. These trials stay outside scheduled checks and the public map.

## Inspect the result

The wall is optional. If already signed in, open its Desktops view and match the job name while it runs. Otherwise use the job list below. No wall sign-in is needed for a test. Watch without sending input. Health shows resource contention. The desktop disappears after collection. Use the output directory printed for **your** desktop, not a guess based on the most recent directory.

```sh
read -r -p 'Desktop output directory: ' OUT
RUNS="$OUT"
if [ -d "$OUT/runs" ]; then RUNS="$OUT/runs"; fi
jq '{desktop,package,tag,commit,privateSource}' "$RUNS"/*/run.json
jq '.results[] | {recipe,result,seconds,reason}' "$RUNS"/*/results.json
find "$RUNS" -type f -name '*.png' -print
```

The command exits 0 for success, 1 for an incomplete or failing check and 2 for a controller error. Read each row. A failed assertion needs investigation. A `couldnt-run` row means the driver could not judge the behavior. Check the desktop log, recipe log and receipt before attributing a failure to the product. Never repeat an unchanged failure just to get green.

## Share the cluster and clean up

Choose one desktop and one relevant test first. List jobs with the same restricted configuration as the controller before starting another build. If a build for this revision is already running, coordinate with its owner. Unrelated jobs can run together. Let the scheduler choose a worker unless measuring performance or comparing matching environments. Time comparisons count only on the same node with no competing jobs and the same inputs. Report contention and any software fallback.

```sh
kubectl --kubeconfig "$HOME/.kube/lab-agent" get jobs -n runs
kubectl --kubeconfig "$HOME/.kube/lab-agent" get pods -n runs -o wide
```

Interrupt your own controller normally to cancel. It removes its jobs and temporary transfers. Leave other jobs, caches, images, storage, signers and provider sessions alone. Keep only the minimum private material needed to explain the issue. Respect holds and unique failures. Never upload a run folder, private picture, log, recording, credential or unreviewed crop. The scheduled publisher selects small crops only from allowlisted synthetic scenes with verified evidence. A private trial stays private.


Keep each temporary checkout until its jobs finish. Return to the app and remove only the clean temporary checkouts you created in this shell.

```sh
cd "$APP"
if [ -n "${SCROLL_DIR:-}" ] && [ -d "$SCROLL_DIR/harness" ]; then
  git -C "$HARNESS" worktree remove "$SCROLL_DIR/harness" && rmdir "$SCROLL_DIR"
fi
if [ -n "${COMPARE_DIR:-}" ] && [ -d "$COMPARE_DIR/harness" ]; then
  git -C "$HARNESS" worktree remove "$COMPARE_DIR/harness" && rmdir "$COMPARE_DIR"
fi
if [ -n "${UPDATES:-}" ] && [ -d "$UPDATES/harness" ]; then
  git -C "$HARNESS" worktree remove "$UPDATES/harness" && rmdir "$UPDATES"
fi
if [ -n "${CHECKOUT:-}" ] && [ "$HARNESS" = "$CHECKOUT/harness" ]; then
  git -C "$HARNESS" worktree remove "$HARNESS" && rmdir "$CHECKOUT"
fi
```
