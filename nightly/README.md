# Nightly desktop checks

At 12:30 UTC the [controller](../terraform/cluster/nightly.tf) selects the newest published nightly and updates
[the desktop report](https://github.com/putgd/put.gd-desktop/issues/1003). It reads lab code from main and
put.gd's driver from nightly. These branches run with access to the controller's credentials. Use only trusted code.

- Each of the eight [configured desktops](../lab.json) runs 15 local checks, including uploads to a disposable
  server. Failed or unverified local checks get one retry on a fresh desktop. The report names retried desktops.
- After these checks, Kubuntu on lab71 and Aurora on lab66 record a virtual monitor under load for two minutes.
  These use the AMD and Intel workers. They do not exercise a physical panel.
- Three private Mint desktops check six destinations once per release. They run S3 and R2, anonymous Imgur, then
  Proton Drive, Google Drive and Dropbox. The report separates these from the desktop rows. Each provider run
  checks the installed build against the desktop receipts. A cleanup failure blocks further uploads to that
  destination until someone verifies what happened.

The controller runs in `nightly`, ordinary desktops in `runs`, and private tests in `nightly-providers`.
Only the public summary goes to GitHub. This job does not file regression issues, attach media or back up the
evidence. The old raw and archive timers cover the old lab. Watch the new volume's capacity until backup and
retention are in place.

## Run a private trial

Use [lab checks](../tests/README.md) for a working copy. To repeat a published version on the cluster, first
check that no nightly is running. Avoid the scheduled window. A manual job can overlap a scheduled one.
Use the version without the leading `v`. The following job cannot publish the report or launch private desktops.

```sh
kubectl --context lab -n nightly get jobs
job=trial-$(date -u +%Y%m%d%H%M%S)
version=26.1225.11794-nightly
kubectl --context lab -n nightly create job "$job" --from=cronjob/nightly --dry-run=client -o json |
  jq --arg job "$job" --arg version "$version" '
    .spec.template.spec.automountServiceAccountToken = false |
    .spec.template.spec.containers[0] |= (
      .command = ["/start.sh"] |
      .args = [$version] |
      (.env[] | select(.name == "NIGHTLY").value) = ("/results/" + $job) |
      (.env[] | select(.name == "NIGHTLY_LIVE" or .name == "NIGHTLY_PUBLISH").value) = "no"
    )' |
  kubectl --context lab -n nightly create -f -
kubectl --context lab -n nightly logs -f "job/$job"
```

Job completion means the controller finished. Read the table in the log for verdicts. The results volume keeps
`results.json`, `results.md` and `report.md` under `/results/cluster/VERSION` or `/results/JOB/VERSION` for
a trial. The JSON records the driver commit, both attempts on retries and private receipt paths. At cutover,
the desktop and provider runs for 26.1225.11794-nightly were verified separately against the same build.
The published result's `adoptedFrom` points to the trial that holds the original evidence.

An unmodified manual copy of the CronJob has live credentials and **can publish**. If publication failed,
confirm the latest release and review the cached result first. A rerun reuses completed results and retries
publication unless the verified `published` marker exists. It does not repeat the uploads for that version.
To revert reporting, suspend the CronJob, wait for active jobs to finish, check the old desktops and test
sessions are usable and agree on the release before restarting the old timer. Never run two report writers.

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
