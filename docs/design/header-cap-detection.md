# Header cap detection and host ownership

The CardputerZero LoRa and Scout paths currently require different kernel pin ownership. Detecting neither is not the same as proving neither is fitted.

## Why a Scout-prepared unit misses LoRa

The reviewed Scout Companion host uses `scout-header-reserve.dtbo`. Its source in `tools/scout_gpio_trial/scout-header-reserve.dts` leaves the display on SPI0 CS0, removes the CS1 GPIO allocation, disables `spidev1`, and disables `/gpio-spi-cs`. This releases BCM7/22 for the Companion link. The LoRa cap needs `/dev/spidev0.1`, GPIO22 BUSY, GPIO23 IRQ, GPIO26 reset and its I2C antenna switch. On the Scout-prepared host the LoRa driver cannot open its SPI device.

A second block is independent: an approved Scout profile or effective Scout selection reserves the header before C5 connects. Failed Scout connection does not grant permission to reset an unidentified cap. That reservation previously appeared as an absent LoRa cap. Choosing GPIO accessories releases the app reservation after its required later boot, but does not undo the kernel reservation overlay.

## Detection and selection

`Radio > LoRa > Check LoRa cap` reports the header owner, SPI availability and any saved change waiting for a power cycle. `R` requests one check only while the app is idle and the header eligible. It cannot interrupt a recording, node operation, live LoRa listener or another probe. It does not enable USB, change GPS, erase Scout approval or write boot files.

Automatic LoRa detection retries temporary permissions, missing dependencies, busy-driver and unavailable-route errors at the existing bounded retry cadence. A missing SPI driver stays untouched. After its driver returns, an eligible absent cap can be detected without relaunching the app. Found caps are not repeatedly opened behind active listeners. USB LoRa receivers remain separate from header ownership.

The LoRa view and explicitly enabled Hardware card explain reservation and missing-driver failures instead of claiming the physical cap is absent. Detection does not select a host profile automatically. An explicit **Use this cap** action on [Switch cap](../guide/switch-cap.md) performs the supported handover after the app releases its owners.

## Supported runtime handover

On the reviewed Scout baseline, the runtime owner adds or removes only the LoRa SPI0.1 child. Its chip select is explicitly active-low on GPIO7. The display controller and its SPI0.0 child stay bound. Ownership records, current boot identity, exact overlay bytes and live device-tree state must agree before the app can use the header.

The remembered-cap owner preserves the common Scout boot baseline separately from the user's selected cap. A normal reboot clears temporary runtime ownership; Quartermaster restores the committed selected cap before header discovery. Interrupted or incompatible state pauses header activity with a reason, preserving independent USB services. The app does not guess which physical accessory is fitted.

## Separate migration rollback

For a host without a remembered-cap owner, the separate migration rollback is `scout_companion_setup.py --revoke` followed by `scout_companion_migrate.py --rollback`, with Quartermaster closed. Rollback checks its protected receipt and exact boot-file/overlay hashes, restores its own saved baseline and returns `reboot-required`. It refuses foreign changes and cannot silently replace a remembered cap's baseline. Removing approval alone does not restore SPI. Do not delete overlays or copy another unit's boot configuration to bypass ownership checks.

The legacy rollback changes the next boot and does not replace the running device tree. It is distinct from the owned runtime child used by Switch cap. An older LoRa boot layout is not adopted as that runtime child, and unsupported layouts remain blocked with an explanation.

Future caps need explicit pin/resource and identity contracts: an empty UART or a failed handshake is not accessory identification. Selected-cap ownership also prevents conflicting USB-board, C5 Serial or other top-board settings from being saved or applied.

Software ownership tests do not establish electrical hot-swap support, reception or GPS acquisition. Follow the manufacturer's physical power-off procedure and check the fitted cap's connection after selecting it. See Switch cap for the current physical acceptance limits.
