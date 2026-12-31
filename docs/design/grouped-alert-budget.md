# Bounded grouped Wi-Fi alert checks

Wardrive alerts have two detector paths. Individual observations with a recognized hint or watch-list match enter the existing priority queues. A separate grouped check compares the observations in a Wi-Fi sweep for conflicting access-point evidence. Normal network recording follows independently of either detector queue.

The grouped path limits the total observations owned by queued snapshots, snapshots being copied and the sweep currently being checked to 8,192. The existing 256-item queue limit still applies. Capacity is reserved before copying; accepted sweeps retain their complete observation order and metadata. The observation limit is not a process-memory limit: caller-owned batches, direct detections, detector state, recording state and operating-system caches have separate lifetimes. An unfamiliar unsized or growing input is examined only up to the reserved capacity plus one overflow probe.

When a whole sweep cannot fit, that grouped check is skipped instead of retaining an ever larger backlog or waiting in the scanning callback. Individual observations have already been offered to their separate priority path, and the ordinary network recording loop continues. This can miss a grouped incident, such as conflicting access-point evidence, during overload. It does not promise that every individual detection survives an overloaded system; the existing direct detector and audio queues have their own limits.

Capacity is held until the completed snapshot has been released, including when a detector throws an exception. A following alert-log flush cannot keep that snapshot alive after its budget has been returned. Pending copies are fenced across stop and restart; a copy started for a previous recording cannot enter the new recording's queue. No accepted grouped sweep is split or silently truncated.

Live Wardrive and the saved summary show **Some grouped Wi-Fi alert checks skipped** only after an actual skipped check. Performance reports and Diagnostics include:

- `sweep_pending_observations`: observations reserved by copies, queued checks or an active check.
- `sweep_dropped`: grouped checks skipped because capacity or snapshot publication was unavailable.
- `sweep_observations_dropped`: the known number of observations in those skipped checks.
- `sweep_unknown_dropped`: checks with an input tail that could not be counted within the bounded copy. When nonzero, the known observation count is a lower bound.

These are detector counters, not counts of networks lost from the recording. The report retains omissions when alerts are disabled or replaced during the same drive. No SSIDs, device addresses, node identifiers or positions are included in these counters.

This change does not modify channel allocation, radio timing, GPS placement, alert classification rules, user settings or Monitor selection. The grouped queue is tested with held and slow detector workloads, concurrent copies, stop/restart, exception cleanup, overflow reporting and independent network-recording conservation. Synthetic workload results do not establish radio coverage or identify the cause of physical device paging.
