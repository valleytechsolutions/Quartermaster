# Long-drive memory and recording integrity

Wardrive keeps bounded live device and alert tables while recording observations to disk. A table limit
only bounds memory if other objects stop owning its evicted records. Reducing memory must not remove
observations from a recording or turn an unfinished save into a successful result.

## Live tracker records

The extrema journal tracks records that need resetting when a part ends. Previously that bookkeeping
kept strong references to records after upkeep removed them from the live table. It now replaces an
evicted entry with a weak reference in place. A caller still holding the record receives the same part
reset, but the reset list no longer keeps the entire record alive by itself. Compact extrema metadata
for the open journal remains available when an address reappears.

The active table limits and existing rediscovery behavior are unchanged. An address seen again after
eviction may count as a new live discovery, as before. This change does not redefine unique network
counts across an entire drive.

## Summary tail checks

Appending parked summary records checks that the previous line is complete. An intact file needs only
its final byte read. A torn final line is located backwards in blocks no larger than 64 KiB, then removed
using the existing last-complete-line rule. Work no longer allocates a copy of the entire accumulated
summary on every append.

## Compaction

Compaction still selects the strongest and usable weakest observation for each device, updates names
using the existing callback, and sorts the selected rows in the existing order. It releases each temporary
extrema entry while transferring that entry's selected offsets to the output plan. This avoids retaining
every extrema object alongside the complete selected-row plan. Callback order, journal preservation on
failure, atomic output replacement and the public CSV format remain unchanged.

## Alert classification cache

Wi-Fi, Bluetooth and monitor frames share an 8,000-entry least-recently-used classification cache. The
monitor frame path can no longer bypass its limit, and reaching the limit no longer flushes every hot
result. Evicting a cache entry only causes classification to run again if needed. It does not evict a
detection, remove a logged event or suppress processing of the current observation. Entry count is a
bound on this cache, not a bound on total process RSS.

## Reproduce and interpret measurements

`python3 tools/bench_long_drive.py` measures tracker retention and summary-tail repair with deterministic
synthetic input. Tests exercise collection, eviction, reset, repeated addresses, part rotation and final
saving. These workloads use no radios, GPS hardware or existing recordings.

Compare the same workload and dependency versions between exact commits. Record both retained and peak
allocation, since a change can reduce long-term retention while adding short-lived bookkeeping. Python
allocation measurements exclude some native allocations and must not be presented as device RSS.

Synthetic improvements do not identify the cause of a physical freeze. Hardware acceptance must still
check multi-hour recording, memory pressure, USB driver stability, GPS continuity, alerts and Stop + save.
Keep the application's Monitor selection and radio capabilities explicit in comparisons. RF yield also
depends on route, timing, antennas, receiver count, regulatory limits and driver behavior.
