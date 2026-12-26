# Check a bug fix on Kubernetes

Start from the issue. Record the app revision, desktop, display protocol, package, input steps and the visible difference that would prove the fix. Use made-up data in a fresh session. Keep the failed baseline even when the branch passes.

## Set up once

Use a workstation with Git, Python 3, Helm, kubectl, jq and the lab's restricted agent configuration. The [agent role](../terraform/cluster/runs.tf) is limited to the runs namespace. Use the provisioned login. No administrator context, registry credentials or provider session is needed.

From your **app branch**, set the three checkout locations. These examples assume sibling repositories. Adjust the first two relative paths if your worktree is elsewhere. Use a dedicated clean checkout of the harness at the lab's recommended commit. Never switch another worker's branch.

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

Omit both selectors for a complete dev preset or the default sanitizer contract preset. Use the following command for the four Python groups, release, lab, Proton and evidence. It attempts each group even if another fails. These groups do not include every standalone desktop recipe test.

```sh
"$LAB/lab" verify contracts
```

The controller prints the job and private log location. Keep the first failing test name and the relevant assertion. A missing dependency, resource timeout or skipped test is not a pass. Check the hosted CI result separately.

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

## Build and run the branch

Stay in the harness checkout. This single command builds your app snapshot and matching UI catalog in the cluster, transfers them privately and installs the package in a new desktop. It does not publish the package. The desktop deadline starts separately from the build.

```sh
"$LAB/lab" checks --source "$APP" "$RECIPE" --desktop "$DESKTOP"
```

For an exact commit, supply `--commit` with the full local app SHA. To check an open, trusted product pull request, use `--pr` and the pull request number instead. An issue number is not a pull request number.

For multiple desktops, repeat the desktop flag in **one invocation**. Ubuntu and Kubuntu share a native package, so this builds once. Use this instead of starting an identical check twice.

```sh
"$LAB/lab" checks --source "$APP" --commit "$(git -C "$APP" rev-parse HEAD)" \
  "$RECIPE" --desktop kubuntu --desktop ubuntu
```

Private source checks require a native package the lab builds. For an AppImage or NixOS desktop, follow the [published build instructions](../tests/README.md#desktop-checks-on-a-published-build). Record the actual package tested. Never present a published package as your unpublished branch.

## Compare nightly and a branch

Run this **instead of** the single desktop command when you need a pair. Keep the branch unchanged for the entire comparison. The command resolves the local nightly reference once, builds the baseline, then snapshots the current app branch for a second build. It uses two fresh sessions on the same desktop worker. The same harness commit, desktop profile, package format, recipe and frame must appear on both sides.

```sh
cd "$HARNESS"
python3 -B "$LAB/compare.py" --source "$APP" --desktop "$DESKTOP" \
  --recipe "$RECIPE" --frame 01-folder.png
```

The example frame is specific to the configuration folder check. Omit the frame flag for the first matching named action in another check. If the issue happens during a particular action, name that frame explicitly. Generic opening and closing pictures may miss the bug.

The command prints the private manifest path. Check the revisions, both verdicts, the shared action and the files alongside the manifest.

```sh
read -r -p 'Comparison manifest: ' REPORT
jq '{baseline,harness,desktop,package,node,recipe,frame,before,after,problem}' "$REPORT"
PAIR=$(dirname "$REPORT")
sha256sum "$PAIR/before.png" "$PAIR/after.png"
```

Inspect both pictures in a trusted private viewer. Match the issue's expected change, not just the file hashes. A matched pair does not turn a failing baseline into a pass. Exit 1 preserves a failed or blocked side. Exit 2 means setup, collection or matching failed. The per-side logs and receipts stay under the comparison directory. Never substitute another frame to hide a failure.

## Inspect the result

The wall is optional. If already signed in, open its Desktops view and match the job name while it runs. Otherwise use the job list below. No wall sign-in is needed for a test. Watch without sending input. Health shows resource contention. The desktop disappears after collection. Use the output directory printed for **your** desktop, not a guess based on the most recent directory.

```sh
read -r -p 'Desktop output directory: ' OUT
jq '{desktop,package,commit,privateSource}' "$OUT"/runs/*/run.json
jq '.results[] | {recipe,result,seconds,reason}' "$OUT"/runs/*/results.json
find "$OUT"/runs -type f -name '*.png' -print
```

The command exits 0 for success, 1 for an incomplete or failing check and 2 for a controller error. Read each row. A failed assertion needs investigation. A `couldnt-run` row means the driver could not judge the behavior. Check the desktop log, recipe log and receipt before attributing a failure to the product. Never repeat an unchanged failure just to get green.

## Share the cluster and clean up

Choose one desktop and one relevant test first. List jobs with the same restricted configuration as the controller before starting another build. If a build for this revision is already running, coordinate with its owner. Unrelated jobs can run together. Let the scheduler choose a worker unless measuring performance or comparing matching environments. Time comparisons count only on the same node with no competing jobs and the same inputs. Report contention and any software fallback.

```sh
kubectl --kubeconfig "$HOME/.kube/lab-agent" get jobs -n runs
kubectl --kubeconfig "$HOME/.kube/lab-agent" get pods -n runs -o wide
```

Interrupt your own controller normally to cancel. It removes its jobs and temporary transfers. Leave other jobs, caches, images, storage, signers and provider sessions alone. Keep only the minimum private material needed to explain the issue. Respect holds and unique failures. Never upload a run folder, private picture, log, recording, credential or unreviewed crop. The scheduled publisher selects small crops only from allowlisted synthetic scenes with verified evidence. A private trial stays private.


If you created the temporary checkout above, keep it until both jobs finish. Return to the app and remove only that clean temporary checkout.

```sh
cd "$APP"
if [ -n "${CHECKOUT:-}" ] && [ "$HARNESS" = "$CHECKOUT/harness" ]; then
  git -C "$HARNESS" worktree remove "$HARNESS" && rmdir "$CHECKOUT"
fi
```
