# Wi-Fi adapters

[Back to the guide](README.md)

## The short version

- The chip inside the adapter matters, not the brand. Look up the chip of a model before you buy it.
- Ordinary scanning uses any wireless interface Linux brings up. Support depends on the installed kernel module, its USB ID table, and the adapter firmware.
- Small "nano" adapters are the safest choice for power. Big adapters with several antennas may need a [powered USB hub](power.md).
- You can plug adapters in or out during a wardrive. A new adapter can join once Linux has started it and Quartermaster has checked it.

## Waiting for stable radios

On CardputerZero from 1.5.20, Quartermaster checks for USB devices in the background. You can still use the menus during discovery. **Hardware** can show the last complete list alongside **Checking…** while a new check is in progress.

Wardrive and Recon use a recent list to avoid repeating discovery when you press Start. They check the USB connections and Wi-Fi interfaces again, even with Power guard off. If a radio was replaced, the hub power setting changed or the list is too old, wait for **Checking…** to clear. Check that the expected adapters appear and try again. By default the list is valid for ten seconds after the check finishes.

If **Auto start** is waiting, leave the app on Home to let it start when the radios are ready. A keypress cancels the pending attempt. If a device stays stuck in Linux, it can keep the other radios waiting too. See [Wi-Fi availability](#wi-fi-availability) for how to check an adapter that never becomes ready.

## Which chips work

| Chip | Example adapters | Works? |
| --- | --- | --- |
| MediaTek MT7921AU | ALFA AWUS036AXM / AXML, Netgear A8000, COMFAST CF-952AX, HackerGadgets AC1200 USB-C | 2.4, 5 and 6 GHz capable; enabled bands depend on the OS driver, firmware and regulatory rules |
| MediaTek MT7925U | Netgear A9000 | 2.4, 5 and 6 GHz capable; enabled bands depend on the OS driver, firmware and regulatory rules |
| MediaTek MT7612U, MT7610U, MT7601U | ALFA AWUS036ACM, Netgear A6210, ALFA AWUS036ACHM | Yes, after installing firmware-misc-nonfree |
| Realtek RTL8812AU, RTL8811AU / 8821AU | ALFA AWUS036ACH, TP-Link Archer T2U, Netgear A6100 | Yes |
| Realtek RTL8814AU | ALFA AWUS1900, Netgear A7000 | Yes, with enough power |
| Realtek RTL8812BU / 8822BU, RTL8822CU | TP-Link Archer T3U / T3U Plus | Yes |
| Realtek RTL8811CU / 8821CU, RTL8723DU | Most "AC600" and "AC650" nano adapters | Yes |
| Realtek RTL8851BU, RTL8832BU / RTL8852BU | TP-Link Archer TX10UB Nano, TX20U, ALFA AWUS036AXER | Driver available for listed IDs, including the ALFA's `0bda:b832` on CardputerZero 6.18.39 |
| Realtek RTL8192EU, RTL8188EU, RTL8192CU, RTL8192FU and other N150 / N300 chips | TP-Link TL-WN722N v2/v3, TL-WN822N, Edimax EW-7811Un | Yes, 2.4 GHz |
| Atheros AR9271, AR9170 | ALFA AWUS036NHA | Yes, 2.4 GHz |
| Ralink RT2800 family (RT3070, RT5370, RT5572) | ALFA AWUS036NH, Panda PAU09 | Yes, after installing firmware-misc-nonfree |
| Realtek RTL8852AU / RTL8832AU | ASUS USB-AX56 (`0b05:1997`), D-Link DWA-X1850 A1 (`2001:3321`) | Absent on stock 6.18.39. Present for both IDs in Raspberry Pi OS 6.18.60 arm64 and mainline Linux 6.19 |
| Realtek RTL8852CU / RTL8832CU | TP-Link Archer TX50U (`37ad:0103`) | Absent on stock 6.18.39. The mainline chip driver arrived in 6.19. The TX50U's ID arrived in 7.1 |
| Realtek RTL8922AU / RTL8912AU (Wi-Fi 7) | Selected ASUS (`0b05:1bcf`, `0b05:1bd2`) and Edimax (`7392:3822`, `7392:4822`, `7392:5822`) models | Absent on stock 6.18.39. These IDs are in mainline Linux 7.2 |

## Checking a Realtek USB adapter

Run `uname -r` for the running kernel, `lsusb` for the adapter's vendor and product ID, `lsusb -t` for its bound driver, and `iw dev` for the resulting wireless interface. In Quartermaster, open **Hardware** to see which bands the interface reports. The ALFA AWUS036AXER uses the BU driver. The Archer TX50U is a dual-band 2.4/5 GHz product. [ALFA specifications](https://www.alfa.com.tw/products/awus036axer?variant=39648597278792) · [TP-Link specifications](https://www.tp-link.com/us/home-networking/usb-adapter/archer-tx50u/)

The 6.18.60 Raspberry Pi OS arm64 kernel package contains the AU module with the ASUS and D-Link IDs above. The 6.18.39 CardputerZero image uses a different kernel build. Kernel modules must match the running kernel. The Hardware screen checks the installed driver list, including distribution backports. The mainline version is a reference point. [Raspberry Pi OS 6.18.60 v8 package](https://archive.raspberrypi.com/debian/pool/main/l/linux/linux-image-6.18.60%2Brpt-rpi-v8_6.18.60-1%2Brpt1_arm64.deb) · [TX50U driver entry](https://github.com/torvalds/linux/commit/6678828eb78f3ae0bc6db90436068d5fd0387703) · [Linux 7.2 Wi-Fi 7 USB IDs](https://github.com/torvalds/linux/blob/v7.2/drivers/net/wireless/realtek/rtw89/rtw8922au.c)

For image builders keeping a vendor kernel, the community rtw89 backport built against the 6.18.39 CardputerZero kernel headers and matched the listed AU, CU and Wi-Fi 7 USB IDs. In an offline copy of the stock image, staging its USB modules also changed which shared driver components the existing BU USB and 8852CE PCI drivers would load. Integrate and test the whole driver family at the image level, including scans with the intended adapters. Quartermaster leaves the running kernel and its modules to the OS. [rtw89 driver source](https://github.com/morrownr/rtw89/tree/f2ce66eda6277e5505d5914a8a08454440518702)

## Automatic Wi-Fi and radio choices

**Auto remains the default.** Quartermaster 1.5.11 also offers explicit per-adapter band choices in
**Hardware > select a Wi-Fi adapter > OK** and **Settings > Scanning > Radio assignments**. Stop Wardrive and
Recon before changing a choice. Changing one adapter does not change the others, enable Monitor mode, or
change Scout Cap firmware, its node band setting, or GPS.

Older retired band preferences remain ignored. A new selection must be made in this version before a
manual limit applies; installing the update does not revive a previously removed band preference.

With Monitor mode Off, all Channel priority choices coordinate eligible radios within their permitted
frequencies. **Auto** scans full assigned shares. **Popular + full sweeps** adds revisits within USB shares;
**Full + popular (2 USB)** selects one eligible USB for revisits while others scan full shares. There is no
fixed rule assigning every 2.4 GHz channel to the internal radio: fresh completion evidence and each
radio's enabled bands determine the allocation. Disabled radios remain excluded.

Older automatic 5/6 GHz restriction records are still restored before an affected radio is reused.
Current deliberate band selections remain hard limits during qualification, assignment and recovery.
Native wireless nodes join the allocation only with matching `coord1` hub/leaf firmware and fresh
end-to-end plan receipts. Unsupported and older receivers retain independent operation and are reported
separately; no automatic firmware update occurs. Monitor and Direct scans keep their existing owners rather than being silently disabled. Radio tuning
uses the shared USB scan owner and is restored with that lease. GPS and Bluetooth
retain their existing roles. See [visit modes and coverage limits](channel-priority.md).

The **Hardware** screen shows each Wi-Fi adapter and its current scan status. For an explicit selection, requested bands are shown as a
request until scanning is ready. Active badges then show the actual assigned scan bands; an error does not
pretend the requested bands are active. The full physical capability report is retained. A tri-band adapter
can cover 2.4, 5 and 6 GHz, subject to the
channels enabled by its driver and country settings. CardputerZero's built-in radio supports 2.4 GHz. A model
name such as AC1200 does not grant 6 GHz support.

The available Wi-Fi choices depend on the adapter's reported bands and enabled frequencies:

| Choice | Meaning |
| --- | --- |
| **Auto** | Allow all enabled supported bands and follow the separate Monitor setting. With exact sharing active, the coordinator assigns a share within those bands; Auto is not a fixed 5/6 GHz-only restriction. |
| **All supported bands** | Explicitly allow all enabled bands reported for this adapter and use managed scans, even when other Auto radios use Monitor mode. With exact sharing active, the assigned share stays within that complete allowed set. |
| **2.4 GHz only**, **5 GHz only**, **6 GHz only** | Restrict this USB adapter to the chosen band. Only supported options appear. |
| **2.4 + 5 GHz**, **2.4 + 6 GHz**, **5 + 6 GHz** | Restrict this USB adapter to the chosen pair. Only supported options appear. |
| **Disabled** | Leave this adapter out of Quartermaster scanning without disconnecting its network. |

The complete supported combination appears once as **All supported bands**. For example, a 2.4 GHz-only
adapter has Auto, All supported bands (2.4 GHz), and Disabled; it does not show a second identical full-band
choice. Unknown capabilities show only Auto and Disabled until the driver supplies a usable report.
Built-in radios offer Auto, All supported bands and Disabled, but no restricted subset that would require
taking their internet connection away from NetworkManager.

With Monitor Off, a USB band subset uses a managed-mode scan reservation. Quartermaster checks the live
adapter identity and enabled channels before acquiring it. It refuses to take a connected or connecting
adapter or one carrying the internet route. Scans on the same physical radio are serialized, and the owner
waits for completion and cleanup before returning it to NetworkManager. A selected-band error is shown for
that adapter; it does not silently fall back to scanning bands the user excluded. Other adapters and the
Scout and GPS paths can continue. The adapter's **Auto** choice is a capability constraint, distinct from
the **Channel priority > Auto** visit mode. Both permit exact sharing when its ownership requirements
are met; independent fallback resumes only after the existing cleanup checks pass.

Explicitly assigned adapters use normal managed scans even if USB monitor mode is On or Debug. Auto
adapters continue following the separate monitor setting. Restore an adapter to Auto to let the monitor
planner use it. A band limit is not a promise of a shorter sweep or a greater network count: 6 GHz scan
restrictions, driver behavior, antenna quality and time spent on the selected channels still matter.

Bluetooth controllers retain **Auto**, **Use this radio**, and **Disabled**. CardputerZero Wardrive prefers
an available built-in controller in Auto; if none is eligible, USB fallback remains available. An explicit
selection takes precedence. These selections follow the
radio's permanent address or USB serial when available, with a physical-connection fallback. Unplugged saved
selections can be removed with Auto. A selected Bluetooth controller does not silently switch to another when
it is unplugged. ESP32 nodes, including Scout Cap, keep their separate scan settings in **My nodes**.

**Settings > USB monitor mode** still offers **Off**, **On**, and **Debug all USB**. Off uses normal scanning.
On uses the saved monitor policy. Debug all USB tests every eligible USB monitor's enabled channels and can
use more CPU and power. Changing monitor mode does not rewrite other saved monitor preferences. Connected
radios and the internal internet connection stay protected. See the [monitor guide](deep-scan.md).

**Wi-Fi bands kept** remains a filter on recorded results; it does not assign scanning channels to individual
adapters. Leave it on All to retain observations from every band. Disabled or unavailable channels remain
excluded by the kernel.

## Three or more adapters

Shared-channel scanning can admit up to six eligible USB Wi-Fi adapters. Once each participant has completed the
required initial scan and the handoff has settled, the participants receive non-overlapping channel assignments
within their capabilities, saved band choices and current regulatory limits. Scans can overlap during startup,
handoffs or an independent fallback. The built-in Wi-Fi keeps its own scans and internet connection.

Additional eligible USB adapters wait as spares. A spare can join after a seated adapter leaves and its old lease
has been restored. Adapters already held by the connection guard take precedence, followed by existing shared
participants. Bands available only on a waiting spare can remain uncovered until it joins. The connection guard
still handles up to eight adapters; its capacity is separate from the six shared-channel seats. Monitor and
direct-scan modes retain their existing behavior.

A participant waiting for the radio helper is different from a spare waiting for a shared seat. A confirmed
helper-capacity refusal retries at scan boundaries, at least five seconds apart, without using the adapter's
failure attempts. An **Auto** adapter can keep ordinary scanning while it waits when safe fallback is available.
An explicit band selection keeps waiting rather than scanning excluded bands. Joining or rejoining sharing
requires a fresh qualifying scan. A confirmed new USB attachment receives a fresh admission attempt; an
unreadable or changing interface identity does not authorize a reset or discard the existing reset limits.

Smaller channel assignments do not promise a proportional increase in scan speed. Actual timing depends on the
adapters, enabled channels, USB path and other activity. Choose hub and supply ratings for the actual connected
load; a powered hub does not remove controller or bandwidth limits. See [Power and USB hubs](power.md).

**Physical acceptance is still pending:** software tests use simulated adapters. Sustained use of six USB ports
with mixed Wi-Fi, SDR and LoRa devices and uninterrupted GPS has not yet been confirmed on hardware.

### The USB port limit

The CardputerZero and the Raspberry Pi Zero 2 W have one USB controller with 8 channels. A hub adds ports, but no
channels. An adapter that waits for data keeps its channel, so when all 8 are taken, every USB adapter can stop.

| Connected device | Channels |
| --- | --- |
| MT7921AU or MT7925U adapter, with the driver that comes with Linux | 2 |
| MT7921AU adapter, with the [optional driver](../../packaging/alfa-driver/README.md) | 1 |
| Other USB Wi-Fi adapter | 1 |
| RTL-SDR stick while it is in use | 1 |
| USB Bluetooth, also when it is built into a Wi-Fi adapter | 1 |

**Hardware** shows **USB port is full** when the connected devices need 8 or more, and the wardrive screen names it as
the cause when an adapter then fails. Unplug one of them. With the driver that comes with Linux, three MT7921AU
adapters and an RTL-SDR still fit.

### All adapters on a hub stop together

**USB hub keeps dropping devices** means that two or more devices on one hub disappeared at the same moment and came
back, more than once within 5 minutes. The most common reason is the hub's power. Several adapters scan at the same
time and then draw much more current than one.

1. Save the wardrive.
2. Use a short power cable made for 5 A, and a supply that gives enough current at 5 V. The number of watts on a
   supply often counts for higher voltages only.
3. If it goes on, take one adapter off the hub and try again.

## Automatic connections during a wardrive

When Wardrive starts, Quartermaster asks NetworkManager to pause automatic connections on disconnected
USB Wi-Fi adapters selected for scanning. This keeps a saved network from taking an available scanner
away from its work. The request runs separately from scanning and takes a short time to apply. An adapter
already connecting or connected is left alone, as is a device carrying a default internet route. The
built-in Wi-Fi keeps its normal connection behavior for internet access and uploads.

After **Stop + save**, Stop or Discard, the worker restores the device's previous automatic-connection
behavior. An adapter that already had automatic connections disabled stays disabled. Saved networks and
passwords are never edited. This does not force a connection after the drive; NetworkManager decides
whether an eligible saved network is available. An explicit connection made through the system's Wi-Fi
controls takes precedence over the temporary block.

This applies to Wardrive, including its initial GPS wait. Recon uses the same temporary protection for
USB adapters with an explicit band assignment, then restores it when Recon stops. Auto adapters in Recon
and the idle app keep their existing behavior. Disabled scan adapters are excluded. USB monitor mode remains a separate setting, and normal
scanning still uses NetworkManager when needed. The connection worker handles up to eight USB adapters;
additional Auto adapters keep scanning and report this control as unavailable. A restricted band selection
waits if it cannot acquire the required protection.

Under **Settings > Diagnostics > USB auto-connect**, **Paused** counts adapters with automatic connection
blocked, **Connected** counts protected connections or connection attempts, and **Waiting** means the
worker has not finished checking. **Unavailable** means the OS or device could not provide this control;
Auto scanning continues normally; a restricted selection waits for protection. **Recovery** means restoration is still pending, while **Restored** confirms
that the worker has restored or released its own temporary change. **Automatic** records an external
override that the worker respected. These are counts, not a list of saved networks.

The connection worker uses the app user's existing NetworkManager permission. It does not ask for a password,
install new permission rules, or change a device's managed state. Separate scan workers for explicit
band subsets temporarily change Managed only on their own verified, disconnected USB radios. Recovery
support for the earlier automatic high-band worker remains available. If the main app exits unexpectedly,
each separate worker attempts restoration.
If a worker itself is forcibly killed or NetworkManager cannot be reached, a private recovery record
allows a later Wardrive or Recon worker to retry for the same
device and NetworkManager instance. A pending recovery is not confirmation that restoration succeeded.

Each reserved scan worker has its own private recovery record and helper session. It waits for matching
per-interface scan completion and acknowledged cleanup before restoring NetworkManager management.
At the next Wardrive or Recon start, an unfinished lease is recovered even if that adapter now uses Auto.
This includes leases left by the earlier automatic high-band candidate. Only the affected USB adapter waits for a valid recovery; built-in Wi-Fi,
Bluetooth, Scout and GPS are not put into this lease. A malformed recovery record pauses USB scanning
conservatively and reports that recovery is unavailable. Do not remove recovery files to bypass that check.

If both the app and its cleanup worker are forcibly killed, the USB may remain reserved until a later
Wardrive or Recon start retries the private recovery record. Opening only the idle app does not run this
recovery. Normal Stop + save and an ordinary app exit use the separate cleanup worker.

**Settings > Diagnostics > Radio assignments** is the existing ownership/recovery summary. Its **All**
label does not mean every radio is scanning every channel, and does not disable shared allocation.
When explicit selections are present, this row is labelled **Automatic allocation**. **Recovery** means
an unfinished reservation has not yet been returned safely. The separate **Channel priority** group
shows the current sharing phase, visit mode and participant counts. These statuses are separate from
the USB auto-connect counts. The **Selected Wi-Fi adapters** group separately counts **Ready**, **Waiting**,
**Unavailable** and **Stopped** explicit selections. Ready describes scan readiness, not a guaranteed
discovery on every sweep. Hardware provides the adapter-specific requested/active bands and errors.

## 6 GHz

To scan 6 GHz, look for **6 GHz** in the adapter's supported bands on the Hardware screen. The **MediaTek MT7921AU** and **MT7925U** are examples. A Wi-Fi 6 or Wi-Fi 7 label alone does not specify the bands enabled for that model and country. The CardputerZero's built-in Wi-Fi covers 2.4 GHz.

Linux may mark enabled frequencies **no IR**, requiring passive listening rather than initiating transmissions. Quartermaster retains these enabled frequencies, excludes those marked **disabled**, and leaves enforcement to the driver. Available channels depend on the OS regulatory domain, firmware and driver.

If a tri-band adapter has no 6 GHz results, open **Settings > Diagnostics > Wi-Fi availability**. This distinguishes enabled, disabled, unreported and unknown 6 GHz capabilities and shows the OS Wi-Fi country separately from Quartermaster's Country setting. The same checks apply to standalone DIY and RaspyJack installations. Follow [Missing 6 GHz on a USB adapter](six-ghz.md) before changing scan settings.

With **All adapters listen > Auto** or **Off**, [Deep scan](deep-scan.md) retains ordinary coverage when
there is only one 6 GHz adapter. **All USB** and **Debug all USB** can instead use that eligible,
disconnected adapter for passive monitoring. These explicit choices still protect internet connections.

## "Driver CD" adapters

Many cheap Realtek adapters first show up as a small disc with a Windows driver on it, not as Wi-Fi. Quartermaster installs **usb-modeswitch**, a small tool that switches most of them to Wi-Fi by themselves after a few seconds.

If one stays a disc, the Hardware screen says "Wi-Fi adapter in setup mode. It shows as a driver disc. Replug it." If replugging does not help, the tool does not know that model yet. For the RTL8192FU disc (USB id `0bda:a192`), run this once in a terminal:

```sh
sudo usb_modeswitch -v 0bda -p a192 -K
```

## Wi-Fi availability

### An adapter is present but never finds networks

Check **Hardware** for a radio block or scan-request error before assuming there are no networks nearby.
Quartermaster reads each Wi-Fi PHY's Linux rfkill state separately. A **hardware block** points to a physical
radio switch or platform control. A **software block** means Wi-Fi was disabled in the operating system.
If NetworkManager has Wi-Fi disabled, Quartermaster names that policy specifically. It does not enable radios,
change saved connections, or change Monitor mode automatically.

With the recording saved and closed, these commands only read the state:

```sh
rfkill list
nmcli radio all
ip link show
```

An unassociated Wi-Fi interface can show `state DOWN` while its flags contain `UP`; that is normal and does not
prove scanning is disabled. Quartermaster distinguishes the administrative `UP` flag from link association.
An administratively down interface is reported when a scan request fails, since normal scan setup can bring
a newly plugged-in adapter up.

If you intentionally want Wi-Fi enabled and `nmcli radio all` says its Wi-Fi policy is disabled, turn Wi-Fi on
in the OS settings. The equivalent explicit terminal action is:

```sh
sudo nmcli radio wifi on
```

This is a global Wi-Fi policy change, not a per-adapter scan setting. NetworkManager can reapply its saved disabled
policy after a reboot, so `rfkill unblock wifi` alone may not resolve that case. A hardware block must be cleared
using the hardware or platform control. Quartermaster rechecks the state and normal scan errors clear after a
successful scan. A rejected D-Bus or `nmcli` scan request is no longer counted as a successful empty sweep.
An accepted scan that genuinely hears no access points remains a valid empty result.

For an intermittent MT7921AU initialization failure, read the current boot's kernel messages:

```sh
journalctl -k -b --no-pager -n 200
```

Messages such as `mt7921u ... hardware init failed`, Bluetooth command timeouts and a USB-device reset close
together can identify a driver/USB initialization problem. They do not by themselves prove its cause. Save the
recording before testing an unplug/replug, and compare the messages with the same adapter and USB port. A warm
reboot may leave USB accessories powered. Quartermaster does not blacklist `btusb` or remove USB Bluetooth
support as a workaround; supported USB Bluetooth and the built-in controller remain available.

Hardware reports these transport failures as a **USB initialization error**, rather than declaring that the
adapter needs more power. An isolated `mt7921u ... hardware init failed` message receives the same hint when
the retained log identifies the adapter's current USB attachment. If that attachment boundary is missing,
the isolated message is not enough to replace the generic startup status. The power-specific startup message
is reserved for an explicit undervoltage or overcurrent report. A new rfkill block also appears while an earlier scan is finishing, so an old sweep count
does not hide the blocked state. These checks do not change scan timing, radio ownership or Power guard.

### MT7921AU fails before a Wi-Fi interface appears

If the USB adapter is listed in Hardware but has no `wlan` interface, a faster scan setting cannot repair
that initialization failure. First save the drive and export **Settings > Diagnostics** before unplugging
the affected adapter. The report includes a bounded `usb_startup` section for these missing-interface
devices. It contains the USB product ID, startup reason, driver-binding flags and any confirmed
current-attachment reset-before-initialization-failure sequence. It uses the existing cached Hardware
check; exporting does not run another receiver probe or change a radio setting. It omits device labels,
USB serial numbers, interface paths and raw kernel text.

The flags describe observed events, not the root cause. `usb_bluetooth_bound` means a Bluetooth driver is
bound to another function of this same USB device; it does not prove that Bluetooth caused the failure.
The reset/failure flags require the matching USB port and device number after the current attachment.
A missing attachment marker or unreadable log leaves that evidence unconfirmed. Unplugging changes the
attachment and clears its cached diagnosis, which is why the report should be saved first.

For a recurring failure, the next steps are:

1. Record the OS image/version and running kernel, plus the saved Diagnostics report. A Quartermaster
   app update does not replace the operating system's Wi-Fi or Bluetooth drivers.
2. With the recording saved, capture the current boot's kernel log and USB driver topology. These
   read-only commands are useful on Debian-based images:

   ```sh
   uname -r
   cat /etc/os-release
   lsusb -t
   modinfo -F filename mt7921u
   modinfo -F filename btusb
   modinfo -F firmware btmtk
   dpkg-query -W firmware-mediatek bluez
   journalctl -k -b --no-pager -n 500
   ```

   Missing packages or modules are useful evidence; do not substitute an unrelated module to suppress
   the error. Review raw output for addresses, device serials and other private information before sharing.
3. Use the OS image maintainer's supported kernel and MediaTek firmware update procedure, keeping a
   backup and the earlier working image available. On Raspberry Pi OS, follow its
   [software-update instructions](https://www.raspberrypi.com/documentation/computers/os.html#update-software).
   A custom CardputerZero or Kali image may require its maintainer's own packages. Retest the same
   adapter and connection after the required reboot; a newer version alone is not proof of a fix.
4. If initialization still fails, compare a cold attachment and a warm reboot with Quartermaster closed.
   A recurring failure while the app is closed belongs in an image/kernel report with those logs. Once
   Linux creates the Wi-Fi interface again, reopen Quartermaster and verify fresh scan returns and
   channel assignments. Check GPS and Bluetooth reception as part of that acceptance.

The MediaTek Bluetooth recovery code can reset the whole USB device. This makes the reporter's
Bluetooth-timeout/USB-reset sequence plausible, but the same-device mapping and timing still need
confirmation on the failing unit. See the [MediaTek reset rationale](https://lists.infradead.org/pipermail/linux-mediatek/2021-August/027836.html)
and [Linux 6.18's `btusb_mtk_reset` implementation](https://github.com/torvalds/linux/blob/v6.18/drivers/bluetooth/btusb.c#L2632-L2657).

Disabling `btusb` globally removes other USB Bluetooth receivers as well. Selecting internal Bluetooth
in Quartermaster only chooses the scanning receiver; it does not prevent the kernel from initializing
a USB Bluetooth function. Per-interface USB authorization exists in Linux, but a rule applied after
driver probing may be too late to prevent this initialization sequence. A temporary, device-specific
Bluetooth isolation trial should therefore be supervised by the image maintainer, with the exact
interface identified, recordings stopped, and a restore procedure. It is not an automatic Quartermaster
repair. The [kernel's interface-authorization documentation](https://docs.kernel.org/usb/authorization.html#interface-authorization)
describes the mechanism and the need to reprobe interfaces when restoring them.

## Firmware

Most adapters need a small file called firmware to start. The install brings the firmware packages for MediaTek Wi-Fi 6 chips, Realtek and Atheros (firmware-mediatek, firmware-realtek, firmware-atheros).

The **MT7601U, MT7610U, MT7612U** and **Ralink** adapters need **firmware-misc-nonfree**, which the CardputerZero image leaves out. Quartermaster does not install it for you, so that its own install never fails when that package cannot be fetched. Install it once, while online:

```sh
sudo apt install firmware-misc-nonfree
```

Then unplug the adapter and plug it in again. The Hardware screen names the package when one is missing: "Firmware missing. Install firmware-misc-nonfree." If it says "Firmware missing. This system needs newer firmware.", the package is there but too old for this adapter.

## Which adapters can listen (for Deep scan)

Quartermaster 1.5.6 includes [automatic USB monitor mode](deep-scan.md#automatic-usb-monitor-mode)
to every enabled channel reported by the adapter, including non-preferred 6 GHz channels.
Select **USB monitor mode On**, **All adapters listen All USB**, and **Monitor adapter Auto** to use each capable USB
radio during a wardrive or Recon. This mode checks the driver's reported monitor capability, including drivers
outside the list below. It preserves internal Wi-Fi and connected USB adapters. Ordinary scanning resumes if
monitor setup fails. Upgrades preserve existing saved settings; monitor mode remains optional.

[Deep scan](deep-scan.md) needs an adapter whose driver supports monitor mode (listening to all radio traffic). Quartermaster uses it with:

- MediaTek MT7921AU, MT7925U, MT7612U and MT7610U,
- Realtek RTL8812BU / 8822BU and RTL8811CU / 8821CU,
- Atheros AR9271.

Normal wardriving needs no monitor mode. Every adapter marked Yes above scans normally.

## Recommended

- **Wi-Fi:** an MT7921AU adapter, such as the HackerGadgets AC1200 USB-C WiFi Card, for 2.4, 5 and 6 GHz in one.
- **Simple extras:** TP-Link Archer T2U or T3U, TP-Link Archer TX10UB Nano, RTL8811CU nano adapters.

## How many adapters?

See [Power and USB hubs](power.md#how-many-adapters).

## Recovery reset checks

A recovery reset is eligible only for a supported adapter that previously worked and is now missing
its network interface. Before resetting it, Quartermaster checks the current USB attachment, confirms
that the interface has not returned, and verifies the opened USB device. A changed or unverifiable
attachment is refused. The existing retry spacing and reset limits still apply.

These checks protect a reconnect that overlaps a pending reset. They do not change channel allocation,
ordinary scan recovery or the selected Monitor mode, and they cannot prevent every power, cable,
controller or driver failure. A diagnostic capture is still needed to attribute a spontaneous removal.

## On a DIY Raspberry Pi

**Kernel version.** On a DIY Pi, run `uname -r` to see which Raspberry Pi OS kernel is running. Mainline Linux gained drivers for the MT7925U in 6.7, the RTL8812AU and RTL8811AU / 8821AU in 6.13, the RTL8814AU in 6.15, and the RTL8851BU and RTL8852BU in 6.17. Distribution kernels can backport drivers. For the Realtek AU, CU and Wi-Fi 7 models above, the Hardware screen uses the installed driver list to check your adapter's USB ID.

**The built-in Wi-Fi** of a Zero W, Zero 2 W or 3B covers 2.4 GHz. A 3B+ or 4B also covers 5 GHz. None of them covers 6 GHz. For 6 GHz, add an MT7921AU or MT7925U adapter, and set the Pi's own Wi-Fi country. See [Getting the most networks](more-networks.md#on-a-diy-raspberry-pi).

**Tri-band adapters.** The DIY image's 6.18 kernels have the MT7921AU and MT7925U drivers, and the image has their firmware. They have no USB driver for RTL8852CU / RTL8832CU or RTL8922AU adapters, so those do not start at all. See [Which chips work](#which-chips-work).

**Firmware and driver discs.** The Pi package brings the same firmware packages and the same **usb-modeswitch** as the CardputerZero package. When an adapter needs **firmware-misc-nonfree** and the Pi does not have it, the Hardware screen names it. Install it as shown above.

**On a Zero,** there is only one USB port for data, so the adapters go on an OTG hub. See [Power and USB hubs](power.md#on-a-diy-raspberry-pi).
