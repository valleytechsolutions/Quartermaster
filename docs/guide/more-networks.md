# Getting the most networks

[Back to the guide](README.md)

## The basics first

These matter more than anything else:

- **A good GPS fix.** Nothing is logged without one. See [First start and the GPS](first-start.md).
- **Adapters that work.** Check the Hardware screen (**H**) for amber lines before you drive.
- **Enough power.** Adapters that brown out miss networks. See [Power and USB hubs](power.md).
- **Settings that keep everything.** Leave **Wi-Fi bands kept** on **All**, **Weakest signal kept** on **Everything**, **Pause between sweeps** on **None** and **Hidden networks** on **Log**. These are the defaults.

**Rows per device** does not change how many networks you find. **Full track** only adds more rows for the same networks.

## Continuous scanning and alerts

During a wardrive, Wi-Fi adapters run repeated sweeps on their own workers while Bluetooth discovery runs on a separate worker. With **Pause between sweeps > None**, Quartermaster adds no optional rest between Wi-Fi sweeps. An alert's sound plays on another worker, so waiting for the speaker does not stop either scan.

A radio visits channels in turn; continuous scanning cannot mean hearing every channel at the same instant. Sweep duration, operating-system scan limits, a selected battery-saving pause and [Power guard](power.md) still affect when a channel is heard again. **Alert pacing** changes notification timing only. It does not slow the radio loops.

## How Bluetooth is scanned

The normal wardrive and Recon scanner starts a long-lived BlueZ **Bluetooth Low Energy (BLE)** discovery session on one Bluetooth controller. Discovery stays active between reads. **Bluetooth check**, which defaults to **1 s**, is how often wardriving reads the discovered devices and their current information; choosing **0.5 s** reads it more often without starting and stopping discovery each time.

Advertisements can provide a device address, name, signal strength, service identifiers, manufacturer data and service data. The detection rules use that information to recognize supported devices. The wardrive logger uses accepted observations with the GPS fix to place devices in the log. Alerts can work while waiting for the first GPS fix; logging waits for a usable fix. Neither path pairs with or connects to the discovered device.

