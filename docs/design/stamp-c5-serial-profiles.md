# Stamp-C5 serial profile review

The existing native Quartermaster Stamp-C5 profile uses **UART1, RX6, TX7,
115200 baud, 8N1**. The CardputerZero hardware UART uses **BCM14 TX on EXT12**
and **BCM15 RX on EXT14**. Keep this working profile unchanged. Scanner and
ESP-NOW Hub remain separate roles using the same serial transport.

## Host names and module names are different

M5Stack's [CardputerZero connector table](https://docs.m5stack.com/en/CardputerZero)
assigns EXT12/14 to BCM14/15. The
[Cardputer ADV connector table](https://docs.m5stack.com/en/core/Cardputer-Adv)
assigns those physical contacts to ESP32-S3 GPIO13/15. The ADV can also route
its UART through other GPIO-matrix pins. A GPIO number in an ADV firmware is
not a substitute for the Zero's Linux UART mapping.

The [Stamp-C5 pin map](https://docs.m5stack.com/en/core/Stamp-C5) distinguishes
the 3.3 V logic GPIOs from USB_5V/USB_IN, VBAT and the regulated 3V3 rail.
Its power-side seven-hole row runs from the antenna end toward USB as
3V3, G1, G2, G3, VBAT, USB_5V, GND. The separate G4 edge pad is not another
normal-pitch header contact. The manufacturer-linked schematic filename says
V0.3 while its internal sheet title says V0.2; check the actual board revision
when qualifying a physical adapter.

## Upstream comparison

The current Evil-M5Project source was reviewed at
[`381e870fdb0415c9759cd17d02b1478d5beb3ff2`](https://github.com/7h30th3r0n3/Evil-M5Project/tree/381e870fdb0415c9759cd17d02b1478d5beb3ff2).
Only its board and serial initialization are relevant here:

- The [C5 UART definitions](https://github.com/7h30th3r0n3/Evil-M5Project/blob/381e870fdb0415c9759cd17d02b1478d5beb3ff2/slave/C5-Slave/slave_unified_C5.ino#L34)
  set the module to **RX1/TX2**. The opening comment and companion README
  still mention GPIO6/7, so those comments do not describe the active defaults.
- The [host UART discovery](https://github.com/7h30th3r0n3/Evil-M5Project/blob/381e870fdb0415c9759cd17d02b1478d5beb3ff2/src/core/c5_uart.h#L86)
  prefers **ADV RX6/TX5** and keeps the shared GPS pins out of its dual-radio
  discovery. This is an ADV host mapping, not a Zero or Stamp pin definition.
- The [older C5 source](https://github.com/7h30th3r0n3/Evil-M5Project/blob/eeee9b1b4f3d5863242d092d3953513f1607ae16/slave/C5-Slave/slave_unified_C5.ino#L30)
  used RX6/TX7. Pin mappings therefore depend on the firmware revision and
  board, even within the same upstream project.

No upstream command parser or radio implementation is imported. A matching
electrical UART still needs the Quartermaster node protocol and identity for
discovery, channel assignments, timing and role controls.

## A direct-fit variant needs its own identity

One possible selectively populated arrangement aligns the Stamp's GND with
EXT4 and USB_5V with EXT6. Based on the two manufacturer pin maps, its G2 then
lands on EXT12 and G1 on EXT14. On the Zero that would require **Stamp RX2 /
TX1**, rather than the existing RX6/TX7. In that arrangement VBAT would land
on host I2C SDA and must be isolated; G3, 3V3, the opposite row and the G4 pad
also need an explicitly checked disposition. A fully populated or reversed
header is not qualified by this deduction.

This is a contact-map analysis, not an assembly instruction or physical test
result. Do not add it to a flasher as a supported direct-fit target until the
exact populated contacts, orientation, power routing and board revisions are
confirmed. A future candidate must carry a distinct pin-profile identity,
retain the wired G6/G7 image, and pass both Scanner and Hub serial tests with
the intended USB GPS and USB adapters. Never select pins by trying arbitrary
GPIO outputs on an unidentified accessory.

## Current acceptance

Host tests exercise native protocol and board admission, GPS exclusion,
cancelled/replaced reader ownership, Scanner observations and Hub transport.
The native C initialization test exercises the actual UART setup against
stubbed SDK calls, including RX/TX direction, framing, and cleanup after each
setup failure. It does not touch a physical GPIO or prove direct-fit wiring.

Both manufacturer Cardputer pages require powering off before fitting or
removing a Cap. An accessory recheck in the app cannot make a powered
electrical swap safe or substitute for a changed boot pin reservation.
