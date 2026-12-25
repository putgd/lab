# Move package publishing off d69

**The production writer is still d69.** The cluster's [CronJob](publish.yaml) is suspended. It has no signing
secret, populated volume or assigned node. It polls GitHub every ten minutes once enabled. It uses the
[same pinned signer](../../signer/Containerfile) as d69, independent of the release being signed. The
publisher verifies release inputs, signs nightly packages, updates pkg.put.gd and checks read-back. Stable
releases wait for signatures from the workstation. Never put the stable private keys on a worker.

## Rehearse without production access

Run from the lab repository. The rehearsal namespace denies ingress and egress. Install the suspended
manifest only during initial setup. Reapplying it to an active installation will pause publication.

```sh
kubectl --context lab apply -f jobs/signer/rehearse.yaml
kubectl --context lab -n signer-rehearsal wait job/signer-6cebf69802f2 --for=condition=complete --timeout=20m
kubectl --context lab -n signer-rehearsal logs job/signer-6cebf69802f2
jobs/signer/check-start.sh
python3 -IB jobs/signer/test_handoff.py "$DESKTOP_REPO"
```

Set `DESKTOP_REPO` to a local put.gd desktop Git checkout containing the pinned commit. The first job runs 18
release tests with throwaway keys, real packaging tools and fake publishing clients. Its fixed name reuses a
completed job until the one-day expiry. The startup check copies the installed CronJob template, replaces
all volumes with memory, generates a temporary key and runs `status`. The transport test uses a temporary
offline pod and synthetic data. None of these exercises production AWS permissions or CDN propagation.
When updating the signer, review the pinned revision in both the image and workstation adapter, build with
`images/build.sh signer`, update the rehearsal tag and both digest references, and repeat the tests.

## Cut over once

1. Assign a dedicated, trusted machine with enough free disk for the 80 GiB claim and working space.
   Reserve it with label `lab.put.gd/signer=dedicated` and taint `lab.put.gd/signer=dedicated:NoSchedule`.
   Verify admission rules prevent ordinary test workloads from selecting or tolerating that machine.
   Restrict access to the namespace, node, storage, backups, pod creation and exec. A taint alone does not
   provide isolation from users who can request arbitrary pods. Confirm encryption and restore procedures
   before deploying secrets. The local-path volume binds on first use. Plan recovery on another machine.
2. Verify a restorable encrypted backup of d69's nightly GPG and minisign keys. Compare both public keys
   with the trusted keys in the pinned desktop revision. Provision `nightly-signing` through a dedicated
   secret delivery path. The five file references in [publish.yaml](publish.yaml) are the nightly GPG
   export, nightly minisign key, signer settings and the two AWS profile files. Use a separate identity
   limited to the existing publisher role. Keep secret material out of manifests, Terraform state, shell
   arguments and logs. Test AWS read access and review effective publish permissions before activation.
3. Arrange a release freeze and get approval to transfer the writer. Wait for no pending stable stage and
   no active publisher. Disable d69's signer timer **only at that point** and hold its state lock during
   the final copy. Keep the cluster schedule suspended. Copy the complete state from
   `~/.local/state/putgd-signer/` to the root of `repository-state` as uid and gid 1000. Preserve hard
   links, permissions and relative links. Verify file hashes, both current workspace trees, receipts and
   retirement records. The state measured about 22 GiB on 2026-12-25. Keep an independent backup.
4. Run the pinned tool's `status` against the restored state in isolation. Compare both published versions
   with d69 and the public feeds. Check the signing keys and AWS profile in isolation. After approval,
   place `.cutover-approved` at the volume root. A manual copy of the CronJob can now publish and retire
   files even while the schedule is suspended. Run one controlled job with d69 stopped. Inspect the
   receipt and read back the signed repositories, mirrors and feeds. Enable the schedule in the manifest
   after verification. Observe a real nightly publication and test restoring the new state before
   retiring the old disk.
5. For rollback, suspend Kubernetes and wait for active jobs and any handoff to finish. Reconcile partial
   uploads, feed versions and retirement records. If anything advanced, restore the newest consistent
   state to d69 under its lock before restarting its timer. Never publish from two independent copies.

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
