# ADSBee 1090U USB reception

[Back to Aircraft and LoRa](aircraft-and-lora.md)

For the separate experimental S3-to-hub transport, see
[ADSBee aircraft nodes over ESP-NOW](adsbee-wireless.md). It requires matching
modified firmware; selecting this USB source does not enable wireless mode.

This optional source reads decoded aircraft reports from an ADSBee 1090 or
1090U USB console. The receiver performs radio decoding onboard. Quartermaster
uses its CSBee reports without starting an RTL-SDR or HackRF decoder.
A short CardputerZero USB reception and recording check has passed. The integration
is available in the shared CardputerZero and Raspberry Pi application code; this
check does not establish acceptance on every receiver, firmware or DIY host. It does
not change Wi-Fi sharing, Bluetooth, GPS selection or Monitor On/Off settings.

## Connect and select

1. Connect the receiver's USB console to a USB host port with a data cable.
   Keep the normal GPS connected. Aircraft coordinates are not host GPS coordinates.
2. Choose **Settings > Aircraft source > ADSBee USB**.
3. Choose the connected serial in **ADSBee receiver**. **Only connected ADSBee**
   works only with exactly one identified receiver. Missing or duplicate
   serials are rejected rather than guessed.
4. Keep **Aircraft (ADS-B)** on Auto to start reception when this selected
   source is present. On waits for it; Off disables aircraft recording.
   The default source remains RTL-SDR/system feeds.
5. Open the aircraft viewer or start a wardrive. Source and receiver selection
   stay locked while either session owns the receiver.

Before selection, **Hardware** shows an identified receiver as **Not selected** and points to
**Settings > Aircraft source: ADSBee USB**. This uses the existing device inventory and does not
open the serial port or change the aircraft source. Choose ADSBee explicitly to use it; a selected
HackRF or other source keeps its own status. Once ADSBee is selected, its existing receiver card
shows connection and session status without a duplicate discovery card.

Passive detection requires the USB descriptors **Pants for Birds / ADSBee 1090**.
A generic Raspberry Pi USB product ID alone is insufficient. Identified ADSBee
ports are excluded from GPS probes, ESP32 discovery and ESP32 flashing lists.
The host GPS, including LC29H, remains separate. Linux packages already depend
on python3-serial. The app user needs serial access, usually through dialout.
Close other programs using this receiver; Quartermaster never evicts them.

## Session ownership and configuration

The session queries console output protocol and log level, selects CSBEE on
CONSOLE with SILENT logging, and verifies the result. These changes are
temporary. It does not change firmware, saved configuration, radio tuning,
credentials or GPS. It never issues SAVE, RESET, BOOT or DEVICE_INFO commands.

On clean close it restores only settings it changed, only when the same USB
identity remains present and the setting still matches its assigned value.
An unplug or process crash can prevent restoration. The next session negotiates
again; another console application may select its required output protocol.

An exclusive serial open and cooperative reservation prevent two app owners.
Reconnects stay pinned to the selected USB serial, allowing that receiver to
move to another tty path without substituting another receiver. A reader still
stopping keeps its reservation. Recovery does not restart NetworkManager,
reset GPS or power-cycle USB.

## Data limits

The parser accepts checksum-valid CSBee v2/v3 records and complete status rounds.
Input buffers and recent aircraft are bounded, with at most 512 cached aircraft
and a 60-second reception age limit. Malformed records, unsupported versions,
invalid coordinates and non-ICAO UAT identities are rejected. Mode S and
ICAO-qualified UAT/TIS-B aircraft use the existing six-digit ICAO format.
Non-ICAO addresses are never truncated into that namespace.

CSBee does not carry per-field observation timestamps. Current upstream update
flags can remain set across rounds, so a cached position must not become fresh
just because another message arrived. The first already-valid position is
withheld until a change confirms a later position. Unchanged coordinates do
not refresh position age. This deliberately limits stationary-position detail.
Speed without ground/air-speed provenance is omitted; dBm is not mislabeled
as readsb RSSI in dBFS.

The existing counting gate, GPS quality policy, range checks, journal, summary
and aircraft export remain in use. Aircraft files follow the existing WDGWars
and Wardrift paths and never go to WiGLE. Actual service acceptance and credit
remain separate checks. No host GPS position is substituted for aircraft data.

The aircraft viewer shares the drive's decoded snapshot rather than opening
a second serial connection. Standalone captures save tracks and display
**Save track**. No raw Mode S or AVR frames are synthesized from decoded data.

## Acceptance

ADSBee 1090U USB reception is a supported feature. The separate ESP-NOW aircraft
relay remains an experimental integration with its own acceptance requirements.

A short CardputerZero check with an ADSBee USB receiver, one ALFA Wi-Fi adapter and
an LC29H GPS received aircraft, saved a complete aircraft file and Wi-Fi/Bluetooth
log, and reported no GPS losses. Saved counts and journal cleanup were verified.
This is a limited USB check, not a long-drive or RF sensitivity comparison. Physical
ADSBee disconnect/reconnect, wireless relay, UAT reception, other firmware versions
and both Waveshare DIY hosts still need separate checks.

Automated tests use synthetic records and fake serial transports. They cover
checksums, stale data, bounded buffers, identity, configuration restoration,
disconnects, GPS/node exclusions, single ownership, journals and track capture.
They do not prove physical USB enumeration, radio reception, UAT traffic,
firmware interoperability or long-drive reliability.

For physical acceptance, record model and firmware version. Check startup with
no aircraft, real reception, save and clean exit. Confirm host GPS and normal
Wi-Fi/Bluetooth counters continue. Disconnect and reconnect only ADSBee during
a short recording, then inspect the saved file and service receipts.

## References

- [Official quick start](https://www.adsbee.aero/wiki/latest/getting-started/quick-start/)
- [Upstream firmware and protocol](https://github.com/PantsForBirds/adsbee)
- Protocol review: commit `68e9100370b3b6442be75ceebbee3d2c40073f3c`, and
  release `adsbee_1090-0.10.0-rc5` at `a84b2858637ac6989ef1fa18104f4e79ef749874`.

The host parser is an original implementation of the published wire format.
Receiver firmware remains maintained by its upstream project.
