# ADSBee aircraft node over ESP-NOW (experimental)

[Back to aircraft sources](aircraft-and-lora.md) · [Direct USB source](adsbee.md)

This development integration sends decoded aircraft from ADSBee 1090U's onboard
ESP32-S3 through a Quartermaster native ESP-NOW hub. Stock ADSBee firmware does
not implement this mode. Matching experimental receiver and bridge firmware
are required. Physical reception, reconnect and endurance acceptance are pending.

```mermaid
flowchart LR
    receiver[ADSBee decoder] --> s3[Onboard S3 aircraft node]
    s3 -->|ESP-NOW 2.4 GHz| hub[Native Quartermaster ESP32-C5 hub]
    hub -->|USB serial| app[Quartermaster recorder and viewer]
    gps[Host GPS] --> app
```

The S3 carries aircraft data, not Wi-Fi scan assignments. It never replaces
host GPS. CardputerZero and DIY share this implementation. Wi-Fi sharing and
Monitor choice stay independent. Scout through Companion GPIO also requires
compatible bridge firmware; host parsing alone does not establish support.
Scout aircraft forwarding is not supported by this candidate.

On CardputerZero, the native hub can also be a [C5 Serial connection](nodes.md)
with the matching serial-hub candidate. That path uses G14/G15 and preserves a
separate USB GPS and header D+/D- USB connection. It is distinct from Scout's
Companion GPIO transport and still needs physical acceptance.

## Bridge compatibility

The host requires a native C5 bridge to advertise `adsbrelay1`, `obsclock1` and
`espnow`. `obsclock1` by itself and a firmware version string do not prove
aircraft forwarding. The source includes the explicit relay capability for
native C5 profiles; no bundled firmware binary is changed.

The preserved native 1.3.3-rc2 candidate passed source-level D/CLOCK relay checks,
but that older binary does not advertise `adsbrelay1` and is not accepted as an
aircraft bridge by this host. The bundled 1.3.1 image is likewise not promoted.
The current separate native candidate is **1.3.3-rc3**. Its ESP32-C5 build has
passed source, SDK, application-image and explicit relay-capability checks; that
is software/build evidence, not physical pairing or reception acceptance. CI
builds the generic C5, C3, C6 and S3 targets separately from bundled assets.
Only a supported native C5 with the required capabilities can be this aircraft
bridge. A matching physically tested bridge image is still required.
Scout Companion forwarding remains unsupported, including when its ordinary
Wi-Fi hub is working. Normal scanner and hub roles remain available.

A supported link can start reception to request its first source-clock exchange.
The screen shows a waiting state until clock confirmation arrives, and returns
to waiting when that evidence expires. Link readiness is not proof of airborne
reception or sustained throughput. Direct USB reception does not need this
wireless bridge or a receiver firmware change.

## Firmware and activation

The extension starts from PantsForBirds/adsbee commit
`68e9100370b3b6442be75ceebbee3d2c40073f3c`, using ESP-IDF 5.4.4. The default-disabled
CONFIG_QM_ADSBEE_RELAY component retains ADSBee decoding. Do not flash generic
ESP32 scanner firmware onto ADSBee. Export the component into the matching
modified ADSBee source before building:

```sh
python3 firmware/adsbee-node/export_component.py \
  /path/to/adsbee/firmware/adsbee_1090/esp/components/qm_adsbee
```

The exporter reuses native AIR pairing and encryption, checks SDK/lifecycle
adaptations and records source/output hashes in SOURCE.json.

`AT+QM_ADSB_NODE=ON` requests node mode, `AT+QM_ADSB_NODE=OFF` stops it, and
`AT+QM_ADSB_NODE?` reports fixed status and numeric counters without keys.
`AT+QM_ADSB_NODE=UNPAIR` forgets only its saved hub pairing. Activation starts
disabled after reboot. Pairing is stored separately from ADSBee Wi-Fi/feed settings.
AP, station and Remote ID Wi-Fi can own or hop the same S3 radio. Node mode
refuses conflicting owners; the user explicitly disables those functions first.
Use a clean receiver boot with those functions disabled. This first version
also refuses a Wi-Fi driver left initialized by another service, even if that
service is currently idle. It does not borrow or reconfigure that driver.
Acquisition failure waits for explicit retry instead of repeatedly restarting
Wi-Fi under memory pressure.

