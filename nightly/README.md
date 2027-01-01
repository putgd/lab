# Nightly desktop checks

At 12:30 UTC the [controller](../terraform/cluster/nightly.tf) selects the newest published nightly and updates
[the desktop report](https://github.com/putgd/put.gd-desktop/issues/1003). It reads lab code from main and
the [standalone harness](https://github.com/putgd/test-harness) at [this commit](harness.rev).
Only pin reviewed code. The driver runs inside a controller with publishing access.

- Each of the eight [configured desktops](../lab.json) runs 15 local checks, including uploads to a disposable
  server. Failed or unverified local checks get one retry on a fresh desktop. The report names retried desktops.
- After these checks, Kubuntu on lab71 and Aurora on lab66 record a virtual monitor under load for two minutes.
  These use the AMD and Intel workers. They do not exercise a physical panel.
- Beside them, one more Kubuntu desktop runs put.gd's own [tests of its MCP tools](../tests/mcp_tools.py) with
  the published package. They get a second try only when they could not run.
- Five private Mint desktops check eight destinations once per release. They run S3 and R2, anonymous Imgur,
  Proton Drive, Google Drive and Dropbox, Backblaze B2, and Google Cloud Storage. The report separates these
  from the desktop rows. Each provider run
  checks the installed build against the desktop receipts. A cleanup failure blocks further uploads to that
  destination until someone verifies what happened.

The controller runs in `nightly`, ordinary desktops in `runs`, and private tests in `nightly-providers`.
A repeated release skips the desktop matrix. On those days Mint still checks Imgur once a day and the
three signed-in drives on Wednesdays. The controller records failures between releases in the
[evidence repository](https://github.com/putgd/put.gd-evidence/tree/main/records) and fails the job.
This replaces the separate Debian Imgur probe and the old Proton refresh. It does not open or close
canary issues. Keep all six old d69 timers off. Only the cluster uses the active drive session.

## Automated results on map.put.gd

The [matrix controller](matrix.py) runs independently of the desktop report. It rotates through
32 local checks per profile daily at 07:00 UTC, and again on Sundays at 00:30 UTC.
It uses the configured package for each profile with the nightly overrides, including AppImage
on NixOS and Omarchy. It starts at most six desktops at once. Live destinations are disabled.

The [schedules](../terraform/cluster/matrix.tf) share a lock in the runs namespace. If a controller
is killed, check for active scheduled and manual work before retiring a stale
`e2e-matrix-controller` ConfigMap. The controller reserves the existing nightly window.
A missing receipt, failed assertion or timeout keeps the report from saying `passed`. The job itself
ends as completed when every desktop gave results and they were delivered. It fails when a desktop gave none,
when results were refused or not delivered, or when the run broke off.

Kubernetes keeps only the latest failed job of a schedule and deletes every finished job six hours after its
end, failed ones included. Read its log before that. When a run breaks off, its error text stays on its private
volume: `nightly-error.txt` and `weekly-error.txt` under `/results/matrix`, and `error.txt` under `/results/cluster`
for the daily run. A run stopped at its time limit, or before its program started, leaves no such file.

Private summaries under `/results/matrix` record the selected build, harness, seed, failures
and unverified recipes. The controller verifies local receipts and frames, then queues only
sanitized map records under `pending-map`. It retries a pending publication before the next
rotation. A successful push must pass read-back verification before the queue entry is removed.
The map's redraw workflow reads these records separately from the nightly screenshot report.

To reproduce a selected batch privately, use siblings named lab and test-harness. Check out the
recorded harness commit first. Supply the version with its leading v, the desktop key, tier and seed
from the summary. An optional `--recipe` selects one member of the plan.

```sh
cd ~/work/test-harness
python3 -B ../lab/nightly/matrix.py v26.1225.11794-nightly --desktop mint --tier pr --seed 2
```

This command orchestrates a cluster trial. It keeps a summary, discards temporary desktop files
and never publishes. Use the [direct checks command](../tests/README.md) to inspect private receipts.

## Checks on idle machines

The [idle queue](idle.py) runs the checks that have waited longest, whenever a machine has room. Every check on
every desktop is sorted by the age of its last public result, and what never ran comes first. It tests the newest
published nightly and publishes one record per round, in the same way as the matrix controller.

Everything else goes first. Its desktops have a lower priority than any other pod, so Kubernetes removes them when
something needs their place. They also leave a machine where a build starts, or that has the taint `lab.put.gd/quiet`
for a measurement. A check that was cut short keeps its place in the queue and leaves no result. No desktop of
the queue runs from 06:45 to 09:10 UTC, from 12:15 to 13:30 UTC, or while a scheduled nightly or matrix run is active.

```sh
nightly/idle.sh status   # what it does now, and its last rounds
nightly/idle.sh stop     # ends it at once and keeps it off
nightly/idle.sh start    # turns it on again, within ten minutes
```

These need the admin login of the lab. A check that fails here may have shared a busy machine. Run it once more on
a quiet one before you report a bug. Its pictures and logs are under `/results/idle/failures`.

## Find a nightly result

Follow the details link in [the desktop report](https://github.com/putgd/put.gd-desktop/issues/1003).
Each new release gets one add-only Markdown record. The name uses the release date and version.
The record gives the time, build and driver commits, verdicts, retry outcomes and known provider
failure categories. Raw logs, session data, browser links and arbitrary error messages stay private.

Every new nightly automatically includes up to three [desktop screenshots](https://github.com/putgd/put.gd-evidence/blob/6560ac43984e88d5ba5d9c87dd25c8be7f4cc67e/records/2026-12-26-nightly-screenshots-26.1225.11794/README.md).
Each caption names the desktop session and check. The release version seeds a shuffle so the mix
changes between releases and stays the same on retry. The controller selects different checks and
desktops from passing local runs with synthetic data. It can show the editor, the recording preview,
the tray menu or the text recognition fixture. Live destinations and failed attempts are excluded.

The controller verifies the build, receipt and frame hashes, then crops the selected surface.
It skips unknown layouts and missing or unverified frames. A record can have fewer than three
screenshots when too few qualify. Each WebP preview is at most 960 × 600 and 64 KiB. The full
desktop image stays out of the public record.

- [Old desktop history](https://github.com/putgd/put.gd-evidence/blob/d486f7794e25dbf427b0a5f3a6e1350c7528cde0/records/2026-12-25-nightly-history/README.md)
  covers 63 completed runs and 16 Imgur checks.
- [Migration trials](https://github.com/putgd/put.gd-evidence/blob/22e66e2fb588aed421fbc5cf8fb7b3ea85bcfd73/records/2026-12-25-nightly-migration-trials/README.md)
  cover the earlier controller versions.
- [First cluster report](https://github.com/putgd/put.gd-evidence/blob/b61cfff3f55c843cf840c6afc2d48dc1b3cd933c/records/2026-12-25-nightly-26.1225.11794/README.md)
  combines separately verified desktop and destination runs of the same build.

## Recover a publication

The scheduled job assembles desktop receipts in temporary storage. It copies failed recipes with receipts
to private `/results/cluster/failures/VERSION`, including failures that pass on retry. Inspect these before
retiring any unique evidence. A small `canary.json` tracks the daily check to avoid repeating uploads.
The old controller's recovery indexes, holds, original failure evidence and stable drafts remain private.
The frame recovery index names matching files inside the original verified attachment bundles. Keep
those bundles with the index.

Before publishing, the controller saves the summary and selected previews in
`/results/cluster/pending.json`. It reads back the Markdown and checks the Git blob ID of each
preview at the same commit, updates the issue, reads the issue back and only then removes the
pending file. On error, inspect the job or the saved `error.txt` and check the pending release and repository path.
After fixing access or connectivity, let the next job retry or run one unmodified copy of the CronJob.
It handles pending work first and can start live tests of a newer release. Avoid concurrent jobs.
A different record at the same path stops publication. Investigate the source and existing commit before
attempting a correction.

The issue token has no evidence write access. A separate write deploy key belongs only to
`putgd/put.gd-evidence`. Its private half is stored as binary in the Secrets Manager secret
`putgd-lab/nightly-evidence` in us-east-2. Only the init container mounts the dedicated AWS reader
from `nightly/evidence-access` (fields `id` and `secret`). Provision this reader outside Terraform.
The init container writes the current key to a memory volume for the controller. To rotate, register
the new public key, change the current secret version and verify a publication before revoking the
previous key. Never use the package signing keys for evidence.

## Run a private trial

Use [lab checks](../tests/README.md) from a committed harness checkout. To repeat a published version on the cluster, first
check that no nightly is running. Avoid the scheduled window. A manual job can overlap a scheduled one.
Use the version without the leading `v`. The following job cannot publish the report or launch private desktops.

```sh
kubectl --context lab -n nightly get jobs
job=trial-$(date -u +%Y%m%d%H%M%S)
version=26.1225.11794-nightly
kubectl --context lab -n nightly create job "$job" --from=cronjob/nightly --dry-run=client -o json |
  jq --arg job "$job" --arg version "$version" '
    .spec.template.spec.automountServiceAccountToken = false |
    del(.spec.template.spec.initContainers) |
    .spec.template.spec.volumes |= map(select(.name == "secrets" or .name == "results")) |
    .spec.template.spec.containers[0] |= (
      .volumeMounts |= map(select(.name != "publisher")) |
      .command = ["/start.sh"] |
      .args = [$version] |
      (.env[] | select(.name == "NIGHTLY").value) = ("/results/" + $job) |
      (.env[] | select(.name == "NIGHTLY_LIVE" or .name == "NIGHTLY_PUBLISH").value) = "no"
    )' |
  kubectl --context lab -n nightly create -f -
kubectl --context lab -n nightly logs -f "job/$job"
```

Job completion means the controller finished. Read the table in the log for verdicts. This explicit trial
keeps private results under `/results/JOB/VERSION` for investigation. Retire redundant trial output after
checking the record, keeping holds and unique failures. Never publish the trial directory.

## Renew a drive login

[session.py](providers/session.py) keeps the three dedicated test profiles and keyring in Secrets Manager.
Checkout conditionally replaces the current version with a checked-out marker. The private volume holds the
working copy. On return the helper verifies the new current version before removing those files from disk.
Only this transfer helper needs the AWS identity for that secret. Ordinary tests have no VNC listener on
the private desktops.

For a planned renewal, avoid the daily run, confirm no private pod is running, and agree who can view
[the wall](../wall/README.md). Use a trusted connection. The sign-in desktop is visible to wall viewers.
Use the test accounts only. Keep credentials, screenshots and raw session output out of chat and logs.

```sh
kubectl --context lab -n nightly-providers get pods
python3 nightly/private.py "$version"
```

Use **Nightly sign-in** on the wall. Confirm all three test folders in put.gd. Before the two-hour deadline,
end that desktop and return its checkout. Run the following as one block. Stop on any error.

```sh
(
  set -e
  private_pod() { kubectl --context lab -n nightly-providers "$@"; }
  finish_private_pod() {
    private_pod wait pod/providers --for=jsonpath='{.status.phase}'=Succeeded --timeout=180s
    private_pod delete pod providers --wait=true
  }
  private_pod exec providers -c desktop -- touch /run/user/1000/enrollment-done
  finish_private_pod
  python3 nightly/private.py return
  finish_private_pod
)
```

If a transfer fails, preserve the pod, the sessions volume and its `.checkout` file. Check the pod phase and
current version metadata without printing secret values. If the original owner still holds the current
checkout and its complete files are intact, end the failed pod before retrying the return. If write-back
already advanced the version, reconcile the working copy with that version before clearing any marker.
Never start two copies or restore an older Proton grant to get past a lock. A lost working copy can require a
new sign-in. Treat `.recovery` files separately. Confirm cleanup of the specific test object before clearing
a provider's recovery record.
