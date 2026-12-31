# Retired visit reset bookkeeping

An open journal retains its signal extrema until rotation, including the compact
endpoints needed when an identity reappears. Rich records can retire earlier. The
reset list previously replaced each retired record with a weak reference, which
released the record but left a dead slot for every retired visit until rotation.
Repeated visits could grow that list even while the live working set stayed small.

The reset list now reuses slots when those retired records are released. Records
still held by a caller retain their reset handles, so rotation clears their part
state just as before. Each callback belongs to its original part container. It
cannot clear a same-numbered slot in a newer journal. Slot allocation and reuse
remain constant-time operations; no full-table cleanup is added to observation.

The compact same-part endpoint map is still needed for exact extrema and row
accounting. It is not discarded by this change. Full-track mode, visit counters,
GPS coordinates, recording admission and saved file formats are unchanged.

The regression exercises 120,000 retired visits across 100 repeated identities,
then checks rediscovery, endpoint conservation and rotation. Separate full-engine
tests cover distinct identities and saved-file reconciliation. Neither synthetic
exercise measures RF throughput, device paging or a physical multi-hour drive.
