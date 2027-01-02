# CardputerZero top connector

**Settings > Top connector** keeps the header USB, Scout GPIO and C5 Serial
choices together. The page remains visible when Scout is disconnected or the
host needs preparation. Header USB activation is a global setting here; it is
not nested inside the Scout node. **Settings > Scout Cap** and the saved Scout
entry provide **GPIO link** with **R: Check GPIO**, plus that node's supported
Role, Wi-Fi bands and Bluetooth controls.

To exchange Scout and LoRa host profiles, use the separate [Switch cap](switch-cap.md)
screen from either cap's check page. On a supported prepared host, it activates
and remembers the fitted cap after the app closes, then reopens Quartermaster
without another system reboot. After a normal reboot, the app opens its normal
menu with the remembered cap shown in Hardware and header use paused. Open
Switch cap to activate the fitted cap when needed, or continue normally with no
cap and use independent USB services. Later app launches
in the same boot keep the verified choice. A selected cap owns the header: conflicting USB, C5 Serial and top-board
changes are refused with an explanation. Other accessory setups require their
separate preparation; users without a selected cap retain the workflow below.

Installing the app preserves the existing connector selection, GPS source,
Monitor choice, adapter settings and node roles. Choosing a different connector
route does not change the Wi-Fi channel-priority or dwell policy.

<img src="../screens/top-connector.png" width="320" alt="Top connector shows requested Scout GPIO, the current session and observed USB switch status">

## Choices and status

| Choice | What it controls |
| --- | --- |
| USB board | Enables the top header's D+/D− USB route for a compatible USB expansion board. |
| GPIO accessories | Turns header USB off without selecting or connecting Scout. |
| Scout GPIO | Reserves the supported Companion connector route. Host preparation and matching Scout firmware are still required. |
| C5 Serial | Independently assigns the top UART to the supported native Stamp C5 profile. It can be used with a USB board or GPIO accessories. |

**Requested** is the saved route. **This session** is the route selected when
the app started. USB status is read from the hardware switch. **Power cycle
needed** means the requested change has not taken effect; restarting only the
app in the same boot does not apply it. Selecting C5 Serial does not prove a
node is connected: check the identified board's live status in **My nodes**.

Changes are blocked during recording, Recon, flashing, connection/recovery
work and active hub operations. Stop and save first. Selecting an option
does not flash firmware, rewrite boot configuration or reboot the device.

From 1.5.19, Quartermaster remembers a successful USB switch only after the
controls read back as requested. Where the platform exposes a supply control,
the supply must read as on before USB routing is enabled. An already powered
shared supply is left on. Switching makes up to three attempts in total, at least
five seconds apart; a changed setting permits another attempt. Existing cap
ownership and probe guards still apply. Readback confirms the software control,
not the electrical pin state: check actual USB enumeration and GPS operation
before relying on a new hardware combination. The physical change procedure
below remains necessary.

## Changing the hardware

### Header LoRa detection and USB ownership

When **This session** uses the USB-board route, automatic detection does not
probe a LoRa cap through the header. Opening that LoRa radio also requires the
hardware switch to confirm the GPIO route. Quartermaster reports **Header USB
is active** or **Header USB route unavailable** instead of taking over an
active or unknown USB route. The probe does not turn USB off or restore an old
switch value afterward.

The saved LoRa choice remains unchanged. To use a header LoRa cap, stop and
save first, choose the appropriate GPIO-accessory route and follow the hardware
change procedure below. A pending route change does not override the current
session. USB LoRa receivers and the separate DIY AIO HAT path do not use this
header probe. GPS and Wi-Fi scan assignments retain their existing settings.

### Switching accessories

1. Stop and save any recording. Finish any node or flashing operation.
2. Open **Settings > Top connector**, choose the intended route and read its
   confirmation. Configure C5 Serial as well if that is part of the new setup.
3. Quit Quartermaster and shut the Cardputer down. Switch power fully off and
   disconnect powered cables before removing, fitting or rewiring hardware.
4. For the supported USB-board or C5 Serial setup, remove Scout. For Scout
   GPIO, fit Scout with its own USB socket empty and without a header USB
   accessory using D+/D−.
5. Power on and reopen Quartermaster. Check the connector status, GPS and
   node identity before starting a recording.

