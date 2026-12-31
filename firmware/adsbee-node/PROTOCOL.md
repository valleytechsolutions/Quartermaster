# Experimental ADSBee aircraft leaf protocol

This opt-in extension carries decoded aircraft observations from the ADSBee's
ESP32-S3 through an existing Quartermaster native ESP-NOW hub. It does not alter
native pairing, radio protection, Wi-Fi channel plans, GPS ownership or the USB
ADSBee source. It requires dedicated ADSBee-aware leaf firmware; ordinary
Quartermaster scanner firmware must not replace the ADSBee application.

The leaf's native `H` record advertises `adsb1+obsclock1+espnow`, protocol `1`, and
board `adsbee-s3`. It does not advertise Wi-Fi or Bluetooth scanning capabilities.
Its shortened join advertisement may use `adsbee-s` or `adsbee`; the complete `H` identifies
its role. The ESP32-S3 transports decoded ADS-B; it is not a 5 GHz scanning node.

## Aircraft record

```text
@D,<seq>,1,<session16>,<boot8>,<observed8>,<position8>,<ICAO6>,<flags>,<lat_e7>,<lon_e7>,<alt_ft>,<gs_tenths>,<track_tenths>,<vr_fpm>,<callsignhex>,<messages>*HH
```

The line uses the existing native XOR checksum and newline. Its body, beginning
at `@` and ending before `*`, is at most 206 bytes. Including checksum and newline
it is at most 210 bytes. A hub adds its normal `@R,<node-id>,` envelope; the result
is at most 226 bytes. There is no fragmentation and no nested checksum. Existing
native hubs forward this opaque type without editing its timestamps. Companion
GPIO compatibility also requires a firmware bridge that permits this record;
host parsing alone does not establish support on an older Companion firmware.

| Field | Meaning and bound |
| --- | --- |
| seq | Decimal uint32, from the leaf's existing shared observation/status sequence. |
| 1 | Aircraft schema version. |
| session16 | Nonzero lowercase hexadecimal session supplied by the current `CLOCK` request. |
| boot8 | Nonzero lowercase hexadecimal leaf boot incarnation, matching `T` replies. |
| observed8 | Lowercase hexadecimal uint32 milliseconds of the last genuinely new receiver observation, in the S3 clock domain. |
| position8 | Same clock domain for the last genuinely new position, or empty. It must not be later than observed8. |
| ICAO6 | Six hexadecimal digits for an ICAO aircraft address. Non-ICAO UAT addresses are not represented by this version. |
| flags | Hexadecimal validity bits: 1 position, 2 barometric altitude, 4 geometric altitude, 8 on ground. Bits 2 and 4 are mutually exclusive. No other bits are accepted. |
| lat_e7, lon_e7 | Signed decimal degrees multiplied by 10,000,000; latitude within ±900,000,000, longitude within ±1,800,000,000. Both and position8 are required only when bit 1 is set; otherwise all three are empty. |
| alt_ft | Signed decimal altitude, -2,000 through 100,000 feet. Required only with altitude bit 2 or 4. On-ground bit 8 uses no altitude bits or numeric altitude. |
| gs_tenths | Confirmed ground speed in tenths of knots, 0 through 20,000, or empty. Never substitute airspeed. |
| track_tenths | Confirmed ground track in tenths of degrees, 0 through 3,599, or empty. Never substitute aircraft heading. |
| vr_fpm | Confirmed barometric vertical rate in feet per minute, -20,000 through 20,000, or empty. A geometric rate must not be substituted. |
| callsignhex | At most eight printable ASCII bytes encoded as lowercase hex, or empty. |
| messages | Decimal uint32 count of actual received frames for this aircraft. |

## Timing and lifetime

The existing `CLOCK` command and `T` reply are unchanged. The host requires the
current session, matching boot, and two consistent fresh correlated clock
samples before accepting a `D` observation. The host maps source milliseconds
to its monotonic clock with the existing bounded clock uncertainty policy. It
does not use ESP-NOW arrival, serialization time or a later GPS fix as the
observation time. Old-session, future, stale and out-of-order records are rejected.
A stale position is omitted while a fresh aircraft sighting may still count.

The leaf must obtain timestamps from actual receiver observations with a
documented bounded mapping into its clock domain. Receipt of a cached aircraft
snapshot is not evidence of new RF reception. Repeated snapshots and sticky
position-valid flags must not advance either timestamp. If that evidence is
unavailable, no timed `D` observation is emitted. Session changes retire queued
records from the preceding session. Observation and position timing travel
atomically with the aircraft fields.

The matching ADSBee hook records the raw frame's 48 MHz receive counter and
maps it through the existing RP2040/S3 synchronization into S3 milliseconds.
It requires the upstream synchronized flag, which expires when sync pulses
are absent for five seconds, and clears its provenance table on sync loss.
Missing, future or 15-second-old raw timestamps are not admitted. Position
time advances only when a verified direct frame changes the decoder's accepted
position stamp or coordinates. Repeated exports use the stored mapping instead
of recalculating a cached timestamp. Age rounding is conservative; physical
clock error still needs measurement. The first hook omits velocity fields until
their separate freshness and source can be established.

The host keeps at most 512 active source/aircraft records for 60 seconds and at
most 17 active wireless sources. It removes a source on disconnect, unpairing,
boot/session replacement or final subscriber close. Sequence acceptance uses
uint32 forward ordering, including wrap; duplicate and reordered frames do not
refresh observations. The public decoded snapshot merges identical ICAO
addresses by newest observation, preserving a separate position age.

The node manager remains the only owner of the USB/GPIO bridge. Aircraft
subscriptions do not open serial ports or touch GPS. Aircraft-only leaves are
excluded from Wi-Fi plans, coordination leases and Wi-Fi node counts. The
aircraft leaf forwards only while its current CLOCK session has a fresh lease,
at most five seconds since the last valid CLOCK command. It does not use the
hub's global WA_RUN flag. Native hubs relay its data while idle, so an aircraft
viewer does not start unrelated Wi-Fi leaves. The existing Wi-Fi START/STOP
behavior is unchanged. Closing the final aircraft consumer retires its session
and stops CLOCK probes; the leaf stops forwarding when that short lease expires.
No aircraft RF strength is inferred from the ESP-NOW link's RSSI.

This is a decoded-track transport. It does not supply raw Mode S frames. Track
capture and the existing aircraft export path can use its decoded reports;
physical receiver, RF reliability and upload acceptance remain separate tests.

## Native bridge admission

The host requires `adsbrelay1` together with `obsclock1` and `espnow` on a native
C5 bridge. This contract covers unchanged D records and remote CLOCK commands
while Wi-Fi scanning is idle, bounded forwarding and busy/retry acknowledgements.
It does not promise RF reception, delivery without loss, or physical acceptance.
Scout transports are not admitted by this candidate. After capability admission,
a fresh completed source-clock exchange is required before readiness is shown.
No existing bundled image is promoted by this source-only capability change.
