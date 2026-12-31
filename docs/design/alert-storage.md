# Drive alert storage

Drive alert classification and notification admission run separately from alert-log storage. A storage delay in one accepted record must not hold the detector behind that record when the next alert arrives. The primary WiGLE recording, GPS, channel allocation, Monitor selection, detection thresholds, banner policy and sound priorities are independent of this change.

## Bounds and accounting

The production threaded watcher serializes records into immutable ASCII JSONL strings, then offers them to one storage worker. The retained storage backlog is bounded by both **1,024 records** and **1 MiB of serialized payload**, including the in-flight record. The detector's existing bounded input queues, batches, recent-device state and display history are separate allocations. Serialization of an unusually large individual input can allocate a temporary string before the byte limit rejects it; this limit is not a ceiling for the entire alert subsystem.

The storage queue never waits for disk capacity. A full queue refuses the newest complete record, counts that refusal, and keeps existing accepted records in order. Notification admission has already happened and does not wait for this refusal. Indefinitely failing storage cannot provide both bounded memory and lossless logging; refusal and I/O errors must remain visible rather than silently claiming that every alert was saved.

Status fields describe this session:

| Field | Meaning |
| --- | --- |
| `storage_pending` | Accepted records waiting or being written. |
| `storage_bytes` | Serialized bytes retained for those records. |
| `storage_accepted` | Records admitted to the storage queue. |
| `storage_written` | Records successfully appended and flushed, with the periodic file sync attempted when due. This is not a per-record power-loss guarantee. |
| `storage_failed` | Accepted records whose write or required periodic sync failed. A failed sync can leave an appended record whose durability is uncertain. |
| `storage_discarded` | Accepted records cancelled before their write completed. Previously written rows removed by an explicit discard are not retroactively counted here. |
| `storage_dropped` | Explicit record refusals, such as full backlog, invalid serialization or insufficient free space. A low-space refusal after admission also contributes to `storage_failed`. |
| `storage_errors` | All persistence errors, including refusals and failures of final synchronization or close. Also included in the existing `errors` total. |
| `storage_error` | Latest fixed diagnostic reason, without record contents. |
| `storage_finishing` | Stop is draining or synchronizing accepted records; it remains true through final synchronization and close. |

At a consistent queue snapshot, accepted records equal written, failed, discarded and pending outcomes combined. Final synchronization errors are counted separately because they can affect multiple previously appended records. The exported diagnostic report retains numeric counters rather than alert contents.

## Stop and discard

`idle()` waits for detector work and accepted writes to finish; it does not force an additional sync between the existing periodic syncs. A completed stop is the final synchronization barrier. The caller waits up to five seconds for the detector worker; if storage is still blocked, that worker remains responsible for the accepted queue, file sync, directory sync and close. A new recording cannot reuse this watcher while it is finishing. The UI reports unfinished persistence instead of treating a bounded stop timeout as a successful durable save.

Stop fences new detector offers, drains already accepted detector work, closes writer admission, and waits for the storage worker. The file and relevant directory entries are synchronized before close completes. Errors remain visible even if every record had already reached the file. The application's shared audio player is not stopped by this cleanup.

Discard first sets the cancellation fence, then clears queued storage payloads. It waits for an in-flight file operation under the file lock before deleting a new log or truncating only the current session's suffix from an existing log. A delayed write cannot recreate discarded output. A reused watcher resets its path-specific ownership offset before starting another recording.

The explicit `threads=False` path retains synchronous persistence for deterministic tests and existing callers using that mode.

## Validation

`tests/test_alert_writer.py` injects blocked synchronization, queue count and byte exhaustion, open failure, low free space, invalid serialization, final-sync failure and startup failure. It checks new-alert admission while prior storage is blocked, complete saved rows after draining, explicit failure accounting, immutable queued records, discard fencing and prior-file preservation. Existing alert timing, policy and recording tests remain applicable. These tests use synthetic events and do not establish physical radio reception, speaker onset or multi-hour device stability.