The published Companion host profile requires header USB off. Earlier FLOW2
software allowed that route to remain on, but the earlier behavior alone does
not qualify a Scout-and-USB stack for sustained operation. Board revision,
contact isolation, power and USB signal integrity need their own validation.
Automatic reconnect cannot correct a conflicting electrical connection.

This restriction concerns the header D+/D− contacts, not every USB port.
An ALFA or another Wi-Fi adapter on a normal side USB connection can remain
connected with Scout. A passive USB socket wired to header 5 V, GND, D+ and
D− uses the header route, even if the adapter is physically above or below
Scout. Move that adapter to a suitable side USB connection using the power-off
procedure before selecting the current Companion profile.

## Checking Scout readiness

Use **Settings > Scout Cap > GPIO link**, or **GPIO link** on the saved Scout
node, then **R: Check GPIO**. This action remains visible while disconnected
and reads host prerequisites; it does not activate USB, change GPIO or open a
second connection. **Host prepared** on this connector page describes the
structural boot setup. It does not mean that the observed USB switch is off,
that Scout has power, or that its firmware has passed identification.

A prepared host with header USB on needs a routing change; a prepared host
with header USB off can proceed to the connection checks. An unprepared host
needs the separate [Companion migration](../Scout-Companion-Migration.md).
The [Scout procedure and failure table](../Scout-Cap.md#connect-scout-through-gpio)
explain each result. Keep the working GPS source and baud rate unchanged.

## C5 Serial and GPS

The supported native Stamp C5 firmware uses UART1 at **115200 baud, 8N1**, with
**G6 as RX** and **G7 as TX**. Its host connection is the CardputerZero top UART,
G14 TX and G15 RX. This is a specific firmware and wiring profile; a generic
ESP32-C5 image or a firmware intended for another Cardputer model is not
automatically interchangeable. Quartermaster checks the node protocol and
Stamp identity before admitting this serial connection.

These are two different sets of pin labels:

| CardputerZero contact | Stamp-C5 contact | Purpose |
| --- | --- | --- |
| G14 / EXT12 | G6 | Host TX to Stamp RX |
| G15 / EXT14 | G7 | Stamp TX to host RX |
| GND / EXT4 | GND | Common ground |
| 5VOUT / EXT6 | USB_5V / USB_IN | Stamp power input |

The UART signals use 3.3 V logic. The last row is a power connection, not a
signal connection; the Stamp's VBAT and 3V3 contacts are different supplies.
This G6/G7 firmware support is already part of the native Stamp profile. It
does not require copying the Cardputer ADV's UART pin numbers into the Zero.

G14/G15 are also used by Cap/Grove GPS. C5 Serial cannot share that pair with
another transmitter. An explicit UART GPS selection blocks C5 Serial rather
than silently replacing the saved GPS preference. A USB GPS remains separate.
Header USB uses different contacts, so C5 Serial does not inherently require
turning a correctly wired header USB board off.

Use a verified four-wire adapter or a separately qualified board-specific
connection. The Stamp's pin pitch alone does not establish compatibility.
A modified direct-fit arrangement needs the exact populated contacts,
orientation, power routing and matching firmware checked; Zero and ADV have
different host mappings. This update does not qualify an arbitrary direct
insertion or distribute a new direct-fit firmware profile.
The [serial profile review](../design/stamp-c5-serial-profiles.md) records the
manufacturer contact maps and why a selectively populated direct-fit Stamp
can require a different C5-side UART mapping. Use the existing wired profile
until that exact board arrangement has been qualified.

After the Stamp is detected, add it under **Node > My nodes**. Choose:

- **Scanner** for its supported 2.4/5 GHz Wi-Fi scanning and available Bluetooth
  controls. An ESP32-C5 cannot scan 6 GHz.
- **Hub** to bridge compatible ESP-NOW nodes. A hub does not simultaneously
  receive its own local Wi-Fi scan assignment.

Firmware updates still use the board's detached USB connection. The UART is
slower than native USB, and sustained traffic can exceed its finite buffers.
The [node guide](nodes.md#wireless-nodes) covers pairing and channel sharing.

Manufacturer references: [CardputerZero](https://docs.m5stack.com/en/CardputerZero)
and [Stamp-C5](https://docs.m5stack.com/en/core/Stamp-C5).

## Validation limits

Automated ownership, reconnect and allocation tests do not prove physical
wiring, RF coverage or long-drive stability. Test a new hardware combination
with the intended GPS and radios, including a complete saved recording and
reconnect checks. Keep a working image available while evaluating a candidate.
