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

Open or update a draft app pull request to run the Linux unit suites in GitHub CI. When CI selects a build for the change, check both `linux (24.04)` and `linux (26.04)` for the branch commit you want to verify. Use the lab for focused unit checks so full builds do not take slots from desktop checks and packaging. Omit both selectors from `verify sanitizers` to run the default sanitizer contract preset in the lab.

To exercise process communication under CPU load, use the same private dev build. From the app checkout, run one of these commands.

```sh
"$LAB/lab" verify stress                                  # Current files
"$LAB/lab" verify stress --commit "$(git rev-parse origin/nightly)"  # Last fetched nightly
```

The [nine CTest cases](../charts/build/stress-tests.txt) cover capture, session and UI communication, local sockets, settings reload, history and storage. Six load workers share the pod’s six CPUs with CTest during the test phase. Each case runs up to ten times and stops on its first failure. The job also fails if a worker exits early, the report is missing or invalid, or a case is missing, duplicated, skipped or unexpected. The check uses the app’s stock capture fixture and covers no live account or physical desktop.

Use the following command for the two Python contract groups, release and Proton. It attempts both groups even if one fails. Desktop driver, map and surface contracts run from `putgd/test-harness` instead; on pre-#4705 app commits (such as older `main` releases), this command runs only `release` and `proton` while hosted CI still gates the older groups.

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

