# Dense grouped-alert processing

Grouped Wi-Fi checks can produce several incidents from one accepted sweep. Each
incident needs the RSSI of its open access point. Previously, every incident
searched the complete original sweep independently. With many incidents, that
work grew with the product of the sweep size and incident count, on the detector
thread that also delivers subsequent priority alerts.

When more than one incident is found, the detector now collects the first RSSI
only for the open BSSIDs those incidents actually reference, in one pass over the
accepted sweep. Missing RSSI and missing observations remain `None`; a later
duplicate cannot replace the first observation. A single incident uses the
existing lookup, and a sweep with no incidents allocates no additional lookup.
The lookup is temporary and is released when that sweep finishes.

This changes repeated lookup work, not detection rules or admission. The complete
accepted sweep, incident ordering, quiet intervals, evidence, position metadata,
sound policy and saved records retain their existing behavior. The existing
grouped-observation budget still includes the active sweep until its processing
finishes. Ordinary recording, GPS and channel allocation are unchanged.

`tests/test_alert_conflict_latency.py` compares complete incident arguments with
the original single-incident path. Its 1,024-incident fixture reduces the RSSI
lookup from over 500,000 observation visits to 1,024, checks duplicate and absent
RSSI, and exercises actual mixed-security grouping with unknown-position evidence.
These deterministic work counts establish the avoided repeated search. They do
not establish a maximum physical alert latency, speaker onset time, or a cure for
all long-drive paging and USB disconnects.
