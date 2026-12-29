# Package signing and publishing on lab72

The [CronJob](publish.yaml) runs every ten minutes on lab72, the control-plane node. It runs one
publisher at a time. Keep the old signer timer on d69 disabled. Never run two writers against
the same repositories. The [pinned publisher](../../signer/Containerfile) is independent of the
release it signs. It verifies downloads, signs nightly packages, publishes them and checks the
CDN before advancing the feed. Stable releases wait for signatures from the workstation.

## Access and storage

- The [infrastructure](../../terraform/cluster/signing.tf) owns the Secrets Manager entry and
  limits its dedicated reader to the current version. The value and reader access key are
  provisioned outside Terraform. The secret is binary JSON with five base64-encoded
  file values named `nightly.gpg`, `nightly.key`, `signer.json`, `aws-config` and `aws-credentials`. The role
  and its source identity stayed the same at cutover. Never put stable private keys here.
- Only the init container mounts the reader credential from the Kubernetes Secret
  `signer-reader`. It retrieves the five inputs into a memory volume. The publisher imports
  GPG into a temporary home in memory and checks both public keys against the pinned release
  code. It does not mount the reader credential. Neither container has a Kubernetes API token.
- Protect administrative access, pod creation, exec, logs and backups. The reader credential
  can retrieve the signing keys. Rotate it outside Terraform by creating a second access key
  for the existing reader, updating the `id` and `secret` fields through a private input stream,
  verifying access
  with the new key and retiring the old one. Never include material in arguments or logs.
- Ordinary desktop pods run on workers. Admission rejects direct assignment to lab72 and broad
  or control-plane tolerations in the three desktop namespaces. The control plane still hosts
  other services. Its administrators are trusted with release credentials.
- `repository-state` is an 80 GiB local-path claim on lab72. It holds both repository trees,
  downloads, stages, publishing records and receipts. Monitor free disk on the node. The frozen
  d69 copy only represents the cutover. Before retiring its disk, verify a private S3 copy of the current
  publisher state.

## Check the live writer

```sh
kubectl --context lab -n package-signer get cronjob,jobs,pods,pvc -o wide
kubectl --context lab -n package-signer logs "job/$JOB" -c publisher
```

Set `JOB` to a completed publisher job. An empty list of publications means the poll found
nothing new to publish. Check the receipt and the public feed for a real release before
calling it published. A manual job can publish immediately and can overlap a scheduled job.
Suspending the CronJob leaves any active jobs running. Reapplying the manifest enables it.

## Rehearse without production access

Run from the lab repository. The rehearsal namespace denies ingress and egress. These tests use the same node placement as the publisher.

```sh
kubectl --context lab apply -f jobs/signer/rehearse.yaml
kubectl --context lab -n signer-rehearsal wait job/signer-lab72-6cebf69802f2 --for=condition=complete --timeout=20m
kubectl --context lab -n signer-rehearsal logs job/signer-lab72-6cebf69802f2
jobs/signer/check-start.sh
python3 -IB jobs/signer/test_handoff.py "$DESKTOP_REPO"
```

Set `DESKTOP_REPO` to a local put.gd desktop Git checkout containing the pinned commit. The first job runs 18
release tests with throwaway keys, real packaging tools and fake publishing clients. Its fixed name reuses a
completed job until the one-day expiry. The startup check copies the installed CronJob template, removes
the retrieval step, replaces all volumes with memory, generates a temporary key and runs `status`. The transport test uses a temporary
offline pod and synthetic data. None of these exercises production AWS permissions or CDN propagation.
When updating the signer, review the pinned revision in both the image and workstation adapter, build with
`images/build.sh signer`, update the image references in both manifests and the workstation adapter, and repeat the tests.

## Back up current publisher state

1. Have a trusted cluster operator check the size and file names on a read-only mount of `repository-state`.
   Stop if the claim contains suspected credential files. Keep signing keys and session material outside the copy.
2. Suspend the publisher schedule, coordinate any manual polls and wait for publisher and handoff pods to finish.
   Use plain tar or fast zstd on separate temporary storage, preserving links, modes and ownership.
   Resume the schedule after packing and confirm the next scheduled poll completes.
3. From a short-lived workstation session, initiate one multipart upload under a new prefix in the existing
   private S3 backup bucket. Keep the AWS login on the workstation. Send expiring part URLs to the lab
   uploader through standard input. Keep the URLs out of arguments and logs.
4. Record each part's SHA-256 and size on the lab machine. Complete the upload after the part checksums and
   total bytes recorded by S3 match. Verify the completed object is private and keep its checksum for recovery.
   The checks use the uploaded parts and object metadata. The lab machine sends the archive directly to S3.

## Restore or roll back

1. Suspend the CronJob and wait for all publisher and handoff pods to finish. Verify the old
   timer is disabled. Reconcile any interrupted upload with the CDN, public feeds and receipts.
2. Restore the latest consistent state under the signer's lock. Preserve hard links, relative
   links, ownership and modes. Compare the file list and hashes, both channel versions, feed
   signatures and the pending retirement records. Verify there is no unexpected stable stage.
3. Test key retrieval, both public fingerprints and the assumed publishing role without
   publishing. The publisher requires the `.cutover-approved` marker at the volume root.
   Withhold that marker during a restore. The suspended schedule alone does not block manual jobs.
4. Enable only the chosen writer after verification. If returning to d69, update its frozen
   copy first and keep Kubernetes suspended. If returning to lab72, keep d69 disabled, reinstate
   the marker, run one controlled poll and then resume the schedule.

## Sign an approved stable stage

After the publisher stages a stable release, complete acceptance on those exact artifacts and get Patrick's
approval. Use a trusted workstation with the usual stable signing tools and keys. Set `TAG` to the approved
stable tag. This command signs the stage and returns the files for publication on the next poll.

```sh
python3 -I jobs/signer/stable.py --desktop-repo "$DESKTOP_REPO" --tag "$TAG"
```

The [adapter](stable.py) reads the pinned workstation scripts from Git and substitutes Kubernetes for their
SSH transport. The handoff pod sees one read-only stage and can write only to its signatures directory. It
has no service account token or signing secret. The workstation checks the requested tag and pinned stable
fingerprint, downloads checksums and package assets independently, and signs locally. The publisher verifies
the returned files before publishing. If the workstation loses contact, check for a leftover handoff pod
before retrying. Its 30-minute deadline stops the container. Check the publication receipt and public feed
before calling the release complete.

## Other d69 dependencies

The desktop report has [moved](../../nightly/README.md). The old raw evidence and archive timers, Proton
keep-alive and anonymous Imgur canary still belong to d69. Verify historical backups, set up retention and
restore tests for cluster evidence, and decide whether the new provider checks cover each old account and
schedule before retiring those jobs. Account for the separate archive of work from retired builders too.
