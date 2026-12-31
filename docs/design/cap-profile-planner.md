# Read-only cap host-profile planning

`tools/cap_profile_plan.py` is the read-only diagnostic for the retained host migration. It does not switch a cap, enable a rail, open GPIO/SPI/serial, alter a setting, write a boot file, flash firmware or reboot. It has no apply action. Normal Scout/LoRa selection uses the separate owned runtime and remembered-cap transactions described in [Switch cap](../guide/switch-cap.md). The legacy migration paths below describe hosts without a remembered-cap owner; they cannot override that owner's baseline.

The explicit target is `lora` or `scout`. Run it from the reviewed installation with the application and hardware users closed:

```sh
sudo python3 tools/cap_profile_plan.py --target lora
sudo python3 tools/cap_profile_plan.py --target scout
```

The command emits JSON and returns 0 for a reviewable plan or existing pending reboot, 1 for a blocked check, and 2 for invalid command-line arguments. `ready` describes the plan's source and ownership checks. It does not mean the fitted cap has been identified or that a hardware change is safe without the listed checks.

## Ownership and supported hosts

Planning is limited to the existing `quartermaster-scout-companion-migration-v1` owner on its exact reviewed CM0 image and kernel. Independently prepared hosts are reported as blocked, even if Scout currently works. The tool does not adopt their boot files or manufacture receipts.

It reuses the migration owner's protected receipt/artifact loader, original configuration validator, exact owned-file comparisons and overlay manifest validation. The original saved `config.txt`, its candidate consisting of that exact baseline plus the reservation suffix, the display overlay, reservation overlay, firmware backup and firmware candidate must agree with the owner's evidence. Approval, when present, must be the protected exact current Companion profile. A foreign or changed file is retained for its existing owner.

The inspected running device tree must match the expected display at SPI0 CS0 and either the released Scout chip-select profile or the restored LoRa SPI0.1 profile. This is structural kernel evidence. It does not open the cap or read its identity, and it does not replace the migration owner's physical pin-function, power, display, audio, controls or GPS checks.

Quartermaster, packet-capture applications, the native Scout worker, open GPIO/SPI/serial descriptors and retained GPIO memory mappings block a plan. Inspection does not create a lock or claim a device. A returned plan is a snapshot; any future apply workflow must repeat the ownership and active-user checks immediately before each transaction and before probing hardware.

## Result fields

| Field | Meaning |
| --- | --- |
| `target` | Explicit requested profile; no accessory is guessed. |
| `current` | Exact normal-boot configuration on disk: `scout`, `lora`, or `unknown`. `lora` names the reviewed baseline capable of exposing LoRa SPI, not a detected cap. |
| `live` | Structurally verified running kernel profile, independent of the file on disk. |
| `pending` | Profile already restored on disk but not yet reflected by the running kernel. A rolled-back Scout host can therefore report `current: lora`, `live: scout`, `pending: lora`. |
| `approval` | Exact protected approval is `approved`, `absent`, or not yet verified (`unknown`). |
| `status` | `ready`, `pending`, or `blocked`; never an installation or physical acceptance result. |
| `blocked` | Check name and readable reason. Blocked results contain no actionable steps. |
| `steps` | Ordered existing-owner operations, operator checks and exact before/after hashes where applicable. They are descriptions, not executed commands. |
| `requires_reboot` | Whether the requested transition or an already pending rollback needs a later boot. `false` on a blocked result makes no promise about eventual recovery. |
| `read_only`, `apply_supported`, `hardware_verified`, `settings_changed` | Always `true`, `false`, `false`, `false` respectively. |

## Scout to LoRa

For a verified owned Scout host, the plan first revokes the exact Companion approval through its existing owner. It then describes migration rollback, which restores the saved baseline, removes only the owned reservation overlay and retains recovery evidence. The cap is exchanged only after shutdown and power disconnection. The restored kernel profile requires a normal boot and display/controls/audio checks before an eligible, idle LoRa check.

The running Scout reservation is not removed in place. SPI0.0 belongs to the display. Opening another SPI device with `no_CS` and driving BCM7 manually would not establish exclusive ownership against display transfers. This tool does not attempt that fallback, unload a display driver or manipulate the header USB mux.

## Returning to Scout

The current migration owner is not a general fast accessory switch. After its rollback, a return to Scout needs its existing staged trial workflow again: verified intended firmware and recovery, detached and seated trial acceptance, promotion, a separate verified normal boot, then protected approval. Previously archived firmware files do not prove which firmware a newly fitted Scout contains. The plan retains that prerequisite rather than declaring an untested direct switch ready.

If rollback has already restored the baseline but it has not booted yet, the LoRa plan reports the pending reboot. A request to reverse back to Scout at that point is blocked until the baseline is booted and checked. Incomplete migrations and unknown combinations remain with their existing owner.

The saved Top connector selection is also independent. The final plan step calls for reviewing its effective/pending state; the tool does not change saved settings, USB routing, power, GPS selection, monitor choice or scan scheduling.

## Validation limits

Tests build synthetic Linux host trees and reuse the migration owner's test workflow to create valid receipts. They cover exact Scout rollback plans, a no-change Scout plan, missing approval, return-to-Scout prerequisites, pending reboot, changed artifacts/permissions/symlinks, foreign boot inputs, active owners, unknown live SPI maps, changing inspection state and CLI behavior. Snapshots and mutation-function tripwires verify planning leaves files untouched.

No physical cap exchange or boot-profile transition is performed by these planner tests. The separate `cap_profile_switch.py`, `cap_runtime.py` and `cap_preference.py` owners implement supported runtime activation and remembered startup restoration. Their transaction tests and physical acceptance are distinct from this read-only planner's results.
