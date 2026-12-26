# Isolating services and test data

See [tests on fresh desktops](../tests/README.md) for the available workloads.
This page describes what a disposable Kubernetes job needs for the
[test harness fixtures](https://github.com/putgd/test-harness/tree/trunk/tools/lab).
A fixture in the repository does not mean the job is available. If the lab
has no suitable container workflow, report the missing setup and leave the
check unverified. Never start the old host or guest setup.

Give each run private storage, synthetic files and its own services. Keep
listeners inside the run. Never mount a host directory, share a desktop or
reuse another job's accounts. Generate temporary secrets inside the job and
keep them out of command lines, output, screenshots and exported results.
Keep provider sessions in the [private provider controller](../nightly/README.md#renew-a-drive-login).
A local service test cannot establish that a live provider works.

## Custom uploaders

The [HTTP receiver fixtures](https://github.com/putgd/test-harness/tree/trunk/tools/lab/http_receivers)
exercise Zipline, Chibisafe and XBackBone. Wait for each application to answer
for itself. A running proxy can still return an error while the service starts.
Generate a fresh uploader definition from each service and discard any previous
copy before refreshing it. The definitions contain secrets.

Import each definition into an empty profile. Test the connection, upload a
synthetic PNG, fetch the link and compare bytes. Check the app's settings,
history, logs, checkpoints and diagnostics for leaked values. Report only the
outcome. An unanswered import can still complete, so account for any destination
it created before cleanup.

- Zipline and Chibisafe supply no deletion URL in these fixtures. History
  should offer no remote deletion.
- XBackBone expects an empty input field beside an image. Its deletion URL
  first returns a confirmation page. A successful page load does not prove the file
  was deleted. Confirm through History and verify that the link returns 404.

## Storage servers

Give the [storage fixtures](https://github.com/putgd/test-harness/tree/trunk/tools/lab/storage_servers)
exclusive, temporary state. Key rotation, quota and sharing tests change that
state. Keep the test certificate authority out of the default trust store.
Use a client that verifies certificates for the TLS checks.

| Service | State the job needs | What distinguishes the cases |
| --- | --- | --- |
| SFTP | Separate key-only and password-only accounts, writable, read-only and full folders, and a listener without the subsystem | Check plain and agent-held keys, refusals and the old pin after a key change. A full disk can return a generic failure. Verify free space separately. |
| WebDAV | A fresh writable collection with authentication | Refuse unauthenticated access. Check create, replace, conditional create on an existing name, listing, retrieval and deletion. |
| Nextcloud | An isolated instance, trusted and untrusted TLS endpoints and a browser | Complete the login grant and poll, then check the actual share, password, quota and disabled-sharing behavior. Cached settings can hide a change. |
| Public links | The run's own file server and a separate reader | Verify the bytes, then check the missing and deleted cases. A browser ignoring certificate errors cannot verify trust. |

Use unique object names. Remove only objects the job created and keep failures
visible if cleanup is incomplete. Never change a shared bucket or server policy.

When comparing a replacement fixture with the [service checks](https://github.com/putgd/test-harness/blob/trunk/tools/lab/storage_servers/check.py), record which cases ran. Starting a service alone proves none of these behaviors.

- For SFTP, reject encrypted keys without the agent and the wrong authentication method for each account. List the restricted root and `/ro`. Check that writes fail in `/ro` and `/full`, then verify zero free space on `/full` with `statvfs`. Check that the shell-only listener cannot read another service's secrets. After rotation the old host pin must fail and the new one must work.
- For WebDAV, expect 401 on an unauthenticated PUT, 201 on creation, 204 on replacement and 412 on conditional creation over an existing file. Verify conditional creation on a fresh path, MKCOL, PROPFIND (207), the downloaded bytes and deletion (204, then 404).
- For Nextcloud, check the HTTPS login origin and a 404 poll before the grant. Exercise both negative trust cases, an app-password upload, conditional conflict, share access in both clients and refusal of passwordless shares when a password is required. Check 507 under quota and a successful upload after lifting it. Restore the disposable instance's settings and revoke the temporary app password.
- For both public file sources, distinguish HTTP from verified HTTPS. The browser omits SFTP over HTTP. The WebDAV public HTTP probe checks only status, so compare the bytes separately.

## Quick redact

For the [seeded scenes](https://github.com/putgd/test-harness/tree/trunk/tools/lab/redact_fuzz),
record the seed, fonts, theme, scale, engine and package. Save the exact
rendered input privately for comparisons. Changing the image's fonts can
change the pixels even with the same seed. Exclude clipped and hidden text
from the expected visible characters.

Compare the packaged recognition helper and matcher with a second pass over
the renderer's original words and boxes. Use synthetic identity and list
entries. Compare the full set of categories and the upload check's default
categories separately. Report a miss, a partial cover, a cover on ordinary
text and an extra covered row separately from intentional matches. A failure
in both passes suggests a rule problem. A difference suggests recognition
or geometry. Inspect the input before assigning a cause.

For [page comparisons](https://github.com/putgd/test-harness/tree/trunk/tools/lab/redact_sites),
use synthetic pages in the run. Record browser, theme and scale. Keep a
missing result separate from a completed negative result. Flag unclassified
matches and unfinished recognition for review. Never publish raw matches or
secret-shaped scene text. These experiments measure the selected inputs only.

## GUI fuzzing

The [GUI fuzzer](https://github.com/putgd/test-harness/tree/trunk/tools/lab/gui_fuzz)
needs a fresh desktop, a local-only destination and input confined to that
desktop. Never expose a host input device or replay unfenced input. Stop when
the target, focus or topmost window cannot be verified. Limit scrolling to a
window the run opened.

Keep the seed, action sequence, timestamps, recent frames and process identities
together. Separate an app crash from a compositor or panel crash. Check whether
the same display change fails on an idle desktop before attributing it to the
app. Preserve the original failure and keep raw journals and dumps private.
A random walk that finds no defect covers only the steps it took.
