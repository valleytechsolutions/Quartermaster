# Memory retention during dense recordings

Quartermaster limits the detailed device records kept in the live tracker. The limit applies to the combined Wi-Fi and Bluetooth working set, not the lifetime number of identities in the recording.

| Recording mode | Pressure threshold | Retirement target |
| --- | ---: | ---: |
| Closest and furthest | 25,000 retained records | 24,744 retained records |
| Full tracks | 35,000 retained records | 34,744 retained records |

These are existing memory thresholds, not user settings. Previously, retirement also required a record to have been unheard for two minutes. Dense arrivals could therefore exceed the threshold even when upkeep ran normally. Pressure retirement now considers the oldest retained records regardless of their age.

Memory is checked every 256 observations within a Wi-Fi or Bluetooth input batch, at each batch boundary, and during ordinary upkeep. When the threshold is exceeded, records are processed in groups of at most 256 until the retirement target is reached. Each group releases the engine lock before the next group. Selection follows the tracker's existing last-observation order; it does not sort or copy the entire drive history.

The target is one group of 256 below the threshold. It used to be a fifth below, so one scan in every few hundred had to write about 5,000 records before its radio could start again. The peak is unchanged; between retirements more records stay in memory than before.

## Garbage collection

Device records contain no reference cycles and are freed by reference counting. Python's full collections still walk every live record with all threads stopped, and bring back any of their pages that were swapped out. Once a minute, upkeep collects what was made since the last time and sets the survivors aside with `gc.freeze()`. They are still freed normally when they retire. A reference cycle that is set aside and dropped later stays in memory until the next drive starts, which releases everything set aside.

## Persistence before retirement

The pressure path takes the persistence lock before the engine lock, matching checkpoint ordering. While handling one group, it:

1. Selects the oldest live records without removing them.
2. Offers their pending strongest and weakest observations to the existing log writer. An endpoint is marked accepted only after that write succeeds.
3. Appends the records' summary rows to the summary fragment, including visit ownership for closest-and-furthest recording.
4. Removes those exact record objects only after their pending observations and summary rows have been accepted.

The current journal cannot rotate between writing a group's pending observations and accounting for them. Retirement retains compact endpoints for identities already represented in that journal. If an identity returns before rotation, its new live record inherits the journal's existing endpoints. Rotation clears that compact state using the existing part lifecycle. Final summary accounting still uses the visit that owns each retained log row.

This follows the existing writer buffering, synchronization and checkpoint policy. Acceptance by a writer is not a new guarantee that a sudden power loss cannot lose buffered data.

## Contention and storage errors

The thresholds are conditional working-set limits, not absolute process-memory ceilings. In a single uninterrupted input stream with available persistence, checks permit up to one 256-observation interval beyond the threshold. Multiple producers, an active checkpoint or endpoint flush, input batches, compact journal state and other application data can add temporary memory use.

A busy checkpoint is allowed to finish; scanning does not wait for its persistence lock. A later batch or upkeep pass retries retirement. If storage cannot accept the necessary rows, accepted records remain in memory rather than silently disappearing. Once this prevents retirement above the count threshold, further eligible Wi-Fi and Bluetooth recording observations are paused, including repeat sightings. Scanning, GPS and alert classification continue; observations omitted from recording are counted separately by kind.

While paused, persistence retries are limited to one attempt every four seconds. Admission resumes only after successful retirement reaches the target working set. Live warnings, the saved summary, performance reports and Diagnostics retain the omitted-observation count after recovery. A permanent rollback or summary-ownership error remains paused until the user stops and starts a new recording. This bounds further recording growth during a storage fault; it does not bound an operating-system I/O call that never returns.

If a summary append fails partway through, it is truncated back to its starting offset, including any complete rows written by that failed group. The group remains live and can be retried without duplicating summaries. If rollback itself fails, the fragment is preserved as evidence and a new final summary is refused instead of reporting duplicate or incomplete accounting as successful. A persistent summary-ownership error also prevents retirement.

Storage warnings remain visible after a transient error. They do not permanently disable otherwise healthy retirement: each attempt checks whether a new write failure occurred, and successful later attempts may proceed while the earlier warning remains.

## Counters and optional recording without GPS

Live counters retain their established visit semantics. An identity that was retired and is later heard again creates a new live visit, so a live count is not an exact lifetime distinct-identity index. Saved summary rows retain all visits. Closest-and-furthest log compaction continues to select the appropriate endpoints within each part; retirement does not turn intermediate observations into additional final endpoints merely because their live records changed.

For optional recording without GPS, summary-only and local-row modes preserve their existing local data before retiring records. Local rows remain separate from located upload rows and never acquire invented coordinates. When recording without GPS is Off, unlocated display observations do not create files, consistent with the existing behavior.

## Scope

This changes tracker retention and summary handoff. It does not change radio channel assignments, scan dwell or timing, adapter capabilities, GPS parsing, Scout behavior, saved settings or the user's Monitor choice. Alert admission remains before observation logging for both Wi-Fi and Bluetooth input batches.

The focused preservation tests cover dense recent observations, pending endpoints, duplicates, reappearance, mixed Wi-Fi and Bluetooth, part rotation, no-GPS modes, checkpoint contention, write rejection, partial summary rollback and recovery. These tests establish software behavior under their supplied conditions; they do not establish physical long-drive or storage-device performance.