In the experimental build, received settings are applied together on the S3's
main task. Startup uses the received configuration before starting any Wi-Fi
service. Unchanged or unrelated settings updates leave the aircraft link running;
enabling a competing Wi-Fi service releases the relay's own radio first.

## Pair and receive

These are the intended bench steps for matching candidate builds. They have
not yet passed physical receiver acceptance.

1. Build the modified ADSBee application with the relay component enabled,
   including its matching RP2040 command transport. Preserve the receiver's
   current firmware and settings before a separate flashing test.
2. Connect a supported ESP32-C5 running the matching native Quartermaster hub
   firmware to the CardputerZero or DIY Pi by USB, or follow the separate Stamp
   UART wiring profile on CardputerZero. Use **Node > My nodes** to
   add it and select its Hub role. Published older binaries are not assumed
   compatible with the new aircraft clock relay.
3. Explicitly stop conflicting ADSBee S3 Wi-Fi functions and request node mode
   from the receiver console. Open **Add a wireless node** on the hub and add
   the detected ADSBee. It must identify as an aircraft receiver, not a C5
   Wi-Fi scanner. No generic scanner flash is offered for this receiver.
4. Keep **Aircraft source > Default (RTL / system)** and set **Aircraft (ADS-B)**
   to Auto or On. Open the aircraft viewer or start a wardrive. The default
   source can combine its existing aircraft feed with paired aircraft nodes.
   Explicit ADSBee USB or HackRF selection continues to select only that source.
5. Keep the normal GPS connected. Aircraft positions describe the aircraft;
   they do not replace the Cardputer or Pi's own GPS fix.
6. Stop and save normally. The viewer shares a running recorder's feed instead
   of opening the bridge again. Closing the last consumer stops its clock
   requests; the leaf stops forwarding within five seconds.

The hub continues using the native ESP-NOW link on 2.4 GHz. This transport
channel is separate from aircraft reception at 1090 MHz and the receiver's
supported UAT input. Opening an aircraft viewer does not start unrelated
Wi-Fi scanner nodes. Existing USB Wi-Fi sharing and Monitor On/Off selection
are unchanged.

## What is recorded

The initial relay accepts direct ICAO ADS-B reports and ICAO-addressed UAT
aircraft. The initial firmware hook forwards decoded positions, available
altitude, callsign and received-frame counts. The protocol has optional ground
speed, ground track and vertical-rate fields, but this hook leaves them empty
until their individual freshness and measurement source can be established.
It does not send raw Mode S frames, non-ICAO UAT objects, ADS-R/TIS-B relays,
weather products, ADS-L or Remote ID reports. Missing or ambiguous fields stay
empty. The ESP-NOW link's signal strength is never used as aircraft RF strength.

Observation and position ages are separate. A cached position does not become
fresh because another aircraft message arrives. Unknown timing, old sessions,
duplicate records and stale reports are rejected. Fresh sightings without a
fresh position can still update the aircraft list. The existing GPS admission
rules, aircraft journal and export formats remain in use.

Reception queues and caches are bounded. A busy or interrupted wireless link
can drop reports; counters report that condition. The feature cannot promise
every aircraft frame or the same capacity as a wired feed. A successful local
save also does not establish upload-service credit or acceptance.

## Acceptance before release

Physical checks must cover receiver startup, pairing, reception, bridge loss
and reconnection, stop/restart and unpairing. Compare the same aircraft against
the wired receiver, including ground and airborne records, delayed packets and
loss of time synchronization. Verify Wi-Fi scanning, GPS, Bluetooth and clean
save/exit on both CardputerZero and DIY. A long reception test must measure
queue drops and memory use. Service uploads remain a separate test.

The [wire protocol](../../firmware/adsbee-node/PROTOCOL.md) documents field
bounds, clocks, capability isolation and subscription ownership for firmware
implementers.