The active scan requests **LE**, not a Bluetooth Classic inquiry. Existing Classic records supplied by BlueZ can still be parsed, but that is not full active Classic discovery. The normal scanner uses one controller; [fox hunt](alerts.md#fox-hunt) has a separate path that can listen with multiple Bluetooth adapters. Added nodes can also supply their own BLE observations.

Unchanged BlueZ cache entries are not treated as fresh radio sightings. A changed name, manufacturer payload, service payload or other detection evidence is checked even if the signal-strength number stays the same; it does not manufacture a fresh GPS log row or a new point in Recon's following history solely because cached metadata changed. If discovery stops or the controller disappears, Quartermaster retries and reports the scan state. Individual BlueZ calls have explicit timeouts; reconnecting can require several calls.

BlueZ documents the distinction between LE and Classic discovery and the advertisement fields in its [Adapter API](https://bluez.readthedocs.io/en/latest/adapter-api/) and [Device API](https://bluez.readthedocs.io/en/latest/device-api/).

## How the bands are shared

- **Adapters in the Cardputer** request scans across their supported bands. A tri-band adapter can scan 2.4, 5 and 6 GHz while the built-in Wi-Fi scans 2.4 GHz beside it. The driver and regulatory settings determine the channels actually visited.
- **Nodes** split the channels between them, so with more nodes each channel is heard more often. See [Nodes](nodes.md).
- **Listening adapters** (Deep scan) also split the channels between them, each on its own share.
- **Wi-Fi bands kept** only leaves networks out of the log. It never finds more.

For 6 GHz you need a Wi-Fi 6E adapter (MT7921AU or MT7925U). See [Wi-Fi adapters](wifi-adapters.md#6-ghz).

## How fast an adapter scans

A sweep is one scan requested from an adapter. Its duration depends on the driver, channels visited, connection state and radio conditions. With **Pause between sweeps > None**, Quartermaster adds no optional rest after a successful sweep, but the operating system can still delay the next one.

- **Kernel events keep the next sweep moving.** When Linux supplies scan events, Quartermaster checks them every 0.1 seconds and reads the results after a sweep finishes or aborts. Before requesting another managed scan, it leaves at least 1.6 seconds from the last observed scan start. A short sweep can therefore finish before the next request is allowed.
- **Long managed sweeps can deliver partial results.** With kernel events available, Quartermaster reads an ongoing scan's available results about every 2 seconds. This can get detections to the screen and alerts before the whole sweep finishes. It is not a two-second delivery guarantee: command delays, detection checks and queued alerts can add time. Direct scans through `iw` or the radio helper normally return their results when the scan completes.
- **Recent cached results are retained across reads.** Quartermaster uses a lookback of up to 25 seconds between reads, extended for a longer current sweep. When available, kernel timestamps suppress duplicate observations. This helps preserve results heard between reads; it cannot recover entries already missing from the kernel cache. GPS eligibility, logging filters and storage failures still determine what reaches a saved log.
- **It falls back by itself.** Without usable scan events, Quartermaster polls the results once a second until the count of fresh entries holds steady or the scan wait reaches its limit. A quiet part of a scan can look finished to this fallback, so its read count is not a precise count of completed radio sweeps.

The usual NetworkManager Wi-Fi backend limits scan starts to at least **1.5 seconds apart while disconnected** and **8 seconds apart while connecting or connected**, as its [scan scheduling code](https://github.com/NetworkManager/NetworkManager/blob/1.52.0/src/core/devices/wifi/nm-device-wifi.c) shows. These are minimum intervals, not guaranteed repeat rates; a busy adapter or a longer sweep can take more time. Quartermaster preserves these limits.

For example, the [scheduler tests](../../tests/test_sweeps.py) model a short 0.68-second sweep and a longer 5-second sweep with a disconnected adapter. The short one waits for the next allowed start; the longer one can be followed by another request as soon as it finishes. These are simulated timing examples, not measurements of your hardware.

**Pause between sweeps** adds a rest after each sweep to save battery. [Power guard](power.md) can stagger startup and slow or park extra adapters after detecting USB power trouble. Additional adapters or [nodes](nodes.md) can improve channel coverage when the power supply and drivers support them.

If NetworkManager explicitly refuses a scan request, or its scan tool is missing, the adapter reports an error and retries. An accepted scan that simply hears nothing is still a valid empty sweep. Check the Hardware screen when an adapter reports a problem; a running wardrive does not mean every attached radio is succeeding.

To see how fast the adapters of your own device sweep, the repository has a tool. Stop the wardrive, then run it on the device, in a copy of the repository:

```sh
python3 tools/scan_probe.py
```

With two USB adapters it takes about a quarter of an hour. It prints numbers only, never a network name or an address, and it changes no setting. The report is also saved in `/tmp/qm-scan-probe.txt`. It says how often each adapter sweeps, how many networks the old and the new way of scanning hear, how soon a network is handed on after it was heard, and whether USB power ran short or a radio stopped answering during the run.

## Options that can help

They are under **Settings > Deep scan**. Deep scan, Direct scans and Radio tuning are **Off** by default. All adapters listen is on **Auto** by default, but it only does something once Deep scan is on. They need the [radio helper](deep-scan.md#the-radio-helper) that the install adds, and one restart after the first install.

### Deep scan

A spare USB adapter stops normal scanning and listens to all Wi-Fi traffic instead. Every network it hears goes into the log like any other. It also hears Flock cameras that only send short "probe" messages and never show a network of their own. It never sends anything. See [Deep scan](deep-scan.md).

### All adapters listen

With two or more USB adapters that can listen, **Auto** keeps the fewest adapters on normal scans that still cover every band, and every other USB adapter listens on its own share of the channels. **Off** keeps only one listening adapter.

### Direct scans

USB adapters start their own scans through the radio helper instead of through NetworkManager (the program that manages Wi-Fi connections). The results are fresher.

### Radio tuning

During a wardrive, power saving goes off on USB adapters, and their transmit power goes up to the limit your country allows, as Linux reports it. Both are put back when the wardrive ends. Power saving can make an adapter doze between scans. The install also keeps some devices from going to sleep while they are plugged in: the 7 adapters that can listen, u-blox GPS receivers and nodes on the ESP32's own USB port. See [the radio helper](deep-scan.md#the-radio-helper).

## Legal limits

- Quartermaster **never changes the regulatory domain**, the country setting Linux uses to decide which channels and how much power are allowed. Radio tuning only goes up to the limit that Linux reports for that country. **Settings > Country** sets the channels the nodes use, the LoRa cap's band and the channels Deep scan listens on (only those the adapter allows). It never changes the regulatory domain.
- Deep scan only listens and never sends a frame.
- 6 GHz in the United States is listen-only, and Linux enforces that.
- Quartermaster never joins a network by itself and never pairs with a device. Only **Settings > Home Wi-Fi** joins a network, the one you choose, and never during a wardrive.
- Record only what is legal where you are.

## An honest note

Deep scan, All adapters listen, Direct scans, Radio tuning and Power guard have safeguards to preserve coverage:

- An adapter only listens when every one of its bands is still covered by normal scans (with a single listening adapter, nodes count for 2.4 and 5 GHz). 6 GHz is always kept by an adapter that scans normally.
- The only 6 GHz adapter always keeps scanning normally.
- If the processor gets too busy, listening adapters go back to normal scans one at a time.
- Power guard can stagger startup even before trouble appears. It slows or parks extra adapters when it detects trouble; it protects the built-in radio, GPS and nodes from those reductions.

Still, every street and every set of adapters is different. Whether an option finds **more** networks for you depends on your route and hardware. The only way to know is to compare.

## How to compare two drives

1. Pick a fixed route of 10 to 20 minutes and drive it four times, at about the same time of day.
2. Use the order **A, B, B, A**: lap 1 with the option off, laps 2 and 3 with it on, lap 4 off again. This evens out changes in traffic and time.
3. Start and stop a separate wardrive for each lap, so each lap has its own log.
4. Compare the number of Wi-Fi networks on each summary, band by band (2.4 / 5 / 6 GHz).

If you have a computer with Python, the repository has a tool that does the comparison for you. Copy the four `.wigle.csv` logs to the computer (see [Files and logs](files.md)) and run, in a copy of the repository:

```sh
python3 tools/deepscan_ab.py --a lap1.wigle.csv lap4.wigle.csv --b lap2.wigle.csv lap3.wigle.csv
```

For each band it prints how many unique networks each set found, how fast new ones came in, and how many of A's networks B found too. It passes only when B finds at least as many networks as A on every band.

## On a DIY Raspberry Pi

- **The built-in Wi-Fi** of a 3B+ or 4B sweeps 2.4 and 5 GHz. On a Zero W, Zero 2 W or 3B it sweeps 2.4 GHz only. See [Wi-Fi adapters](wifi-adapters.md#on-a-diy-raspberry-pi).
- **Set the Pi's own Wi-Fi country.** Quartermaster never changes it, on a Pi either. A ready SD card image does not set one. Until you set it, Wi-Fi keeps to the channels that are allowed everywhere, which leaves out 6 GHz and a few other channels. Set it on the **Localisation** page of Raspberry Pi Imager, or log in and run `sudo raspi-config nonint do_wifi_country US` with your own two-letter country code in place of `US`.
- **Settings > Country** sets the channels the nodes use and the channels Deep scan listens on, as on the CardputerZero. A Pi has no LoRa band to set.
- **Sweeps follow one another as closely as NetworkManager allows** on a Pi too, as [How fast an adapter scans](#how-fast-an-adapter-scans) says. A connected built-in adapter normally has the same minimum eight-second interval, and actual scans can take longer.
- **The options that can help** need the radio helper. The Pi package and the ready images have it. See [Deep scan](deep-scan.md#on-a-diy-raspberry-pi).
- **To compare two drives,** copy the logs off the Pi as [Files and logs](files.md#on-a-diy-raspberry-pi) shows.