Private source checks require a native package the lab builds. For a pushed
branch that needs an Arch package or an AppImage, use the GitHub workflow below.
For NixOS and KDE neon, follow the [published build instructions](../tests/README.md#desktop-checks-on-a-published-build).
Record the actual package tested.

## Use packages built by GitHub

For a pushed branch, run **CI** with `package_only` set to the package you need.
For example, select `archlinux` for Omarchy or `ubuntu24.04` for Mint. The
workflow uploads a package and matching UI catalog as Actions artifacts. Wait
for it to succeed, then use the run number and its full app commit SHA.

```sh
cd "$HARNESS"
"$LAB/lab" checks --ci-run "$RUN" --commit "$SHA" \
  selectors.region_capture,selectors.selector_is_a_layer --desktop omarchy
"$LAB/lab" checks --ci-run "$RUN" --commit "$SHA" \
  settings_folders.config_file --desktop mint
```

Use a run that built the package for the requested desktop. Use the Arch-capable
harness revision for private Omarchy checks. The controller verifies the run and
commit and obtains short-lived download links with your existing GitHub login.
The fresh desktop downloads and checks the artifacts in the cluster. The login
stays on the controller. The package and catalog stay out of the lab registry.

On Omarchy, pacman uses the same repositories and transaction as a published
check. The lab checks library and symbol resolution before running a recipe. The
private receipt records the CI builder digest and the Qt, layer-shell-qt and
GStreamer versions on both sides. An install or linker problem means the check
could not run.

The same `--ci-run RUN --commit SHA --desktop NAME` options work with `lab test`
and `lab trusted-session RECIPE`. A CI session checks one finished build.
For unpushed edits, use the [worktree build](#build-and-run-the-branch).

## Compare nightly and a branch

Run this **instead of** the single desktop command. Keep the app branch unchanged. A fetch in any linked worktree can update `origin/nightly` and invalidate a published comparison. Use a separate clone when other jobs may fetch during the run. By default, the controller uses your local `origin/nightly` as **before**, then snapshots and builds your branch for **after**. Each side runs the same recipe in a fresh session with the same harness, desktop profile, desktop worker and package format. Kubernetes schedules builds separately.

### Set up the comparison harness

Check that your lab checkout includes [the combined harness pin in lab #69](https://github.com/putgd/lab/pull/69). After [choosing the desktop and recipe](#find-the-desktop-and-recipe), create a clean worktree at that checkout’s pinned revision. Both sides use that revision to record the dark theme and assertion steps. The pin also includes [inventory verification](https://github.com/putgd/test-harness/pull/92).

For `--inventory-only`, use an app branch that includes [the inventory renderer and checker](https://github.com/putgd/put.gd-desktop/pull/4020).

```sh
COMPARE_REV=$(cat "$LAB/nightly/harness.rev") &&
git -C "$HARNESS" fetch origin trunk &&
COMPARE_DIR=$(mktemp -d) &&
git -C "$HARNESS" worktree add --detach "$COMPARE_DIR/harness" "$COMPARE_REV"
```

In the same shell, choose **one** command. For [optional comparison modes](#optional-comparison-modes), skip the basic run. After any run, [read the comparison results](#read-the-comparison-results).

### Run a basic comparison

```sh
(
  cd "$COMPARE_DIR/harness" &&
  python3 -B "$LAB/compare.py" --source "$APP" --desktop "$DESKTOP" \
    --recipe "$RECIPE" --frame 01-folder.png
)
```

For Kubuntu's `settings_folders.config_file`, look for Dolphin with `config.json` selected in `01-folder.png` after **Show in folder** under **Settings → Advanced → Desktop support**. For another check, omit `--frame` or name the exact picture. An explicit filename must appear at the same step on both sides. The controller never substitutes another frame.

Without `--frame`, a failure paired with a pass needs a unique match for the failed interaction. The filenames can differ. A failure paired with `couldnt-run` has no match. Otherwise the controller tries the first shared numbered action, skipping `before` and `after`.

### Read the comparison results

The command prints the private manifest path at startup. Wait for it to finish before reading the final verdicts and matched frame. Confirm the baseline SHA in the manifest, then check the branch revision, the shared action and the files alongside it.

```sh
read -r -p 'Comparison manifest: ' REPORT
jq '{baseline,nightlyTip,firstParentBehind,branchBase,branchBaseFirstParentBehind,branchBaseFirstParentAhead,branchBaseProblem,publishedTag,harness,desktop,desktopImage,package,node,recipe,frame,privateTransfer,candidateCatalog,wallSeconds,overlapBuild,before,after,problem}' "$REPORT"
PAIR=$(dirname "$REPORT")
if jq -e '.frame and .before.picture and .after.picture' "$REPORT" >/dev/null; then
  sha256sum "$PAIR/before.png" "$PAIR/after.png"
else
  jq '{problem, wallSeconds, overlapBuild, before: (.before | if . then {result,reported,problem} else null end), after: (.after | if . then {result,reported,problem} else null end)}' "$REPORT"
fi
```

If the manifest lists a pair, open both pictures in a trusted private viewer and look for the expected change. If you need OCR, run it in a private lab pod. Never run OCR on the workstation. File hashes alone cannot verify the visible change.

Check `before.cache`. A `hit` skips only the baseline build. The controller can reuse one private package and UI catalog per native target for up to 24 hours. It rebuilds unless the archive verifies and the inputs match, including the pinned builder and controller code. Desktop results are never reused.

Read the verdicts and any `problem` fields. Open each available `receipt` relative to the manifest directory. If baseline verification stopped the run, the branch side may be absent.

- `0` — Both checks passed and the controller saved a pair. Inspect it to judge the change.
- `1` — At least one check returned `failed` or `couldnt-run` with valid evidence. With `--overlap-build`, `couldnt-run` on either side returns `2` instead. A pair may be unavailable.
- `2` — Setup, controller or evidence integrity errors take priority over a failed check. Two passes without a pair also return `2`.

**Interrupted transfers.** By default, [offset recovery](https://github.com/putgd/lab/pull/45) resumes a private build download at the start of the interrupted chunk. With `--compress`, the download restarts at byte zero in the same pod. The controller allows up to three attempts for the initial size and checksum read and three for each chunk or the entire gzip stream. All reads share a four-minute budget per archive. Invalid metadata, extra bytes, a SHA-256 mismatch or invalid archive contents stop collection. The source, package with catalog, and harness uploads each get one attempt. The private result download continues at the byte where it broke off, with up to five connections in four minutes. The desktop stays up during these tries. If they all fail, it is removed, the check ends with an error, and `incomplete-runs` holds whatever arrived. A missing required receipt returns `2` even after a logged pass.

### Optional comparison modes

Start with the [comparison harness setup](#set-up-the-comparison-harness). The examples assume the Kubuntu folder check. For a different local recipe, change or omit `--frame`. For another desktop, update the package filename in the published baseline prompt to match its native asset.

**Compress private transfers.** Add `--compress` to the [basic command](#run-a-basic-comparison) or any other `compare.py` example. Each private build sends the package and either the full catalog or the requested inventory to the controller with gzip level 1. The controller also compresses desktop uploads, including verified cache hits. Published baselines, source and harness uploads, and result downloads stay unchanged.

The controller checks the expanded size and SHA-256, then validates and repacks the archive. The desktop checks the compressed upload’s SHA-256 before extraction. These checks verify transfer integrity. They cannot establish that the build is trustworthy.

The manifest records `privateTransfer` as `gzip-1` when requested. Compression leaves compilation and desktop checks unchanged. Compare logged byte counts and transfer times for otherwise identical runs with the same cache state. Use `before.elapsedSeconds` and `after.elapsedSeconds` for each side. Only `--overlap-build` also reports `wallSeconds` for the pair.

**Skip synthetic reference pictures on the branch.** Use one eligible local recipe in a native DEB or RPM container. Add `--trusted-compiler --inventory-only` to the [basic command](#run-a-basic-comparison) only after reviewing the development branch and deciding you trust its code and build steps. The trusted compiler restrictions below apply even without `--edit`. Compression, a compiler seed and overlap are optional.

The branch (**after**) supplies control geometry, text and sensitive field information from the same build as the package. It skips synthetic PNGs. You do not need to qualify each branch with a full render and parity check first. **Before** keeps its full catalog and all baseline checks. Both desktops still perform the action and capture evidence. Package, build, receipt, sensitive-data scan and frame checks still apply.

Look for `candidateCatalog` set to `private-inventory-v1`. The candidate run plan, suite result, receipt environment and terminal record must all carry the same `inventorySha256`. The controller checks each digest against the inventory proof. Missing or mismatched proof stops the comparison. A request for a reference PNG or a state without a control inventory blocks the check, even if the recipe catches the error. There is no automatic fallback. Treat a blocked check as missing evidence. For recipes that need those references, omit `--inventory-only`.

One private Kubuntu run of `settings_folders.config_file` took 257.511 seconds with a published baseline, refreshed seed, overlap, compression and inventory. Both desktops passed and showed Dolphin selecting `config.json`. That pair confirms the action on those builds only. It cannot establish a speedup from inventory alone, prove catalog parity or count toward map coverage or release acceptance.

**Rebuild both sides.** When dependencies change, add `--cold` to the [basic command](#run-a-basic-comparison) to rebuild both sides without caching. Omit `--published-nightly`, `--package-sha256`, `--trusted-compiler`, `--inventory-only`, `--compiler-seed`, `--overlap-build` and `--edit`.

**Compare one more edit.** Use this only for a reviewed development branch whose code and build steps you trust. Keep the reviewed app worktree unchanged from launch until the edit prompt. Each snapshot’s commit must differ from both the baseline and the local `origin/nightly` tip. Use a digest-pinned builder and a branch other than `main` or `nightly`. Detached HEAD is ineligible. Run in the foreground.

```sh
(
  cd "$COMPARE_DIR/harness" &&
  python3 -B "$LAB/compare.py" --source "$APP" --desktop "$DESKTOP" \
    --recipe "$RECIPE" --frame 01-folder.png --trusted-compiler --edit
)
```

Without `--compiler-seed`, the first branch build starts with an empty compiler cache. Omit `--edit` for one pair. With it, the controller offers one more build only if each check returned `passed` or `failed` and the first comparison did not exit `2`.

1. At the prompt, type `stop` and press Enter to keep the first result. To continue, make and review the edit, including staged, unstaged and nonignored new files. Type `rebuild` and press Enter within ten minutes. An invalid command, EOF or timeout returns `2`. The overall limit is 105 minutes for seeded comparisons and 75 minutes for other trusted compiler sessions. The compiler pod still has a 60-minute limit.
2. Leave the authorized files unchanged until the run finishes. Keep the same checkout, branch, HEAD, nightly ref, harness and builder. The second comparison uses the same baseline. The command returns the higher of the two exit codes.
3. Compare `manifest.json` and `edit/manifest.json`. Check that `after.snapshot.tree` changed as intended and `after.compiler.podUid` stayed the same. Look for cache hits in the log named by `after.compiler.log` under each manifest’s `after/` directory. With `--overlap-build`, resolve the log path from the manifest directory instead.

**Use a compiler seed.** Only trusted native `ubuntu26.04` DEB builds can use this option. To refresh the seed, the lab operator fetches `origin/nightly` in the app checkout and runs `python3 -B "$LAB/prepare_seed.py" --source "$APP"`. It builds only the public merged nightly tip on `lab66`. The operator gets a digest after the archive passes a SHA-256 check on both `lab66` and `lab71`. Each worker keeps up to three digest-addressed archives and its legacy seed. If a full cache still holds a seed that a queued build may need, preparation fails. Retry after the previous seeds’ jobs have expired. Private builds read only the archive passed to their restore step.

Get the SHA-256 directly from the operator’s successful preparation output, independently of the stored archive. Add `--compiler-seed "$SEED_SHA256"` to a `--trusted-compiler` command after setting `SEED_SHA256` to those 64 lowercase hex digits. Keep the published package digest separate. The scheduler can place the seeded branch build on `lab66` or `lab71`. The job verifies a private copy before use. A missing archive, wrong digest or mismatched builder image stops the build without a cold fallback.

Both **before** and **after** still run the same check in fresh desktop sessions. Check `after.compiler.seedSha256` against the operator’s digest. The first branch build reports `stage: seed` even without an archive. Use the compiler log to confirm cache hits and SDK or Proton reuse. Use measured timings for any speed comparison.

**Use a published baseline.** Update the local `origin/nightly` tracking ref and tags first. Use a complete history of both branches. The controller reads local refs and does not refresh them. The command selects the nearest nightly tag on the first-parent history. Check the tag’s commit against a trusted release record. Use the signed checksums you verified independently for the exact package below. Never take the expected digest from the lab image or its receipt. The lab needs the matching package and catalog images.

```sh
(
  cd "$COMPARE_DIR/harness" &&
  TAG=$(GIT_NO_REPLACE_OBJECTS=1 git -C "$APP" describe --tags --first-parent --abbrev=0 --match 'v[0-9]*-nightly' refs/remotes/origin/nightly) &&
  GIT_NO_REPLACE_OBJECTS=1 git -C "$APP" rev-parse --verify "refs/tags/${TAG}^{commit}" &&
  read -r -p "Verified SHA-256 (64 lowercase hex digits) for putgd-${TAG#v}-ubuntu26.04-x86_64.deb: " DIGEST &&
  python3 -B "$LAB/compare.py" --source "$APP" --desktop "$DESKTOP" \
    --recipe "$RECIPE" --frame 01-folder.png \
    --published-nightly "${TAG#v}" --package-sha256 "$DIGEST"
)
```

The controller rejects a version that is no longer the nearest tag. To allow a second edit, add `--trusted-compiler --edit` to this invocation. Check `publishedTag` and `baseline`. The `firstParentBehind` count measures the distance to `nightlyTip`. For the tested branch, read `branchBase` and `branchBaseFirstParentBehind`. If the tag is newer than that fork, read `branchBaseFirstParentAhead` instead. Either gap can explain a difference. If `branchBaseProblem` is present or the snapshot is missing, treat the distance as unknown.

`before.cache` records the selection only. Check `before.result` and any errors, match `before.artifact.file` and `before.artifact.packageSha256` to the trusted package, and inspect the catalog and release hashes in `before.publishedProof`. By default, the branch build waits for baseline verification. Both sides’ results stay private.

**Overlap the branch build with the published check.** Only use this option if you trust the branch and its build steps. Add `--trusted-compiler --compiler-seed "$SEED_SHA256" --node lab71 --overlap-build` to the published Kubuntu command above. You must specify `lab71` explicitly. This authorizes upload and compilation of the reviewed snapshot on `lab66` or `lab71` before the controller verifies the published desktop. With `--edit`, review all changes again, including new files. Typing `rebuild` authorizes only that snapshot and starts a fresh published check.

The desktops run one at a time on `lab71`. Only a verified `passed` or `failed` baseline lets the controller collect the branch archive. Otherwise it discards the build and returns `2`. If the build fails, the archive is invalid or the inputs have changed, the controller returns `2` without starting the branch desktop. Inspect `overlapBuild.status` even if `after` is absent.

Use `wallSeconds` for each pair. Adding the two `elapsedSeconds` values counts shared time twice. `after.packageSeconds` and `overlapBuild.secondsToValidatedArchive` measure the same interval from build preparation through archive validation, including any wait for baseline verification.

## Compare both scrolling bugs

For every scrolling change, run the two reports and their controls on each build. Use one worker and the same Kubuntu Plasma Wayland image at 1920 × 1080 and 100% scale. Use [the setup above](#set-up-once) and a lab checkout that includes [lab #69](https://github.com/putgd/lab/pull/69) for both scrolling checks and [build archive recovery](https://github.com/putgd/lab/pull/45). The recovery count in a scrolling receipt describes how the app stitched the image, independently of any transfer retries. Leave the app tree and its origin/nightly reference unchanged throughout.

```sh
SCROLL_REV=$(cat "$LAB/nightly/harness.rev") &&
git -C "$HARNESS" fetch origin trunk &&
SCROLL_DIR=$(mktemp -d) &&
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
