# Choose a Kubernetes workload

For a bug report, start with [the branch workflow](bug-checks.md). Pick the row that matches what the person saw. A successful startup says nothing about the rest of that desktop. Keep the action, build, package, desktop and display protocol together.

| Workload | What ran or what remains |
| --- | --- |
| Build a package | A private Ubuntu package and its matching UI catalog installed on a fresh Kubuntu desktop. Dolphin opened the expected configuration folder. Use [a branch build](bug-checks.md#build-and-run-the-branch) for unmerged work. [Shared development builds](../tests/README.md#builds) write to the registry. |
| Unit tests and sanitizers | The focused scrolling tracker CTest passed in both the dev and Clang ASan/UBSan presets. [Test the code first](bug-checks.md#test-the-code-first) also covers the larger presets. A focused run proves only its named test. |
| Python contracts | Release, lab, Proton and evidence groups passed in a private build pod as an unprivileged user. The [standalone runner](https://github.com/putgd/test-harness/pull/32) ran 2,850 migrated desktop contracts in a separate trial. Its full CI gate is pending. |
| Desktop actions | [Public results](https://map.put.gd) include container checks on 19 profiles. Read the individual action and desktop. Empty, blocked and failed rows need work. [A scheduled batch](https://github.com/putgd/put.gd-evidence/tree/70dc1bb953592153fc5490abf78680fa9a90182e/records/2026-12-26-map-results-74e1d9465b) had 293 passes, 61 blocked and six unexplained failures. |
| Matching before and after pictures | Two independent [walkthroughs](bug-checks.md#compare-nightly-and-a-branch) passed the focused unit and sanitizer checks and matched the configuration folder action in fresh Kubuntu Wayland sessions. Both builds opened the expected directory. Allow about 45 minutes for a pair of cold builds on a shared worker. This is a planning estimate, not a performance benchmark. |
| Dolphin scrolling and pinned browser panes | [Dolphin #2822](https://github.com/putgd/put.gd-desktop/issues/2822) reached the last row but saved only 37 of 200 names. [Browser #2706](https://github.com/putgd/put.gd-desktop/issues/2706) reproduced on the full pane in Chrome and Firefox. The Chrome body control passed. Firefox stopped early. These are private diagnostics. |
| Recording | For hardware OpenGL and H.264 checks on Intel and AMD, use Kubuntu Wayland or Omarchy. [Read the Qt probe and the live encoder separately](#graphics-on-x11-and-wayland). |
| Install, upgrade and remove | Fresh install runs with the desktop job. The package lifecycle checks need a tested old-to-new pair and removal proof for each supported package before claiming upgrade coverage. |
| Update prompts and browser handoff | [Run gated checks](bug-checks.md#run-a-gated-check-by-name) with a local feed. The Kubuntu and Fedora 44 GNOME AppImages opened both links and responded to the notification click. With [the repository setup](https://github.com/putgd/lab/pull/30), the native Omarchy package displayed and copied the update command. [Five public results](https://github.com/putgd/put.gd-evidence/blob/874bae136c73db546df9fbdbfaf775f32ebd3e43/records/2026-12-26-map-results-7712cbb12c/README.md) cover these checks. |
| Keyring and session restart | The locked notice passed with a disposable collection on Fedora GNOME. Never borrow a provider session. A background-start test must restart the user service manager as well as the compositor. Real sign-in screens, locks and physical logout are outside this lab. |
| Upload receivers and providers | [Local fixtures](fixture-checks.md) use isolated destinations. Only the [nightly controller](../nightly/README.md) owns live sessions. A live provider result on Mint covers that provider and desktop only. |
| Fuzzing, timing and memory | [Fuzzing](fixture-checks.md#gui-fuzzing) needs bounded inputs and isolated state. Repeatable measurements require an otherwise idle worker, matching GPU, build inputs and desktop. No general performance or fuzzing gate is established here. |
| Observe and clean up | [Inspect results](bug-checks.md#inspect-the-result) from logs. The [wall](../wall/README.md) is optional. Desktop jobs disappear after collection. Preserve unique failures privately. |
| Desktop image updates | [Refresh one desktop or all of them](../images/README.md#refresh-desktop-images) and compare versions before proposing tags. A private smoke pass covers shortcuts and recording on the selected nightly. |
| Nightly and release | [Scheduled jobs](../nightly/README.md) run independently of private branch tests. Use [release acceptance](https://github.com/putgd/test-harness/tree/trunk/docs/testing) on the exact published files. A passing nightly, sampled matrix or private branch does not establish stable acceptance. Stable publication requires separate approval. |

Synthetic outputs can test multiple displays, supported scaling and GPU-backed recording. They cannot establish cable, monitor, hotplug, physical input, boot, greeter or unowned GPU behavior. Leave those cases untested. Never change a host clock, use a host TTY or operate another user's desktop. Historical guest and physical results retain their original labels.

## Graphics on X11 and Wayland

The [26 December graphics results](https://github.com/putgd/put.gd-evidence/blob/2fd6ab61a3a984f07965c3bf737cba38b49ca5c2/records/2026-12-26-graphics-11794/README.md) show two measurements. A separate Qt program reports its own OpenGL renderer in the desktop session. It cannot tell how put.gd drew a frame. The recorder reports which encoder it used while writing video.

All four X11 images use [Xorg's dummy driver](../images/mint/files/etc/X11/xorg-lab.conf). The recorder can use the GPU directly through VA-API. Assigning a GPU to the pod does not enable hardware OpenGL on the dummy screen. In seven X11 runs, the pen and recording checks passed and VA-API encoded the video. The Qt probe reported `llvmpipe` in all seven, so each failed the hardware rendering check. Mint on AMD was blocked before either measurement.

On Wayland, the Qt probe found hardware OpenGL on both stock Fedora and NixOS. Fedora used software H.264 as expected. Both NixOS desktops used `x264enc` where VA-API was required. See [NixOS AppImage recording #4003](https://github.com/putgd/put.gd-desktop/issues/4003).

## Coverage of the old scheduled jobs

| Workload | Kubernetes coverage | What remains open |
| --- | --- | --- |
| Daily Imgur upload | The [nightly controller](../nightly/README.md) checks anonymous uploads from Mint. On an unchanged build, [the daily check](../nightly/evidence.py) reserves the day before contacting Imgur. | A failed check between releases produces a short record and fails the job. The controller leaves issue management to the team. |
| Nightly archive | The publisher verifies compact reports and sampled images after upload. The controller keeps private failed attempts with receipts, including failures followed by a successful retry. | Automated archiving, expiry and recovery checks for the old full bundles are missing. Keep existing recovery indexes, holds and the originals they reference. |
| Raw evidence copy | [Publication recovery](../nightly/README.md#recover-a-publication) protects pending reports and selected previews. | There is no scheduled second copy of raw evidence. A public report cannot restore the original run. Keep irreplaceable failure material private. |
| Weekly stress run | The weekly desktop matrix rotates through local actions. | Repeated stress testing under load is missing. A passing matrix gives no stress result. |

Leave the former machine timers off. Use the [retention rules](https://github.com/putgd/test-harness/blob/trunk/docs/testing/evidence-retention.md) when deciding which original files a failure needs. Never upload private archives to the evidence repository.
