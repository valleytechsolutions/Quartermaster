# PINGEQUA Scout Cap on CardputerZero

**Quartermaster's Scout profile is exclusive to the CardputerZero image.** The Waveshare DIY images, R36Max and other hosts do not offer Scout installation or use; their standard ESP32-C3, C5, C6 and S3 nodes remain available. A Scout identified on another host is excluded from scanning and flashing, rather than being offered a generic image. The Pi and R36Max packages omit the Scout firmware assets.

The [PINGEQUA Scout Cap](https://www.pingequa.com/products/cardputer-adv-scout-cap) combines an ESP32-C5
with a GNSS receiver. PINGEQUA specifies the board for Cardputer ADV. Quartermaster's CardputerZero adaptation
is experimental. **Scout Cap** is the product covered here. PINGEQUA's Scout Lite is a separate Flipper Zero accessory.

For the current seated connection, use **Scout Cap Companion** in **Node > Flash a node**.
It installs the official Pingequa Scout Cap `v0.4.1` image. Start with the
[Companion installation and role guide](Scout-Companion.md#choose-the-matching-firmware).
**Legacy Scout USB** and **Legacy Scout FLOW2** are separately labelled firmware families;
select them only for their matching older host workflows. First installation erases Scout
settings, requires detached native USB and does not migrate the host configuration.

## Connect Scout through GPIO

These steps use the current Companion profile. The factory `1.1.0` check and Legacy Scout FLOW2
instructions later in this guide apply only to their separately prepared hosts.

1. Install **Scout Cap Companion** through detached native USB if the cap does not already have the
   supported firmware. Follow the [firmware procedure](Scout-Companion.md#choose-the-matching-firmware),
   including its first-install erase warning. A generic C5 image is not a Scout image.
2. Prepare the CardputerZero host using the [Companion migration guide](Scout-Companion-Migration.md).
   Installing the app or flashing Scout does not release the host pins. Existing FLOW2 installations
   require their explicit migration; a prepared Companion host does not need that migration repeated.
3. If a connector change is needed, use **Settings > Top connector > Scout GPIO**. Save and quit, then
   power off and disconnect powered cables before changing hardware. Fit Scout with its own USB socket
   empty. The current Companion profile requires the top header's D+/D− USB route off. An ALFA on a
   normal side USB port does not cause this restriction; see [USB adapters and Scout](#usb-adapters-and-scout).
4. Start Quartermaster and open **Settings > Scout Cap**, or the existing Scout entry in
   **Node > My nodes**. Open **GPIO link** and use **R — Check GPIO**. This status action remains
   available when Scout is disconnected or the host is not ready. It reads host prerequisites and
   reports the reason; it does not switch pins, flash firmware or connect the C5.
   If several Scouts are saved, choose the intended one in **My nodes**. With no identified Scout,
   the Scout menu still offers **GPIO link** and **Troubleshooting**.
5. When offered, choose **Connect C5**, then press **OK** on its connection page once. Wait for the
   verified connection. A host check marked **Ready** is not proof that Scout is seated or that its
   firmware is compatible. Use the failure table below if connecting fails.
6. Use the same saved Scout node for **Role**, **Wi-Fi bands** and **Bluetooth**. Choose **Scanner**
   for local observations, with **All supported** (2.4 + 5 GHz), **2.4 GHz only** or **5 GHz only**;
   choose Bluetooth separately. Choose **Hub** for a dedicated ESP-NOW bridge. Hub and local scanning
   are mutually exclusive. **Add a wireless node** appears after the selected hub becomes ready.
7. Check **Hardware** for GPS separately, then start a short wardrive with the existing settings.
   Confirm the intended scanner or hub is live, and finish with **Stop + save**. A GPS fix does not
   prove a C5 connection, and a live C5 does not prove a GPS fix.

Role and radio controls belong to the identified node; the setup/status menu does not create a second
set of band or Bluetooth preferences. **Troubleshooting** provides connection guidance from that same Scout page.

For a change between Scout and the LoRa cap, use **GPIO link > S: Switch cap**.
The shared [Switch cap screen](guide/switch-cap.md) shows the running host profile
separately from the remembered cap. **Use this cap** closes the app cleanly,
activates and remembers the fitted cap, and reopens without an extra system reboot.
After a normal reboot, the app opens its normal menu with header use paused.
Activate the physically fitted cap on Switch cap when needed; a Cardputer with
no cap can continue using its independent radios and USB GPS. Later app launches
in that boot keep the verified choice. A verified Scout has its own shared power
claim, so using USB GPS does not leave Scout unpowered or interrupt it during a
C5 reconnect.
A removed Scout
does not by itself release the running Scout profile's pins. USB-board activation
remains under Top connector; it is not a Scout setting.

Once successfully enabled, Companion can reconnect on later app launches and activities. A saved Scout
keeps one node entry and its settings while disconnected. Header USB activation belongs only in the
global **Settings > Top connector** page; it is not a Scout role or a nested Scout-node setting.

### USB adapters and Scout

Ordinary side USB adapters can remain connected while Scout uses GPIO. The restriction is the
**top header's D+/D− route**, including a passive female USB board wired to those contacts. The current
Companion profile requires that route off and does not qualify a stacked Scout/header-USB arrangement.
Move such an adapter to a suitable side USB connection before selecting Scout GPIO, using the power-off
procedure above. Do not unplug every Wi-Fi adapter merely because a Scout connection failed.

Two hosts can both have the required boot setup while showing different results: with header USB on,
the connection is blocked by routing; with header USB off, it can proceed to power, ownership and firmware
checks. **Check GPIO** identifies the host condition without changing it. These checks preserve the
working GPS source and baud rate.

### If Scout does not connect

<p>
  <img src="screens/scout-check-live.png" width="320" alt="Scout GPIO check shows the existing C5 link Live and the host Ready without reconnecting">
  <img src="screens/scout-check-header-usb.png" width="320" alt="The same GPIO check remains visible and explains that the header USB route prevents the Scout GPIO connection">
</p>

| Message or condition | Meaning and next step |
| --- | --- |
| Header USB is enabled. Scout GPIO cannot connect in this mode. | The top D+/D− route is on. Use **Settings > Top connector** and the power-off hardware-change procedure. Side USB adapters are separate. |
| Scout GPIO is not the active connector mode. / Power cycle needed | The current session still uses another route, or C5 Serial owns the UART choice. Finish the saved connector change with the instructed full power cycle; an app restart alone does not apply it. |
| Host setup needed, a BCM7/SPI warning, or a FLOW2 configuration warning | The running host does not meet the Companion pin profile. Follow the [host migration guide](Scout-Companion-Migration.md); a firmware reflash alone cannot fix host routing. Do not unload drivers or override pin guards to bypass the check. |
| Scout needs stable Companion 0.4.1 or newer. Update Scout firmware. | The verified firmware version is too old or a prerelease. Use the supported **Scout Cap Companion** image and detached-USB procedure. |
| Scout Companion is missing a required capability. Install the supported firmware. | The responding firmware does not meet the Scout Companion profile. Keep the strict identity check; do not substitute a generic C5 image. |
| Scout power is off / Scout power is unavailable; no GPIO connection opened | Check the host's Cap/Grove power setting and the seated connection. Power off before reseating. Do not attach Scout USB while it is seated to work around a power problem. |
| Scout GPIO link is busy / Finishing the previous Scout check | Another connection or check still owns the link. Let it finish; do not press Connect repeatedly. **Check GPIO** can be read without replacing a live connection. |
| Waiting / Reconnecting… | Automatic recovery is handling a previously verified connection. GPS and other radios retain their settings. **Stop + save** remains available. |
| Recover manually / Recovery required | Save and stop the activity, then use **Recover C5**. If that fails, follow the power-off recovery procedure. A status check does not reset the retry budget. |

Host readiness does not verify the installed firmware. The connection still checks the board identity,
stable release version and capabilities. A failed check does not by itself mean that the hardware needs
reflashing. Scout cannot receive 6 GHz; suitable USB radios cover that band within their supported assignments.

## Connection profiles and acceptance

The following table describes the available paths and their acceptance status.

| Connection and firmware | Available in Quartermaster | Hardware acceptance |
| --- | --- | --- |
| Seated cap, existing host GPS setup | GPS status and positions through the host GPS reader | GPS lock retained during a factory C5 identification check |
| Seated cap, Pingequa `1.1.0`, prepared GPIO UART | Explicit C5 identity check and host GPS status | Verified on one CardputerZero with a one-boot host configuration |
| Seated cap, Pingequa factory `1.1.0` firmware | Factory Wi-Fi records, scanning-node operation and ESP-NOW hub operation over GPIO | Not implemented |
| Seated cap, Pingequa Companion `v0.4.1` (`b529da7`) | Opt-in SYNC-2W v4 top-connector profile (root marker or handheld one-click enable on BCM7-released hosts, auto-join on boot/activity, same-MAC dedup, `compat+noled` flash guard); see [Companion guide](Scout-Companion.md) | 2-hour 7-stage CardputerZero soak passed with constrained native C worker (`58.79 / 72.34 KB/s`, `4.91%` CPU) and vendored Python SYNC-2W v4 (`60 s` soak, `23.91 / 28.51 KB/s`); existing FLOW2 setups stay untouched unless migrated |
| Seated cap, Quartermaster GPIO FLOW `1.3.2-scout-gpio-exp.3`, prepared host, 38400 baud | Explicit managed C5 connection; Scanner or dedicated Hub role | Cold-start identity/status and a short scanner wardrive with USB adapter replug passed on one setup; hub, Recon and wider loads remain unverified |
| Detached cap, Pingequa firmware, USB | Explicit firmware and hardware information check | Factory `1.1.0` identified through native USB |
| Detached cap, Quartermaster Scout node firmware, USB | Experimental scanner and cluster-hub software profile | Earlier Scout image writes and restarts checked; current `1.3.1-scout.1` image and remote-node traffic still need physical acceptance |
| Top-connector firmware flashing | No GPIO flashing path | Not implemented |

The factory identification trial retained GPS lock and normal display and controls. The later
[GPIO FLOW check](Scout-GPIO-Flow.md#what-has-been-checked-on-hardware) also completed a five-minute idle link
check and a 6 minute 6 second mixed-adapter recording with the Scout seated and its USB socket unplugged.
The saved output cannot attribute individual WiGLE rows to Scout, and this short check does not establish
wireless hub performance or long-term reliability.

For an existing legacy FLOW2 node, retain the [GPIO FLOW guide](Scout-GPIO-Flow.md). For a factory-firmware
check without reflashing, use the steps below. The USB, FLOW2 and Companion profiles are separate; an
ordinary USB node update does not convert a Scout into a different host profile.

The legacy FLOW2 guide includes [first installation using the CardputerZero itself](Scout-GPIO-Flow.md#first-installation-on-cardputerzero),
updates, recovery and disabling the host setup. Flashing uses a USB data cable while detached; after setup,
normal C5 data and GPS use the top connector with Scout USB unplugged.

The current optional [Pingequa Companion integration](Scout-Companion.md) uses
**SYNC-2W v4** with released `esp32-c5-companion v0.4.1`
(`b529da7fcae00802cc6e989720292a28fb4833b4`) and remains opt-in so existing
FLOW2 installations are never modified automatically. On a CardputerZero host
whose boot configuration has already released `BCM7` (and has no FLOW2 marker),
**Node > My nodes > Scout Cap** can verify `board=scout-c5`, `compat`, `noled`,
`obsclock1`, and release semver `>= 0.4.1` and enable the top connector in one
step without creating a root marker file, then auto-join coordinated scanning on
subsequent boots and activities. **Settings > Scout Cap > GPIO link** keeps the
read-only host check available on an unprepared or disconnected host. A status
entry does not claim that a cap is present. When a Scout running Companion firmware (`compat` +
`noled`) is connected over USB or both USB and the top header, Quartermaster
deduplicates the links by `@I`/`@H` factory MAC, hides inapplicable LED
controls, and suppresses cross-family **Old firmware** / **Update firmware**
prompts.

For a previously verified GPIO connection interrupted during Wardrive or Recon, see
[automatic recovery and its limits](Scout-GPIO-Flow.md#automatic-recovery-of-a-previously-connected-scout).
The host can attempt a bounded fresh-session recovery while other radios and GPS keep their existing
settings. Recovery is bounded per active recording: five attempts over about three minutes on Companion, two on the older
GPIO link; verified Companion worker exits and
liveness expiry can qualify, while a failed first connection does not. The older FLOW2 transport retains
its mandatory quiet lease wait. Manual **Recover C5** still requires saving and stopping the activity first.

## Board, firmware and credits

- [PINGEQUA Scout Cap product page](https://www.pingequa.com/products/cardputer-adv-scout-cap) provides the board specifications, connector map and purchase information.
- [PINGEQUA Scout firmware source and releases](https://github.com/pingequalab/scout-cap-firmware) provide the factory firmware and checksums.
- [PINGEQUA's official Scout web flasher](https://flash.pingequa.com/devices/scout-cap) provides factory updates and recovery.

Credit to **PINGEQUA Lab** for the Scout Cap hardware and its board-specific factory firmware work.
The factory firmware builds on **7h30th3r0n3's Evil-M5Project ESP32-C5 companion firmware**, with contributions
credited to both authors under the [upstream MIT license](https://github.com/pingequalab/scout-cap-firmware/blob/main/LICENSE).
Quartermaster's experimental CardputerZero integration and its separate Scout node image are maintained in
this repository. These credits describe the components' origins and do not imply vendor endorsement of the adaptation.

## Before connecting

**Power off the host and detach Scout Cap before connecting the cap's USB-C port for flashing, and keep its USB socket unplugged during normal seated top-connector operation.** PINGEQUA's
[web-flashing instructions](https://flash.pingequa.com/devices/scout-cap) also require detaching before USB
flashing.

Scout Cap v1.0 hardware includes dual-sided back-feed protection (`B5819W` Schottky diode + `U23 AW35112FDR` power path). Controlled bench testing with Scout Cap v1.0 seated on CardputerZero alongside a 921600 baud USB-C link (`esp32-c5-companion v0.4.1`) recorded `vcgencmd get_throttled == 0x0` across 47/47 samples, uninterrupted USB operation across `ext_5v_out` `255 -> 0 -> 255` rail toggling, 1,488 concurrent `/dev/serial0` GNSS sentences with 0 checksum errors, and 60 s Wi-Fi + BLE + re-entry `#START` soak with 0 dropped frames. Even with that bench evidence, Quartermaster keeps detached USB flashing and USB-unplugged seated operation as the recommended everyday procedure; if both paths are present for the same board, Quartermaster deduplicates them by factory MAC so only one active link joins the scan pool.

Keep a GPS source and baud rate that already work. The Scout status pages use Quartermaster's existing GPS
reader and leave its settings in place. For a seated check, open **Hardware** and wait for a fresh GPS fix
outdoors before checking the C5. A GPS fix alone does not establish a C5 connection.

## Check the Scout without reflashing

For current Companion firmware, use [Check GPIO and Connect C5](#connect-scout-through-gpio) above.
The rest of this section describes the **legacy factory-firmware identity check**, which uses a different
prepared host transport. It is not a fallback for an unavailable Companion connection.

On a CardputerZero with the prepared GPIO connection, open **Node > My nodes > Scout Cap**.
These factory-check instructions apply without the FLOW setup marker. If switching back from FLOW, first
[disable its host setup](Scout-GPIO-Flow.md#updates-and-disabling-the-host-setup), restore the factory firmware
through detached USB, and use the separate factory trial when needed. A FLOW connection check will reject
factory firmware rather than treating it as a compatible node.
On a known prepared factory GPIO host with no approved managed or Companion profile, open the Scout's
**Troubleshooting** page and press **G — Legacy GPIO check**. This opens the factory connection details,
including the C5 link, factory firmware and host GPS. The shortcut is not offered for current Companion
operation; an unavailable Companion connection does not fall back to a factory probe.
It starts at **Check**; after a successful check, **Last verified** describes the result from this app session.
The row represents a prepared host connection. Use **Check** to verify the attached board.
Opening the list or its details does not query or flash the board.
The Scout shortcut and **Settings > Scout Cap** lead to the saved Scout entry when present;
the factory checker requires its explicit legacy host profile. The separate detached USB check remains accessible.
Factory `1.1.0` identity has been checked through detached native USB and the separately prepared top connector.

### Seated top-connector check

1. Keep the Scout seated with its USB socket unplugged. Stop and save any active wardrive, then leave Recon.
2. Open **Settings > Scout Cap > Troubleshooting**, then **G — Legacy GPIO check**, if offered for this
   prepared legacy host. This is separate from the current Companion **GPIO link** status page.
3. Press **OK** to run **Check**. The check takes a few seconds and leaves GPS running.
4. Look for **C5 link — Verified at last check**, **Firmware — Pingequa 1.1.0**, and **Host GPS — Locked**.
   GPS may still say **Acquiring** until it obtains a fix.
5. Press **Esc** to return to My nodes. The row now says **Last verified**. This describes the check during
   the current app session. Press **OK** in the details again to check a newly connected or restarted board.

If this legacy factory-check entry is absent, review the
[host-setup prerequisite](#factory-firmware-identification-over-gpio). A normal reboot ends a one-boot
trial; the factory checker then needs its prepared host connection again. The current **Check GPIO**
status action remains separate and does not create that legacy UART. Installing Quartermaster or
flashing a different C5 image does not enable it.

The following examples show the list and details after a successful check. Their values are rendered sample data.

<p>
  <img src="screens/nodes-scout-verified.png" width="320" alt="My nodes lists Scout Cap on the top connector with Last verified status">
  <img src="screens/scout-gpio-verified.png" width="320" alt="Scout Cap details show the last C5 check, Pingequa firmware version and host GPS status">
</p>

The C5 and GPS use separate contacts on the top connector. The independent status rows help distinguish a
GPS fix from a successful C5 identity check. The separate Quartermaster Scout USB image uses the
cap's own USB socket for C5 data; the [FLOW image](Scout-GPIO-Flow.md) uses the prepared top-connector route.
See [PINGEQUA's connector map](https://www.pingequa.com/products/cardputer-adv-scout-cap)
and [M5Stack's CardputerZero expansion interface](https://docs.m5stack.com/en/CardputerZero).

### Detached USB check

This legacy firmware diagnostic is separate from normal Companion GPIO operation and from header USB
routing. Opening it does not enable a USB board or change the connector settings.
The **U — Legacy USB check** shortcut is unavailable while the current Companion setup is enabled,
reserved or eligible for connection. Use **GPIO link** for that setup; detaching the cap alone does not
change its host profile. Do not switch profiles merely to run a legacy check.

1. Stop any wardrive or Recon. Power off the CardputerZero and detach the Scout before connecting its USB cable.
2. Connect the detached Scout's USB socket to a CardputerZero USB host port, then start Quartermaster.
3. Open **Settings > Scout Cap > Troubleshooting**, then press **U — Legacy USB check**. The saved Scout's
   **Troubleshooting** entry leads to the same page. Select the Scout's native USB port. Many ESP32 devices use
   the same USB ID. If you cannot tell them apart, connect only the detached Scout for this check.
4. For an unidentified board, verify that the selected Scout is detached and powered only over USB.
   Choose **Check** and press **OK**. The default is **Cancel**.
5. Read the reported version. A factory Scout can also report its hardware revision, UART state, uptime and
   free memory. Press **OK** to return to the list or **Esc** to leave.

A Scout already running Quartermaster is identified from its existing USB node connection without sending
factory queries. For a selected unknown port, the check requests only `PING`, `IDENT` and, after identification,
`INFO`. A missing or inconsistent identity stops the check. If the port is busy, wait for the other operation
to finish and select the port again. A failed check alone is no reason to flash the board.

This check does not request a reset, flash, configure or pair the Scout. This USB page cannot import radio
observations, create a node link or test the top connector.
Power everything off and disconnect Scout USB before reseating it for GPS use. Leave the working GPS
configuration unchanged.

The manufacturer's [Scout firmware repository](https://github.com/pingequalab/scout-cap-firmware) and
[official Scout web flasher](https://flash.pingequa.com/devices/scout-cap) document its factory firmware and recovery.
Flashing is a separate operation. You can skip it for this check.

## Install the legacy Quartermaster USB node image

Use **Legacy Scout USB** when testing Quartermaster's separate node firmware over USB. First installation replaces the
factory C5 firmware and settings. Factory-firmware identification and seated GPS use do not require this step.
The bundled Scout node image is `1.3.1-scout.1`; physical acceptance of this exact image remains open.

1. Power off the CardputerZero, disconnect its power, remove the Scout from the top connector and connect only the Scout's C5 USB socket to the flashing host. Keep it detached throughout USB flashing and USB node operation.
2. Open **Node > Flash a node**, choose the Scout's native USB serial port, then select **Legacy Scout USB**. This label identifies the Scout-specific legacy USB image.
3. The flasher checks the ROM-reported chip. The Scout profile requires an ESP32-C5 and native USB; selecting it cannot override a different detected chip. GPS-marked ports are refused before flashing. Failure screens identify the stage and reason.
4. After writing and verifying, let the board restart. The native-USB C5 path uses a full-system watchdog reset. If the flasher says it is verified but the node still does not appear, keep it detached from the CardputerZero, unplug its USB for five seconds, and reconnect. Add it under **Node > My nodes**. It should identify as **Scout Cap**, with the node firmware version from the selected Scout image.
5. For USB node communication, keep the Scout detached and attach its C5 USB socket to a CardputerZero USB host port. Use a separate GPS source for this detached arrangement. To reseat the Scout for its existing GPS connection, power everything off and unplug the Scout USB cable first.
6. This legacy USB image does not provide C5 data through the top connector. For the current seated connection, use the separate [Scout Cap Companion image and host setup](Scout-Companion.md#choose-the-matching-firmware). Existing FLOW2 installations retain their [Legacy Scout FLOW2 image and host setup](Scout-GPIO-Flow.md). Keep the GPS configuration that already works when reseated; check Hardware for a fresh fix and verify logged positions before relying on it.

An unknown USB port cannot distinguish a blank Scout from another native USB C5. Select the Scout profile explicitly for its first install. Once identified as a Scout, updates use its separate image automatically. The generic web flasher continues to offer the standard node images; it is not a Scout installer.

If the Scout already runs generic Quartermaster C5 firmware, select it in **Flash a node**, choose **First install**,
then choose **Legacy Scout USB** and confirm the erase. This deliberately replaces its firmware and settings.
Ordinary **Update** keeps the existing profile and settings. Once the node identifies as Scout, its app flashing
flow retains the Scout profile, including when USB discovery finishes after the port list was opened.

During the bench tests, an ordinary RTS reset left the C5 answering its ROM download protocol rather than
starting the application. Espressif's supported watchdog reset restored application greetings without another
firmware write or a physical replug. Its [C5 reset documentation](https://docs.espressif.com/projects/esptool/en/latest/esp32c5/esptool/advanced-options.html)
explains why USB Serial/JTAG core resets can retain download mode. The app applies this reset only to a native-USB
C5 after its chip and security checks; other chips and serial bridges keep their existing reset paths.

## Top-connector transport status

The [manufacturer's pin table](https://www.pingequa.com/products/cardputer-adv-scout-cap) identifies the C5 and GPS contacts separately. Cardputer ADV GPIO labels are not Raspberry Pi BCM pin numbers. Quartermaster uses this mapping on the reviewed CardputerZero host:

| Signal | Scout side | EXT contact | CardputerZero side |
| --- | --- | --- | --- |
| Host sends to C5 | UART1 RX, C5 GPIO6 | 13 | Host TX, BCM7 |
| C5 sends to host | UART1 TX, C5 GPIO7 | 5 | Host RX, BCM22 |
| GPS UART | Independent GNSS connection | 12 and 14 | BCM14/15, existing host GPS configuration |

Factory identification uses 115200 baud. The tested FLOW exp.3 image uses 38400 baud. Both use the same C5
contacts, independently of the GPS UART. Selecting **C5 Serial** in the [Top connector menu](guide/top-connector.md) does not provide the Scout connection
and can take the working GPS UART away. Reserve BCM7/22 for Scout; do not load another GPIO accessory or
SPI CE1 function that claims those pins at the same time.

### Factory firmware identification over GPIO

The **Node > My nodes > Scout Cap** status page can identify original Pingequa `1.1.0` firmware
through a separately prepared `/dev/ttyRFU0` connection. Choose **Check** explicitly. A successful result
shows the factory version and a verified top-GPIO connection; it does not add a scanning node or pair a hub.
The page also reads Quartermaster's existing GPS status without reopening or reconfiguring its GPS port.
The factory check does not assign channels or count as a hub/scanner. If a Scout has already been saved,
its existing **My nodes** entry remains the place to access its connection controls. Distinct board identities
and generic C5 nodes remain separate. Ordinary USB and wireless nodes keep their existing controls.

The hardware trial used Raspberry Pi's firmware UART driver with host TX on BCM7 and RX on BCM22.
The unused SPI CS1 connection was reserved for that UART; the display retained CS0. GPS remained on BCM14/15.
The tested host was a Raspberry Pi Compute Module 0 Rev 1.0 running kernel `6.18.39+rpt-rpi-v8`.
The original normal boot configuration was retained, with the trial settings applied for one boot only.
Installing the package does not automatically alter boot configuration or switch top-port routing. The
separate [persistent FLOW setup](Scout-GPIO-Flow.md#first-installation-on-cardputerzero) writes the reviewed
boot configuration only after an explicit `--enable`. **Scout GPIO link is not configured.** means the
separate host setup is absent or does not match the checked profile.
The optional [GPIO identification trial](Scout-GPIO-Trial.md) documents setup, the supported host profile and
rollback using the trial helper. The helper refuses incompatible or customized boot configurations and
creates a one-boot trial. Quartermaster 1.5.7 also bundles it as a dependency of the explicit persistent setup
tool; package installation never runs its trial actions. Different kernels and vendor overlays require their
own display, pin-ownership and clock validation before this UART profile can be enabled.

The check sends one short `PING` and then `QUIET`, verifies the factory replies, and closes the connection.
It requires the expected UART driver and GPIO mapping, an intact display connection, the checked GPS clock,
and an already powered cap. It never uses the GPS UART or changes the Scout's firmware or saved preferences.
The response parser accounts for the single trailing byte observed when this factory version releases TX.

Full factory node data requires further transport work. The current Raspberry Pi driver has a fixed
32-slot receive ring and polls it every 50 ms. The short PONG fits, while longer replies can overflow at
115200 baud. A larger Python buffer does not resolve that limit. See the
[Raspberry Pi UART driver](https://github.com/raspberrypi/linux/blob/rpi-6.18.y/drivers/tty/serial/rpi-fw-uart.c)
and its [original implementation discussion](https://github.com/raspberrypi/linux/pull/6502).

The released Scout USB image leaves this application UART disabled. The separate
[FLOW image](Scout-GPIO-Flow.md) supplies bounded request/reply data at 38400 baud instead of attempting
to stream full factory replies through the small host buffer. It is not protocol-compatible with PINGEQUA
factory data or another project's ESP-NOW payloads. GPIO flashing is not implemented. The C5 ROM download
UART is a different interface; a working factory application UART does not provide initial or recovery flashing.

## Test the experimental USB cluster hub

These steps apply to Quartermaster's node firmware over detached USB. A physical Scout cluster with remote
nodes still needs acceptance testing. The factory GPIO identification check does not provide ESP-NOW pairing
or a Quartermaster hub connection.

1. Add the USB-connected Scout in **Node > My nodes** and select it.
2. Set **Role > Hub**. Quartermaster keeps the chosen hub and pairing key in its existing node settings. It does not replace a different hub merely because the Scout was plugged in.
3. Use **Add a wireless node** and the existing pairing flow. Supported Quartermaster remote nodes request pairing by holding their own BOOT button for two seconds. The Scout's own GPIO button is disabled by this profile.
4. Start a short wardrive and confirm that remote-node sightings reach the log with the host's GPS position. Check reconnection after unplugging and reconnecting the hub.

A hub dedicates its radio to relaying the cluster; it does not also scan Wi-Fi. The other USB adapters and remote scanning nodes keep doing the scanning. Quartermaster supports one hub, up to 17 wireless nodes and up to 20 nodes overall. Changing hubs can require pairing the remote nodes again; the existing confirmation explains this.

## Per-node Wi-Fi bands

For a scanning node, **Node > My nodes > select node > Wi-Fi bands** offers **All supported**, **2.4 GHz only**, and, for a C5 that reports 5 GHz capability, **5 GHz only**. The choice is saved for that node and applied when channel assignments are recalculated. It is also limited by the wardrive's global band setting and the selected country.

ESP32-C3, C6 and S3 nodes remain limited to 2.4 GHz. ESP32-C5 does not provide 6 GHz scanning. Existing nodes default to all their supported bands. A C5 restricted to 5 GHz leaves 2.4 GHz coverage to other radios; with no other 2.4 GHz radio, that choice deliberately gives up that coverage. Wireless C5 nodes still use the cluster's 2.4 GHz transport channel to deliver observations even when their scan assignment is 5 GHz only.

## Firmware profile and build

The Scout **USB profile** uses native USB Serial/JTAG. It does not initialize UART0, the Stamp-C5 GPIO UART, LED output pins or the GPIO button. It ignores saved LED pin choices and does not automatically become a wireless node when the USB host is absent. USB scanning and the existing USB hub protocol remain available.

This application restriction does not change the chip's ROM boot behavior or eFuses. It is not evidence of board-level electrical isolation. GPIO-only flashing and automatic boot/reset through the top connector remain unimplemented. Keep the Scout detached for USB flashing and USB node operation; seated Quartermaster GPIO use has only been accepted with Scout USB unplugged.

From an activated ESP-IDF 5.5.5 environment, build the USB profile into a review directory:

```sh
cd firmware/quartermaster-node
sh build-scout.sh ../../build/scout-usb-review
```

The Scout candidate was compiled with ESP-IDF 5.5.5, matching its earlier firmware's SDK. Standard node firmware
`1.3.1` retains its separate ESP-IDF 5.5.6 build. The Scout script uses a separate `build-scout-c5` directory and
packages only into `quartermaster/assets/node/scout/` by default. An optional output directory, such as
`sh build-scout.sh ../../build/scout-node`, keeps a review build outside the bundled assets. Its manifest carries
the Scout profile and native-USB transport. Packaging rejects mixing Scout and standard builds; the four-chip
images and generic web flasher continue to use the standard profile.

The firmware workflow has a separate Scout build job. Its compiled-object check refuses application UART/GPIO
setup in the entry point and USB transport, requires native USB input/output, and checks that the application
and bootloader UART consoles are disabled. These checks protect the software profile; they do not establish
electrical isolation of the physical PCB.

The outstanding physical checks for this experimental image are a complete write and restart, GPS lock and
positions after reseating, hub pairing and reconnection, 5 GHz-only scan assignments, and coexistence with
external Wi-Fi adapters on the actual board. Earlier `1.3.0-scout` images completed USB writes and restarts,
but those results do not verify the current image or network-discovery performance.

Scout node firmware `1.3.1-scout.1` corrects the C5 node ID reported to Quartermaster. Update the host application
first. A verified native-USB **Update** can keep the saved node settings under the corrected ID. After an external
flash, **My nodes > Identity changed** offers an explicit **Use saved node settings?** check showing the saved
name, old and new IDs, and current USB port. Ambiguous matches and failed saves keep the original settings.
See [Node identity corrections](guide/nodes.md#node-identity-corrections).
The correction leaves the radio's actual address, hub key and peer records unchanged; it does not add GPIO
flashing or change the requirement to detach Scout before using its USB connector.

## Developer reference

For the top-connector implementation, see the [FLOW integration guide](Scout-GPIO-Flow.md),
[transport and source reference](Scout-GPIO-Protocol.md), and
[factory identification trial](Scout-GPIO-Trial.md). These document different operations. Firmware developers
should preserve the profile boundaries, GPS/display pin ownership and unknown-timing behavior when adapting
the code. Passing software tests or seeing an ESP32-C5 USB ID does not establish compatibility with a
different physical board.
