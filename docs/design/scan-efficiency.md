# Scan cost balancing and durable recovery state

The shared coordinator can rebalance established USB assignments when completed scans show a persistent
cost difference. This is an optimization of the existing sharing policy. It does not change saved band
choices, visit modes, Monitor selection, GPS qualification, recording filters or the internal radio's
independent NetworkManager scans.

## Measure completed work

The adapter observer reports scan execution time separately from the existing total operation time.
Execution time begins after channel-plan and ownership preparation. It includes the scan and result
retrieval, so it is not a measurement of firmware dwell time alone. Total operation timing remains
available to its existing consumers.

Only a matching, successful full-share request that both started and finished in settled sharing can
contribute a steady cost sample. Generation, request token, assignment and completion checks still apply.
Startup qualification, expanded handoff scans, priority subsets, failures, stale replies and cancelled
work cannot teach the balancing decision. Samples remain bounded in memory and expire; they are not a
new on-disk network history.

The decision uses multiple recent samples and checks their spread. One unusually slow scan must not
trigger another ownership handoff. Idle, unhealthy or unverified participants cannot supply an invented
speed estimate. Existing node costs and capability checks remain in the allocation model; USB timing
does not pretend to measure a node's airtime.

## Decide whether moving work is worthwhile

A new allocation must retain every required frequency and respect each participant's supported and
selected bands. Popular-channel preferences continue through the same allocator. The coordinator
compares the estimated longest current sweep with the proposed longest sweep, rather than trying to
inflate the sum of completed scans by giving a fast radio trivial work.

The candidate must persist across evaluation intervals, improve the estimated slowest cycle materially,
and repay a conservative cost for expansion plus a narrowed sweep. A minimum settled period, cooldown
and per-recording attempt budget limit churn. Topology changes, recovery, uncovered channels and stale
ownership evidence prevent an optional balancing handoff. A topology change invalidates the proposal.

The initial limits are deliberately conservative:

| Limit | Value |
| --- | --- |
| Retained full-sweep cost samples per USB participant | 16 |
| Minimum recent samples before evaluating a participant | 8 |
| Maximum sample age | 180 seconds |
| Initial settled period before evaluation | 120 seconds |
| Minimum interval between evaluations and between proposal confirmations | 30 seconds |
| Minimum interval between balancing attempts | 180 seconds |
| Maximum balancing attempts per recording | 3 |
| Minimum predicted reduction of the longest cycle | Both 10% and 200 ms |
| Handoff payback requirement | Predicted saving over 180 seconds must cover twice the estimated handoff cost |

Sample recency also requires the latest full completion to remain fresh under the existing 45-second
receipt limit. The median cost uses a central-spread check with a 20% bound; it does not average away
persistent instability. These thresholds limit an optional optimization, not normal scan completion or
the independent USB stall-recovery budget.

Accepted proposals use the existing expansion, fresh completion, commit and settling sequence. Surviving
radios continue covering eligible work while replacements qualify. Brief transition overlap is allowed;
settled controlled shares remain disjoint. The independently managed internal radio is still allowed to
overlap them. Bluetooth and GPS do not enter the Wi-Fi assignment plan.

No driver dwell time, regulatory channel rule or configured pause is shortened. A lower modeled sweep
time is not evidence of more unique networks on a drive. Hardware comparison must measure completed
work, revisit time, errors, GPS gaps and unique observations under comparable conditions.

## Avoid rewriting identical scan recovery obligations

The managed-scan worker persists its recovery record before sending the first exclusive scan. That
record already says a scan may have been sent and contains the identity and restoration obligations for
the live lease. Repeating an identical durable record on every later sweep adds file synchronization
work without adding a new recovery fact.

After a successful write, the worker keeps a private deep copy of the persisted row and the exact helper
client object that owns the live session. It skips a write only when the complete persisted row still
matches, that same client is present, and the session is explicitly live. This does not skip identity,
NetworkManager ownership, connection or route checks before the scan.

A different row or client requires another successful write before sending. Lease restoration, journal
clearing and close invalidate the cache. A failed or uncertain write also invalidates it before the
attempt, so a later request cannot reuse an older success to bypass persistence. Recovered rows never seed
the cache. Mutating the live row cannot mutate the saved snapshot.

Lost helper replies remain uncertain outcomes covered by the already-durable scan obligation. Worker
death still leaves that obligation on disk for the existing cleanup path. This optimization does not
change journal format, recovery rules, helper-side persistence, connection-profile handling or the
separate Autoconnect journal. It does not batch recording data or relax recording durability.

## Verification boundaries

Regression coverage must include uneven and noisy scan costs, stale or subset receipts, minimum benefit,
bounded state, changed capabilities, selected bands, hotplug, node receipts, Stop and recovery races.
Journal tests must cover first-write failure, changed lease state, lost replies, worker restart and
unchanged cleanup behavior. Synthetic replay and filesystem measurements describe those test inputs;
they do not establish physical scan throughput or SD-card write latency.

See [shared channel ownership](shared-channels.md), [visit scheduling](coordinated-scanning.md) and the
[user guide](../guide/channel-priority.md) for the surrounding behavior.
