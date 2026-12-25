# Nightly desktop checks

The [CronJob](../terraform/cluster/nightly.tf) is suspended during the switch. A manual job can run alongside the
old nightly. It keeps its results in the cluster and leaves the GitHub report alone.

[start.sh](start.sh) fetches this repository and put.gd's `nightly` branch. [nightly.py](nightly.py) chooses the
latest published nightly release and puts any missing packages and reference pictures in the registry. Each row
under `nightly` in [lab.json](../lab.json) gets a fresh desktop. It runs put.gd's 15 local checks, including
uploads to a private test server. Live provider checks and physical hardware checks are separate.

The controller runs in the `nightly` namespace. The desktops run in `runs` without the controller's GitHub or
registry credentials. To check a change in a working copy, use [lab checks](../tests/README.md) instead.

## Run once

Check for a running job first. A manual job can overlap a scheduled one. The controller skips a version that
already has a `results.json` in the same folder.

```sh
kubectl --context lab -n nightly get jobs
job=manual-$(date -u +%Y%m%d%H%M%S)
kubectl --context lab -n nightly create job "$job" --from=cronjob/nightly
kubectl --context lab -n nightly logs -f "job/$job"
```

## Repeat a release without replacing its evidence

Use a new folder for every trial. Set `ref` to a trusted branch of put.gd. Its Python code runs in the controller
with access to the controller's credentials. Use the release version without the leading `v`.

```sh
job=trial-$(date -u +%Y%m%d%H%M%S)
version=26.1225.11794-nightly
ref=nightly
kubectl --context lab -n nightly create job "$job" --from=cronjob/nightly --dry-run=client -o json |
  jq --arg job "$job" --arg ref "$ref" --arg version "$version" '
    .spec.template.spec.containers[0] |= (
      .command = ["/start.sh"] |
      .args = [$version] |
      (.env[] | select(.name == "NIGHTLY").value) = ("/results/" + $job) |
      .env += [{"name":"PUTGD_REF", "value":$ref}]
    )' |
  kubectl --context lab -n nightly create -f -
kubectl --context lab -n nightly logs -f "job/$job"
```

## Read a result

Job completion means the controller finished. Read the table at the end of the log to see which checks passed.
Each failed or unverified check gets one more try on a fresh desktop. The table shows the last attempt.
A dash means the controller didn't schedule that check.

The `results` volume holds `results.md`, `results.json`, and the original receipts and pictures under
`/results/VERSION` or `/results/JOB/VERSION` for the separate trial above. The JSON records the driver commit
and keeps both attempts when a check was retried. Keep the raw evidence private.
