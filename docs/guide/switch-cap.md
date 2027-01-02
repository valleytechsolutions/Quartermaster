# Switch between Scout and LoRa caps

On a CardputerZero booted with the reviewed Scout layout, **Switch cap** can select which
cap owns the header and remember that selection for later boots. Quartermaster briefly closes and
reopens to release its connections. Linux and the display controller are not
restarted. Saved Monitor, GPS, band, role, Bluetooth, LoRa and channel-priority
preferences remain unchanged.

Open the same screen from either:

- **Settings > Scout Cap > GPIO link > S: Switch cap**, including when Scout is
  disconnected. The saved Scout node's GPIO link uses this screen too.
- **Radio > LoRa > Check LoRa cap > OK: Switch cap**.
- **Hardware > Remembered cap: Scout Cap / LoRa Cap** when the header is paused.

Header USB-board activation and C5 Serial remain under **Settings > Top
connector**. Scout's Role, Wi-Fi bands and Bluetooth controls stay in its own
node settings.

A remembered cap owns the shared header. Top connector, C5 Serial and other
top-board selections explain that ownership and refuse conflicting changes
instead of saving a choice that cannot take effect. Returning to a different
header setup requires its separate administrator preparation; this screen
switches only Scout and LoRa. Users who have not remembered a cap retain their
existing connector workflow.

## Change the cap safely

The CardputerZero does not support changing a cap while it is on.

1. Save the recording and quit Quartermaster.
2. Slide the power switch to the left. Wait for a full shutdown. A dark screen alone can mean that only the display is asleep.
3. Change the cap. Fit the antenna before using the LoRa cap.
4. Switch the device on, open Quartermaster and activate the cap as below.

[All the steps in one list](new-features.md#change-between-the-scout-and-lora-caps)

## Use the fitted cap now

1. Save and stop any recording. Finish Recon, node/hub operations, recovery,
   flashing and radio tools. The helper verifies that previous owners have
   released the hardware before changing anything.
2. With the intended cap already fitted, choose **Scout Cap** or **LoRa Cap** and
   press **OK: Use this cap**. Read and confirm the app restart.
3. Quartermaster closes its connections, shows a progress frame during the handover, remembers the choice, activates the supported host route,
   and returns to Switch cap. **Host now** is the verified effective owner;
   **Remembered cap** is the saved choice.
4. Check the cap itself: **GPIO link > R: Check GPIO** and Connect C5 for Scout,
   or **Check LoRa cap > R: Check cap** for LoRa. Host readiness alone does not
   identify a fitted cap or confirm radio reception. Check GPS before recording.

<img src="../screens/cap-switch-progress.png" width="320" alt="A visible Switching to Scout Cap message remains during the host handover before Quartermaster reopens">

LoRa activation adds only the owned SPI0.1 device. Switching back removes that
device, verifies that its shared pins are released in the required state, and
makes them available to Scout. SPI0 and the display on SPI0.0 stay bound. The
operation does not flash firmware, change header USB routing, reset USB radios
or rewrite saved GPS settings.

## Status and recovery

| Status | Meaning |
| --- | --- |
| Host now | The effective profile verified against the running host. It is not physical cap identification. |
| Remembered cap | The saved choice. Hardware opens Switch cap with this choice selected; cap-specific entry points can preselect their own cap. It does not identify the fitted hardware. |
| Next boot | Before a cap has been remembered, this shows the existing prepared boot profile. |
| Active | The current host ownership is verified for that cap. Check the cap's own connection separately. |
| Unfinished | An activation was interrupted or its result is uncertain. Use Check and read the reason before retrying. |
| Not verified / unavailable | The host layout, kernel, ownership or helper cannot be verified. The app does not take the pins. |

**R: Check** is observational. It does not acquire the radio, change pins or
reboot. A failed operation stays visible when the background status refreshes.
An activation failure is never silently converted into boot preparation.

Runtime switching currently requires the reviewed Scout boot reservation,
kernel and retained Companion preparation. An older LoRa boot layout claims
its chip-select pin at controller startup and is not assumed to support the
same live handover. Unsupported layouts receive an explanation instead of
resetting or rebinding the display controller. Initial host setup uses the
[Companion migration procedure](../Scout-Companion-Migration.md).

**Use this cap** stores the selected cap separately from the host's startup
layout. It retains the reviewed Scout reservation as the common baseline, so
LoRa can be added and removed through its owned SPI child after future boots.
After a normal reboot, Quartermaster opens its normal menu. The remembered cap
is shown in Hardware, with header use paused until you activate the fitted cap.
Open **Switch cap** when needed, choose the cap that is physically fitted, and
select **Use this cap**. Header power, header GPS, Scout connection and LoRa
detection remain paused until that explicit activation. Independent USB radios,
USB GPS and their normal Auto start behavior remain available.

If no cap is fitted, use the app normally. **Continue without cap** on the paused
Switch cap screen returns to the menu without running a helper or changing pins,
settings or the remembered choice. It does not release an already active owner;
that navigation action is only offered while the header is inactive.

The app then activates the chosen route and reopens without another system
reboot. Later launches in that same boot keep the verified route and ordinary
Auto start behavior. The command-line **--probe** check
reports the paused header instead of restoring or probing it. Remembering a
choice does not identify a physical cap, which is why activation after a new
boot remains explicit rather than probing an unknown accessory.

<img src="../screens/cap-switch-first-boot.png" width="320" alt="Switch cap highlights the remembered cap and offers continuing without a cap while the header is paused">

A missing, interrupted or changed ownership record pauses header use and shows
the reason on Switch cap. The app does not keep retrying a failed startup or
silently choose Scout instead. Independent USB radios and USB GPS remain
available. Check the reason and explicitly select the intended cap to recover
when the host is ready. A legacy boot-preparation request cannot silently
replace the persistent startup baseline.

## Gh0st OS

These notes apply with Gh0st OS's default app isolation. A LoRa/GPS cap does not need Switch cap
there. Open **Radio > LoRa > Check LoRa cap**
to check the radio, and leave **Settings > GPS source** on **Auto** for its GPS.

Switching to or from a Scout cap is not available there:

- Gh0st OS runs each isolated app in a sandbox. Even with administrator access, the switch helper would
  see only Quartermaster's own processes, so it could not check whether another app is using the
  header.
- Switch cap supports only the CardputerZero kernel and display setup it was reviewed with.
  Gh0st OS ships a different kernel.

If the screen says **Cap ownership cannot be verified in this app session**, Quartermaster could
not confirm that the header is free, so it stays paused. USB radios and USB GPS keep working.
If **Check LoRa cap** says the LoRa SPI driver is unavailable, SPI must be enabled on Gh0st OS
itself. Quartermaster cannot enable it from the sandbox.

## Physical limits and validation

M5Stack does not support powered insertion or removal of the LoRa cap on
CardputerZero. Power off for the physical cap change as described in its
[Cap LoRa-1262 guide](https://docs.m5stack.com/en/cap/Cap_LoRa-1262). Runtime
software selection can avoid an additional profile reboot after the correct
cap is fitted; it does not make the connector hot-swappable or let both caps
own the same pins at once. Removing a cap also removes that cap's GPS source.

Automated checks cover process ownership, status validation, interrupted
transitions and the handover between app sessions. On one CardputerZero, the
caps were changed once in each direction with the power off, and Switch cap
finished both handovers without another system restart.
