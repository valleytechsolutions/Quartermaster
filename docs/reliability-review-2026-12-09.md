# Quartermaster reliability review — December 9, 2026

## Result and scope

This review fixes reproducible alert-delivery, display and launcher integration problems on top of
`30a8f9c03963151c8532e95b39bfb4dbfe00fbd5` (`main`, version 1.5.1). The changes are on
`codex/alert-device-reliability`. They have not been released to either store.

The priority was the CardputerZero, both supported Waveshare DIY displays, RaspyJack coexistence, and the
CardputerZero/Gh0st store package. The existing automated suite also exercises GPS, Wi-Fi/Bluetooth adapters,
LoRa and USB nodes, SDR ownership, logs, uploads, settings, update handling and package construction with
injected hardware and services. Those tests do not establish that a physical adapter, speaker or live upload
account works on a particular device.

## Confirmed problems and changes

| Area | Finding | Resulting behavior |
| --- | --- | --- |
| Audio launch and playback | A failed player launch or early nonzero player exit could consume the queued alert. The worker could stop checking an active player when the queue was empty. | The original selected tone and volume remain eligible for a bounded retry, even without another detection. The original ten-second freshness deadline is retained. |
| Audio fallback | A failed PipeWire attempt could switch the backend for a later alert while losing the current one. | The still-fresh current request retries through ALSA. Missing or unusable `pw-play` also falls back. |
| Audio cancellation | Quiet, stop or a settings change could occur while a sound was being synthesized or its output route was being discovered. | A cancellation generation prevents the stale request from launching. A stuck child is terminated, then killed/reaped with bounded waits if necessary. |
| Multiple alert kinds | An otherwise eligible alert arriving during the shared eight-second sound interval could be discarded permanently. | One waiting request per kind is retained for at most thirty seconds. Dispatch rechecks current quiet, mute, skip, ignore and flood controls. Repeated sightings do not extend the deadline. |
| Gh0st foreground activity | Automatic screen timeout can stop the foreground process group, including radio and audio workers. | Quartermaster sends the launcher's `awake` state while active work needs to continue, then releases it when idle or closing. Explicit lock and app switching retain normal launcher suspension. |
| Keyboard resume | A dropped evdev queue could contain stale key events or lose Shift/Caps Lock changes. | Events are discarded through the next synchronization boundary, then current modifier state is read. Recovery is tracked separately for each input descriptor. |
| Cardputer framebuffer | Visible x/y offsets were ignored and the row-stride parser did not read the complete 32-bit field. | Draw and clear use the visible rectangle with bounds checks. Resources close even after a failed clear. Identical frames avoid writes only when the visible mapped pixels still match, so another writer cannot leave a stale picture behind. |
| Waveshare alerts | A top-positioned wardrive banner could cover the timer/GPS line and counters. | Both the 128×128 and 240×240 layouts place it below the timer and all three counter rows. Long text is fitted to the available space. |
| RaspyJack screen ownership | The two display services could contend for the same HAT and GPIO buttons. | The Quartermaster service conflicts with and orders against `raspyjack.service`. Starting one stops the other before screen ownership changes. Separate RaspyJack device and WebUI services are not stopped. |
| Package requirements | Debian metadata allowed Python 3.9 although the application supports Python 3.11 and later. | Both package variants now declare Python 3.11 as the minimum. |

