# Quartermaster reliability review — December 9, 2026

**Follow-up requested by the owner:** Immediate alert pacing is now the default. The first-minute silence and
category rate limits described in the initial review below apply only to the optional Calm mode. The
[follow-up section](#follow-up-immediate-alerts-and-scan-continuity) records this change and the scan fixes.

**Performance and data-integrity follow-up:** The owner requested a further review preserving wardriving
behavior. The [performance section](#performance-and-data-integrity-review) records replay comparisons,
host measurements and additional reproduced failures. Full GitHub validation subsequently passed both
supported Python runtimes and the packaging jobs; [PR #16](https://github.com/valleytechsolutions/Quartermaster/pull/16)
records the latest tested commit and results. The initial local results below remain historical evidence.

## Result and scope

This review fixes reproducible alert-delivery, display and launcher integration problems on top of
`30a8f9c03963151c8532e95b39bfb4dbfe00fbd5` (`main`, version 1.5.1). The changes are on
`codex/alert-device-reliability`. They have not been released to either store.

The priority was the CardputerZero, both supported Waveshare DIY displays, RaspyJack coexistence, and the
CardputerZero/Gh0st store package. The existing automated suite also exercises GPS, Wi-Fi/Bluetooth adapters,
LoRa and USB nodes, SDR ownership, logs, uploads, settings, update handling and package construction with
injected hardware and services. Those tests do not establish that a physical adapter, speaker or live upload
account works on a particular device.

## Initial pass: confirmed problems and changes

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

The alert kind-to-tone mapping is unchanged. User-selected sounds are preserved on retry. The initial pass
retained startup silence and category rate limits; the owner's subsequent request moved those rules into the
optional Calm mode. Explicit quiet, mute, evidence thresholds and same-device deduplication remain in both
modes. See [Drive Alerts](guide/alerts.md#when-an-alert-shows-without-a-tone) for the current user-facing explanation.

The added queues and retries are bounded. There is at most one deferred sound per kind; waiting requests expire;
the tone worker sleeps when idle; the drive worker uses a timed wake only while a deferred sound exists. The
launcher connection uses nonblocking packets with no additional thread. Hardware CPU, memory, battery and
end-to-end speaker latency have not been benchmarked.

## Initial pass validation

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

The new launcher tests use real local socket pairs, which this host permits. These five blocked cases later
passed on the GitHub runners. The initial local suite is not being represented as a fully green result.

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
The live Gh0st catalog was also fetched directly and lists that exact version, size, checksum and download.
Quartermaster is not listed in its dropped-app file. The refreshed stock registry blob is
`20455a8e68ff444ccccce2c3339dde74abd4d2c1`. The latest public Quartermaster release is v1.5.1; these reviewed
changes remain unreleased.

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

The user's RaspyJack fork remains at `ffa465383eddab0c4139c28fdfee209519098c83`. The newer upstream RaspyJack
at `68e720576004e2fde5f7df9b28545346d756175f` already has a Quartermaster menu handoff: it releases the display
and GPIO/SPI resources, launches the correct standalone executable as the selected nonroot login user, and
restores its display/input on return. Its installer preserves configuration and refuses a hardware-package
mismatch. An installed standalone package at least as new as its bundled 1.4.23~raspyjack1 is reused.

The actual published RaspyJack store archive, 0.1.6-raspyjack1, was downloaded and its 29,972,424-byte size and
SHA-256 `4253ebdd8ce2bd2934dd5461c43db244bba781d2561db20e20805e73130b201d` verified against the registry. It
also contains the menu/display handoff, but its bundled Quartermaster manifest is only 1.3.1. That payload
directly uses an installed standalone Quartermaster; its first-time setup otherwise builds the older bundle.
Installing the eventual updated standalone package therefore benefits both handoffs without replacing their
bundle. Updating RaspyJack's bundled source is separate upstream distribution work.

Quartermaster's service conflict supports separate-service coexistence on a Pi. Enable only one display service
at boot. RaspyJack's menu handoff invokes the executable directly, so that service conflict is not involved.
A manual terminal launch still requires stopping another display owner; see [the DIY guide](diy.md). The manual
RaspyJack OS installer also changes launcher/audio services and is not equivalent to a side-by-side store install.

**Gh0st nested-launch limit:** The awake link is verified for a direct Quartermaster launch with
`GH0ST_SHELL_FD`. RaspyJack constructs a fresh child environment and does not forward that descriptor. A
Quartermaster launched inside RaspyJack on Gh0st therefore cannot use this link to prevent automatic idle
suspension. That route needs a RaspyJack lifecycle-forwarding change and physical verification; it is not covered
by the direct-launch awake fix. Until that is addressed, launch Quartermaster directly from Gh0st for a sustained
wardrive. Explicit lock or app switching still follows Gh0st's suspension policy.

Sources inspected:

- [CardputerZero package metadata](https://github.com/CardputerZero/packages/blob/main/pool/main/quartermaster/meta.json)
- [CardputerZero package release pointer](https://github.com/CardputerZero/packages/blob/main/pool/main/quartermaster/quartermaster_1.4.23_all.deb.release.json)
- [Published store registry](https://github.com/CardputerZero/CardputerZero.github.io/blob/main/generated/registry.json)
- [Live Gh0st store catalog](https://therezor.github.io/CardPuterZeroOS/store/catalog)
- [Gh0st application contract](https://github.com/valleytechsolutions/CardPuterZeroOS/blob/bd70f896237ee8bd46e90b3509531cdefbad9e6f/docs/apps.md)
- [Gh0st shell implementation](https://github.com/valleytechsolutions/CardPuterZeroOS/blob/bd70f896237ee8bd46e90b3509531cdefbad9e6f/crates/gh0st-shell/src/run.rs)
- [Gh0st optional DRM implementation](https://github.com/valleytechsolutions/CardPuterZeroOS/blob/bd70f896237ee8bd46e90b3509531cdefbad9e6f/crates/gh0st-ui/src/drm.rs)
- [RaspyJack installer](https://github.com/valleytechsolutions/Raspyjack/blob/ffa465383eddab0c4139c28fdfee209519098c83/install_raspyjack.sh)
- [Current upstream RaspyJack Quartermaster launcher](https://github.com/7h30th3r0n3/Raspyjack/blob/68e720576004e2fde5f7df9b28545346d756175f/payloads/reconnaissance/Quartermaster.py)
- [Current upstream RaspyJack Quartermaster installer](https://github.com/7h30th3r0n3/Raspyjack/blob/68e720576004e2fde5f7df9b28545346d756175f/scripts/install_quartermaster.sh)
- [Current upstream RaspyJack display handoff](https://github.com/7h30th3r0n3/Raspyjack/blob/68e720576004e2fde5f7df9b28545346d756175f/LCD_Config.py)
- [Checked RaspyJack store archive](https://github.com/CardputerZero/packages/releases/download/apt-pool/raspyjack_0.1.6-raspyjack1_arm64.deb)
- [Linux dropped-input event contract](https://docs.kernel.org/input/event-codes.html#ev-syn)

## Physical-device acceptance checks

The remaining work is an on-device acceptance pass. Record the OS version, Quartermaster build, audio output,
display and attached adapters with each result.

| Device or connection | Acceptance check |
| --- | --- |
| CardputerZero on stock OS | Install the candidate; open settings, preview each assigned tone and confirm the selected sound on the built-in speaker. In Immediate mode, verify a new eligible detection at startup and two different devices of the same kind in quick succession. Verify repeated packets from one device remain deduplicated. Select Calm separately to check its optional startup silence and cooldowns. |
| CardputerZero on Gh0st | Repeat speaker checks; leave a foreground drive running beyond the configured automatic screen timeout and confirm logs, GPS and alerts continue. Stop the drive and confirm normal idle timeout resumes. Lock/switch/resume and check display and modifiers. Explicit suspension is expected on lock or app switch. |
| Waveshare 1.44-inch ST7735, 128×128 | Check rotation, all GPIO keys, top/bottom alert placement, long text and counters. Confirm sound through the Pi's actual audio output; the HAT itself has no speaker. |
| Waveshare 1.3-inch ST7789, 240×240 | Repeat layout/input/audio checks, including alert text wrapping and a prolonged scan. |
| Pi with RaspyJack installed | Start each display service in turn; confirm the other is stopped before the HAT changes owner. Reboot with only the intended display service enabled. Test the existing RaspyJack menu handoff with the standalone candidate, then return and confirm its GPIO/SPI/display input works. Separate device/WebUI services must remain available. |
| GPS and Wi-Fi/Bluetooth | Verify a real fix and timestamps, log growth, scan counts, USB unplug/replug and recovery. Inspect exported coordinates and rows after a session. |
| Attached LoRa nodes, USB radios and SDR | Check the specific attached models, mode ownership, reconnect behavior and return to wardrive. Confirm that one mode releases hardware before the next acquires it. |
| Uploads and store update | Use the user's configured account to verify an intended upload, then check the published release's actual registry version/download before concluding that store users have received the fix. |

Keep this as a draft until those device checks and the normal CI gates are reviewed. The candidate packages
retain version 1.5.1 for build validation; release work should assign the next version consistently, create the
appropriate Cardputer/Pi releases, and update the store through the existing publication workflow. No release
tag, merge, store submission or hardware installation was performed as part of this review.

Release acceptance must cover distribution as well as source: choose the next version, build the reviewed
Cardputer and Pi packages, publish the corresponding versioned assets, update the stock store's version,
size, checksum and dependency metadata, then verify the regenerated Gh0st catalog and actual downloads.
RaspyJack should launch the installed standalone version on both display profiles. A successful source build
or an older store listing is not proof that users have received these changes.

## Follow-up: immediate alerts and scan continuity

The owner asked why cooldowns exist and requested immediate sounds for newly detected eligible devices. The
old first-minute silence and longer category limits were introduced under the 1.2.2 changelog's calmer-alert
policy. They reduce repetitive notifications; they are separate from scan scheduling and power protection.

**Alert pacing now defaults to Immediate**, including for existing configuration files with no pacing key.
Calm retains the previous rules as an explicit option. Immediate removes startup silence, category/global
tone gaps, hourly limits and automatic category flood muting. The assigned sound and volume are retained for
each distinct alert; a category name alone no longer coalesces different new devices. Recon also uses distinct
audio requests in Immediate mode while retaining its own per-device eligibility rules.

One speaker still plays one sound at a time. Immediate requests have a fixed thirty-second freshness window
and at most 64 waiting entries; ordinary Calm requests keep their ten-second audio deadline. Higher-priority
audio can interrupt a lower-priority immediate request, which is retained while fresh. A burst exceeding the
speaker's capacity can still expire or displace queued audio. Repeated sightings of one device, merged
Wi-Fi/Bluetooth identities, selected evidence/RSSI thresholds and explicit quiet/mute/silence continue to apply.
Changing exclusion lists cancels affected queued Drive Alerts so stale requests cannot bypass the new choices.

The Wi-Fi audit confirmed repeated sweeps with `wifi_pause=0.0` by default and one worker per adapter. Alert
playback does not block those workers. NetworkManager/driver timing, a user-selected pause and Power guard are
preserved. Rejected `nmcli` requests and a missing `nmcli` now reach the existing visible error/retry path;
accepted empty scans remain successful. Kernel event completion and the polling fallback retain their existing
behavior. Actual per-channel coverage and cadence still require the device's radio/driver measurements.

Bluetooth uses a long-lived BlueZ LE discovery session. The default one-second setting controls how often
results are read, followed by that wait; it does not repeatedly turn discovery off and on. The normal scanner
uses one controller and requests LE, while fox hunt has a separate multi-controller path. The prior broad claim
of active Classic discovery was corrected in the documentation. Existing Classic cache-record parsing remains.

A confirmed BLE bug discarded changed names, advertised UUIDs and manufacturer/service payloads when RSSI
stayed the same. Both wardrive detection and Recon now reclassify changed evidence while identical cache
snapshots remain suppressed. Metadata alone does not move the wardrive GPS observation or add Recon signal,
location or following-history points. CardputerZero/DIY BlueZ calls now have explicit four-second RPC timeouts,
with three seconds for StopDiscovery; a multi-call open or reconnect can take longer. Controller paths are
matched with a boundary so `hci1` cannot accidentally include `hci10` devices.

Regression coverage includes immediate startup, distinct same-kind alerts, duplicate observations, explicit
controls, queue bounds/expiry, interruption/retry, device-specific cancellation, all three display profiles,
Recon sound shutdown, same-RSSI evidence and GPS-history preservation, BlueZ timeouts/reconnects, and Wi-Fi
request refusal/recovery. The three settings reference pictures were regenerated and inspected after adding
the pacing setting. Full-suite validation also exposed a notification-ordering bug: a late speaker failure could
replace a just-issued Saved or Quiet confirmation. The speaker warning now waits for the active confirmation
to expire and then appears once; deterministic regression cases cover both actions.

Follow-up full-suite and package results are recorded on
[PR #16](https://github.com/valleytechsolutions/Quartermaster/pull/16); the table above preserves the initial
pass's local test evidence.

## Performance and data-integrity review

### Reviewed baseline and history

The baseline remains main commit `30a8f9c03963151c8532e95b39bfb4dbfe00fbd5`, version 1.5.1. A fresh fetch
confirmed that main had not moved during the review. The pushed history includes the 1.4.17 scan scheduling
changes, 1.4.23 hotplug/fox hunt work, 1.5.0 radio/log-report features, the 1.5.1 detection changes, R36 support
and the latest GPS fix. Their current implementation and relevant regression suites were included in the audit.

The available `claude/project-thread-e9kozp` branch ends at
`2614ef2fd411bafe80f30a415b4b8cecec526b17` and still identifies itself as 1.4.19. Its separate history must not
be mistaken for a newer release than main. This review builds on current main; it does not roll back to that
work branch or merge the older open pull requests wholesale. Unpushed local work or a separate Claude session
cannot be inspected through this repository.

### Collection remains identical in deterministic replays

The same input trace was replayed against untouched main and the candidate: 120 Wi-Fi networks seen by two
adapters, 80 Bluetooth addresses, 72 time steps, initial missing GPS, later GPS loss/recovery, movement,
duplicate snapshots, changed advertising evidence at unchanged RSSI, and delayed node observations. The
comparison covers both logging modes, filters enabled/disabled, and alerts enabled/disabled: eight runs on
each version. Actual WiGLE and summary-file bytes, device/sighting counters, and skipped-fix counts matched.

| Logging mode | Filters | Wi-Fi devices | Bluetooth devices | Logged data rows | Main/candidate result |
| --- | --- | ---: | ---: | ---: | --- |
| Closest + furthest | Default collection | 120 | 80 | 400 | Identical, with alerts on and off |
| Full track | Default collection | 120 | 80 | 2,320 | Identical, with alerts on and off |
| Closest + furthest | Signal, band, address, hidden-name and ignore filters | 41 | 36 | 143 | Identical, with alerts on and off |
| Full track | Same filters | 41 | 36 | 818 | Identical, with alerts on and off |

The permanent `tests/test_wardrive_alert_integrity.py` regression repeats the four configurations with
alerts off, Immediate and Calm. All three paths must save identical data and counters, while Immediate
requests the eight expected assigned sounds. These are injected radio/GPS observations, not an RF reception
benchmark or a claim that a real radio hears every packet.

### Additional reproduced failures and fixes

| Failure | Fix and regression evidence |
| --- | --- |
| A slow alert-file flush/sync held the same lock used by BLE listening state, banner/status reads and Quiet. | A separate file lock preserves write/flush/sync order and stop-time durability while those controls proceed. An injected blocked sync proves the controls complete before the disk operation is released and the complete geotagged record is retained. |
| An alert already being written could sound after a confidence, signal or My alerts setting had excluded it. | The sound path rechecks the current filters before enqueue, preserving explicit My/Dragon and incident rules. Controlled mid-write changes cover the race. |
| A queued tone could expire while its output route was being prepared, then start anyway. | The final launch path checks the original deadline again before creating the player process. |
| Evicted BLE addresses stayed reachable through handoff links, defeating the 4,096-device alert-map limit. | Eviction detaches only the discarded address's handoff links. Retained devices keep their alert/dedup state. Rotating-address regressions preserve classification, distinct concurrent devices and the complete alert log. |
| More than 20,000 cached BLE addresses caused history to be cleared, making the next unchanged read look fresh. | Both Wardrive and Recon prune only addresses absent from the current successful snapshot under cache pressure. Tests cover 20,001 unchanged records, changed/new/departed/returning devices and scan errors. This bounds accumulated absent history relative to current scan input; it is not an absolute 20,000-record cap when BlueZ itself returns a larger live snapshot. |
| Stop could return during a delayed Bluetooth startup, after which the old attempt activated discovery. A shared connection also made late cleanup unsafe for a successor. | Each scanner owns a private D-Bus connection, using the same connection mode already present for R36. Short state/generation checks prevent a cancelled attempt from publishing itself as current. RPCs and connection cleanup run outside that state lock. Each worker closes its captured scanner on exit and discards results returned after stop. Recon refuses restart until its previous workers have finished. Normal LE discovery remains long-lived between reads; this does not add a new library or change radio transport. |
| Waveshare Pan details consumed once-only power/speaker notice flags while hiding their display. | Both notices stay pending until a visible view returns. Both HAT layouts preserve power-first ordering and once-only speaker reporting. |

### Measured host costs and remaining hardware measurements

Measurements below use CPython 3.13.5 on this execution host, with injected hardware. They support comparisons
of the code paths; they do not predict CardputerZero frame rate, SD latency, power use or radio throughput.

- With 412 representative rows, compose-time medians were about 0.47 ms on the Cardputer layout, 0.16 ms on
  128-by-128 and 0.23 ms on 240-by-240. Baseline medians were about 0.50, 0.14 and 0.26 ms respectively. There
  is no measured across-the-board rendering speedup to claim. A 10,000-row timestamp-tie workload remains
  dominated by existing recent-row selection at about 2.5 ms on this host.
- For 1,010 unchanged 320-by-170 frames, the framebuffer writer now writes the first 108,800-byte image once,
  versus 109,888,000 written bytes in the baseline. It still compares mapped pixels before skipping, preserving
  recovery after another framebuffer writer. Changed frames retain the normal conversion/write path.
- In a profiled burst of 4,096 synthetic flagged devices, 64 at a time, offer-time medians stayed near 0.36 ms,
  no alert inputs were dropped, and all 4,096 alert records were retained. The undrained speaker queue stayed
  at its 64-request bound, replacing 4,032 requests under this deliberately excessive burst. This demonstrates
  bounded backlog, not delivery of every tone in an impossible-to-play burst. Existing twin matching dominated
  classification time; that logic was retained to avoid changing physical-device deduplication.
- In a separate 20,000-address BLE rotation workload, the original handoff links kept 20,000 device objects
  reachable although only 4,096 remained in the map. Traced Python memory was 38.97 MiB. The eviction fix kept
  4,096 reachable objects at 8.87 MiB current / 10.68 MiB peak, with the same single deduplicated alert counting
  all 20,000 sightings and no input drops. These figures describe the injected workload's traced allocations,
  not the complete process or physical-device RAM usage.
- For 1,000 stable Bluetooth snapshots containing a name, UUID and small manufacturer/service payloads, the
  new evidence comparison took about 1.51 ms per read versus 0.063 ms for the former RSSI-only comparison,
  retaining about 674 KB of additional cache state. This measured cost buys recognition of changed evidence
  at unchanged RSSI. It excludes D-Bus, the classifier, GPS, disk and the device's slower CPU.

The physical acceptance matrix above remains necessary. A useful device session records real scan cadence,
temperature/power behavior, GPS continuity, audio delivery and saved-row growth together, including USB
unplug/replug and a sustained drive with the actual adapter and SD-card combination. No synthetic timings
in this review establish those hardware outcomes.
