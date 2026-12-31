# Retained radio metadata and retired journal rankings

The live tracker retains each device's strongest and weakest positioned observations. Its open journal also needs enough information to count the strongest and eligible weakest row for an identity that returns after retirement. These two responsibilities have different data needs.

When a live record retires, its journal-count state now packs only signal strength, observation time, accuracy and the identity relationships between its strongest and weakest candidates. GPS coordinates and altitude remain in the actual journal and in the live record's full observations; they do not influence this private row count. A returning visit expands the ranking state once before adding new observations. Old retained visits and returning visits share the same count wrapper, and both receive the existing reset when their journal part ends.

Count-only queries use the stored selected-row count while retired, without reconstructing points. Active counts follow the same strongest/weakest comparison without creating temporary selected-point lists. Actual output selection continues through the existing journal compaction.

Values are encoded as exact binary doubles only when doing so preserves the original numeric values. Unusual values such as an integer outside exact double precision or a NaN accuracy retain the original state. Unknown accuracy is distinct from zero accuracy. Endpoint identity is retained, so one observation selected as both strongest and weakest still counts as one row. Signal, accuracy and time tie-breaking continue to use the existing `Ends` rules.

The active tracker also shares repeated short capability descriptions and frequency integers through a 256-entry cache. Only immutable built-in values are eligible. Capability strings longer than 128 characters and unusual field values remain intact outside the cache. Network names and addresses are not stored there. Eviction changes only allocation reuse, not any recorded field or radio decision.

Neither change lowers the live-device cap, changes rediscovery or visit counts, discards observations, changes journal rotation, or alters file formats. Settings, Monitor choice, radio allocation, GPS parsing and alert admission are unchanged.

The retired-state saving depends on how many identities retire before a journal rotates. A deliberately long open part can show a large reduction; normal rotation clears that state and narrows the benefit. These are reductions in specific Python allocations, not a guarantee that the entire application or BlueZ avoids swapping. Large Bluetooth service snapshots, live records and other processes still need whole-system measurement on constrained hardware.

Regression coverage includes mixed accuracy, equal-ranking observations, out-of-order times, returning visits, held records, rotation, unusual numeric fallbacks, coordinate lifetime and bounded metadata reuse. Full recording conservation and long-drive timing must be checked separately from these structure-level tests.