The alert kind-to-tone mapping is unchanged. User-selected sounds are preserved on retry. Intentional controls
also remain: the first minute of a drive is silent, each kind has its own cooldown, hourly and flood limits apply,
and higher-priority sounds may interrupt lower-priority playback. A visible alert is therefore not always an
audio request. See [Drive Alerts](guide/alerts.md#when-an-alert-shows-without-a-tone) for the user-facing explanation.

The added queues and retries are bounded. There is at most one deferred sound per kind; waiting requests expire;
the tone worker sleeps when idle; the drive worker uses a timed wake only while a deferred sound exists. The
launcher connection uses nonblocking packets with no additional thread. Hardware CPU, memory, battery and
end-to-end speaker latency have not been benchmarked.

## Validation

The supported environments were reproduced with Python 3.11/Pillow 9.4/numpy 1.24.2 and
Python 3.13/Pillow 11.1/numpy 2.2.4. Pyserial, PyYAML, pytest and pyflakes were installed. The store's pinned
install policy was present, and Debian package tests built and inspected real `.deb` files.

| Check | Result |
| --- | --- |
| Untouched `main`, complete Python 3.13 suite | 3,003 passed, 34 skipped, 5 failed because of this execution host's local socket restriction. |
| Changed code, complete Python 3.13 suite | 3,093 passed, 34 skipped, the same 5 environment-related failures; no additional failures. |
| Changed code, complete Python 3.11 suite | 3,093 passed, 34 skipped, the same 5 environment-related failures; no additional failures. |
| Alert-specific tests | 163 passed, including 35 new reliability cases. |
| Launcher, update and architecture tests | 461 passed. |
| Packaging, Pi installation and Pi image tests | 144 passed. |
| Final shared-framebuffer guard, launcher and keyboard tests | 73 passed on Python 3.13 and 73 passed on Python 3.11, including three external-writer regression cases added after the complete-suite run began. |
| Cardputer and Pi packages | Both built successfully with the correct Python dependency. |
| Current upstream store path policy | No rejected paths in the Cardputer package. |
| Node firmware host protocol tests | 5,605 checks, zero failures with AddressSanitizer and UndefinedBehaviorSanitizer. LeakSanitizer had to be disabled because this host's tracing environment does not support it. |
| Documentation checks | 91 passed after the review report and guides were updated. |
| Static checks | `pyflakes quartermaster tests tools` and `git diff --check` are clean. |

Focused test counts overlap and must not be added together. The final framebuffer guard checks current mapped
pixels before taking the unchanged-frame fast path; it does not change normal RGB565 output. The normal
contiguous 320×170 framebuffer needs a read of about 109 KB only for a frame that otherwise would have been
skipped. Padded layouts compare visible rows. Both packages were rebuilt after this final guard, and the
Cardputer package was checked again against the current store policy.

### Environment-related failures

This host returns `EPERM` when a test creates a fresh `AF_UNIX/SOCK_SEQPACKET` socket. The untouched baseline
fails the same five tests. Two need a local packet listener; three expect a nonexistent socket to be reported
as missing but instead receive a permission error before a connection is attempted. These failures were not
suppressed or converted into passing assertions:

- `tests/test_all_listen.py::test_the_helper_stays_up_while_a_usb_reset_still_counts_against_its_port`
- `tests/test_deepscan.py::test_the_settings_screen_shows_deep_scan_off_and_says_when_the_helper_is_missing`
- `tests/test_pi_words.py::test_the_radio_helper_state_comes_in_the_words_of_the_device`
- `tests/test_radiod.py::test_the_app_reads_the_helper_state`
- `tests/test_radiod.py::test_a_helper_whose_file_was_replaced_ends_as_soon_as_no_app_is_connected`

The new launcher tests use real local socket pairs, which this host permits. The five blocked cases still need
an unrestricted Linux runner; a local suite with five failures is not a fully green suite.

### Visual review

The existing DIY image comparisons pass. New top-alert renderings for both display sizes were inspected:
short and long messages leave the timer, GPS status, Wi-Fi count, Bluetooth count, row count and footer visible.
Pixel assertions cover the protected regions. Existing committed reference images were not overwritten to
conceal a difference.

## Store and operating-system compatibility

At review time, the upstream CardputerZero package metadata and registry point to **1.4.23**, while this source
checkout is **1.5.1**. The registry lists the upstream 1.4.23 package as 3,110,984 bytes with SHA-256
`e1c7441bc3e2c3bba08f870daaa5b02234447e3fe2fe0a145c324539e0e9ea11`. Gh0st uses the same M5 package registry;
it does not need a separate Quartermaster package format. A source change alone does not update store users.

The current upstream install-path policy was checked in addition to the repository's pinned test policy.
The current policy's Git blob is `f2e27e99f7968260cd4076874d0b8d3daf7abd12`. The package retains the expected
APPLaunch executable, desktop entry, icon, permissions and unprivileged radio helper. Firmware dependency
alternatives continue to allow `gh0st-wifi` on Gh0st.

Gh0st integration was reviewed against `CardPuterZeroOS` commit
`bd70f896237ee8bd46e90b3509531cdefbad9e6f`. The application uses only the `awake` protocol and does not send
`hello` to claim cooperative background rendering. It owns and validates the inherited descriptor, prevents
inheritance by subprocesses, and preserves it only for its explicit self-update exec. Default Gh0st framebuffer
resume restores saved app pixels. The defensive mapped-pixel check also handles pixels changed by another
writer, including the optional DRM backend's different restoration path.

RaspyJack's installed display service was confirmed against its installer at commit
`ffa465383eddab0c4139c28fdfee209519098c83`. This change supports coexistence on the same Pi image; it does not
add Quartermaster as an embedded RaspyJack menu application. Enable only one display service at boot. A manual
terminal launch still requires stopping the other display service first; see [the DIY guide](diy.md).

Sources inspected:

- [CardputerZero package metadata](https://github.com/CardputerZero/packages/blob/main/pool/main/quartermaster/meta.json)
- [CardputerZero package release pointer](https://github.com/CardputerZero/packages/blob/main/pool/main/quartermaster/quartermaster_1.4.23_all.deb.release.json)
- [Published store registry](https://github.com/CardputerZero/CardputerZero.github.io/blob/main/generated/registry.json)
- [Gh0st application contract](https://github.com/valleytechsolutions/CardPuterZeroOS/blob/bd70f896237ee8bd46e90b3509531cdefbad9e6f/docs/apps.md)
- [Gh0st shell implementation](https://github.com/valleytechsolutions/CardPuterZeroOS/blob/bd70f896237ee8bd46e90b3509531cdefbad9e6f/crates/gh0st-shell/src/run.rs)
- [Gh0st optional DRM implementation](https://github.com/valleytechsolutions/CardPuterZeroOS/blob/bd70f896237ee8bd46e90b3509531cdefbad9e6f/crates/gh0st-ui/src/drm.rs)
- [RaspyJack installer](https://github.com/valleytechsolutions/Raspyjack/blob/ffa465383eddab0c4139c28fdfee209519098c83/install_raspyjack.sh)
- [Linux dropped-input event contract](https://docs.kernel.org/input/event-codes.html#ev-syn)

## Physical-device acceptance checks

The remaining work is an on-device acceptance pass. Record the OS version, Quartermaster build, audio output,
display and attached adapters with each result.

| Device or connection | Acceptance check |
| --- | --- |
| CardputerZero on stock OS | Install the candidate; open settings, preview each assigned tone and confirm the selected sound on the built-in speaker. Start a drive, pass the intentional first-minute silence, and use controlled test detections to check same-kind cooldown and different-kind delivery. |
| CardputerZero on Gh0st | Repeat speaker checks; leave a foreground drive running beyond the configured automatic screen timeout and confirm logs, GPS and alerts continue. Stop the drive and confirm normal idle timeout resumes. Lock/switch/resume and check display and modifiers. Explicit suspension is expected on lock or app switch. |
| Waveshare 1.44-inch ST7735, 128×128 | Check rotation, all GPIO keys, top/bottom alert placement, long text and counters. Confirm sound through the Pi's actual audio output; the HAT itself has no speaker. |
| Waveshare 1.3-inch ST7789, 240×240 | Repeat layout/input/audio checks, including alert text wrapping and a prolonged scan. |
| Pi with RaspyJack installed | Start each display service in turn; confirm the other is stopped before the HAT changes owner. Reboot with only the intended display service enabled. Check that separate device/WebUI services remain available. |
| GPS and Wi-Fi/Bluetooth | Verify a real fix and timestamps, log growth, scan counts, USB unplug/replug and recovery. Inspect exported coordinates and rows after a session. |
| Attached LoRa nodes, USB radios and SDR | Check the specific attached models, mode ownership, reconnect behavior and return to wardrive. Confirm that one mode releases hardware before the next acquires it. |
| Uploads and store update | Use the user's configured account to verify an intended upload, then check the published release's actual registry version/download before concluding that store users have received the fix. |

Keep this as a draft until those device checks and the normal CI gates are reviewed. The candidate packages
retain version 1.5.1 for build validation; release work should assign the next version consistently, create the
appropriate Cardputer/Pi releases, and update the store through the existing publication workflow. No release
tag, merge, store submission or hardware installation was performed as part of this review.
