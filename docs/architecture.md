# Architecture

This page is for developers. It explains how Quartermaster is put together: the processes it runs as, the threads
inside the app, how a sighting becomes a row in a WiGLE log, and where each part of the code lives. The
[user guide](guide/README.md) explains what the app does. [CONTRIBUTING.md](../CONTRIBUTING.md) explains how to run
the tests and build the packages.

## Design principles

- **One codebase, two devices.** The CardputerZero (320×170 framebuffer and keyboard) and the DIY Raspberry Pi with a
  Waveshare LCD HAT (128×128 or 240×240, joystick and three buttons) run the same Python package. Only the display,
  the input and the layout of a screen differ. Everything below the UI is shared.
- **The app runs unprivileged.** Anything that needs `CAP_NET_ADMIN` or `CAP_NET_RAW` goes through a small helper
  that systemd starts on demand, with a fixed command set and every argument checked.
- **A wardrive never stops for an error.** Every worker loop catches unexpected errors, records them once a minute
  at most in `errors.log` (`faults.note`), and carries on. A crash or a power cut loses at most a few seconds of
  rows: logs are written as journals and finished on the next start.
- **Hardware is found, not configured.** Wi-Fi adapters, GPS receivers, the Cap LoRa-1262 and RTL-SDR sticks are
  detected from sysfs, `iw` and the data they send. Nodes are the one exception: they are added by hand.
- **No third-party runtime dependencies beyond the OS.** The app uses Python's standard library, Pillow, pyserial
  and what Debian ships (BlueZ over D-Bus, NetworkManager, `iw`, `aplay`). numpy is used only to synthesize alert
  tones.

## Processes

```mermaid
flowchart LR
    subgraph user["App user (unprivileged)"]
        app["quartermaster<br/>python3 -m quartermaster"]
        mon["Deep scan frame reader<br/>(monitor.run, spawned process)"]
        aplay["aplay<br/>(alert tones)"]
        rtl["rtl_adsb<br/>(aircraft)"]
    end
    subgraph root["systemd"]
        sock["quartermaster-radio.socket<br/>/run/quartermaster/radio.sock"]
        radiod["quartermaster-radio.service<br/>packaging/radiod.py<br/>CAP_NET_ADMIN, CAP_NET_RAW only"]
    end
    bluez["BlueZ (D-Bus)"]
    nm["NetworkManager / iw"]
    app -- "JSON commands" --> sock --> radiod
    radiod -- "monitor frames" --> app
    app -- "pipe" --> mon
    app --> aplay
    app --> rtl
    app -- "scan only, never connects" --> bluez
    app -- "scan requests and results" --> nm
```

| Process | Started by | Why it is separate |
| --- | --- | --- |
| `quartermaster` | The CardputerZero launcher, or `quartermaster@<user>.service` on a DIY Pi | The app: UI, scanning, logging, uploads |
| Radio helper (`packaging/radiod.py`) | systemd socket activation, as a dynamic user | The only privileged code: monitor interfaces, direct scans, radio tuning and the 6 GHz node modes. Whatever a connection changed is put back when it closes, so an app crash never leaves an adapter in monitor mode |
| Deep scan frame reader (`monitor.run`) | `multiprocessing` with the `spawn` context | Parsing 802.11 frames is CPU-bound; a process of its own keeps the screen and the managed scans smooth |
| `rtl_adsb`, `aplay` | The app | Existing tools are used for the RTL-SDR and the sound card, so neither runs inside Python |

## Threads inside the app

The main thread owns the screen and the keyboard. Everything that waits on a radio, a file or the network has its
own daemon thread. Results reach the UI through state the screens read each frame, or through `App.call_soon`, which
runs a function on the main thread.

| Thread | Owner | Job |
| --- | --- | --- |
| main | `ui.app.App.run` | Read keys, update the current screen, draw a frame when something changed |
| `gps` | `gnss.GPS.run` | Find the GPS port, read NMEA, keep the latest fix |
| `hardware` | `ui.app.HardwareWatch` | Notice adapters and GPS receivers being plugged in or out |
| `wifi-<iface>`, `wifi-events` | `wifi.WifiFleet` | One scan loop per adapter, driven by kernel scan events, with polling as the fallback |
| `ble` | `engine.Wardrive` / `recon_engine.Recon` | Bluetooth LE discovery through BlueZ |
| `wardrive-housekeeping` | `engine.Wardrive` | Sync the log, flush extremes, rotate parts, follow adapters |
| `drive-alerts` | `drive_watch.DriveWatch` | Grade the sightings that may matter, at low priority |
| `nodes`, `node-<port>` | `nodes.NodeManager` | Serial links to ESP32 nodes and the channel plan between them |
| `lora` | `mesh.Listener` | Meshtastic and MeshCore on the Cap LoRa-1262 |
| `aircraft`, `rtl_adsb` | `adsb.Receiver` | Mode S frames from an RTL-SDR stick |
| `uploader` | `uploads.Uploader` | Send finished logs once the device is online |
| `tones` | `tones.ToneQueue` | Play alert sounds one at a time |

Two rules keep this safe:

- Shared state is guarded by a lock in the object that owns it, and threads hand data on through queues or sinks.
- A module is always brought in with `import`, never looked up in `sys.modules` from another thread, because a
  module another thread is still importing is only half there. The import lock makes `import` wait for it.

## From a sighting to a log row

```mermaid
flowchart LR
    wifi["wifi.WifiFleet<br/>iw / NetworkManager"] --> sink
    ble["ble.BleScanner<br/>BlueZ"] --> sink
    deep["deepscan.DeepScan<br/>monitor frames"] --> sink
    nodes["nodes.NodeManager<br/>ESP32 nodes"] --> sink
    gps["gnss.GPS"] -- "fix" --> sink
    sink["engine.Wardrive<br/>place, filter, count"] --> tracker["tracker.Tracker<br/>one record per device"]
    tracker --> wigle["wigle.WigleWriter<br/>WigleWifi-1.6 CSV"]
    sink --> watch["drive_watch.DriveWatch<br/>Drive Alerts"]
    wigle --> logs[("~/quartermaster/logs")]
    logs --> up["uploads.Uploader"] --> sites["WiGLE, WDGWars, Wardrift"]
```

1. Each scanner hands a batch of networks or devices to the wardrive's sink, tagged with the adapter that heard them.
2. `engine.Wardrive` stamps the batch with the GPS fix. A node that reports late says how late, and the fix nearest
   that moment is used, its accuracy widened by the distance driven since.
3. Nothing counts until the first usable fix: the timer, the counters and the log all start there.
4. `tracker.Tracker` keeps one record per device with its strongest and weakest sighting, and decides which
   sightings earn a row. By default a device gets two rows: its closest pass and the far edge of its range.
5. `wigle.WigleWriter` writes rows only with a fresh fix and a sane UTC time, because WiGLE discards rows without
   them. The log is a hidden journal while it is written, split into parts at 8 MB so every site accepts it, and
   renamed when finished. A journal found at start is finished by `engine.recover`.
6. `uploads.Uploader` sends finished logs over verified HTTPS and keeps a ledger of which site has which file.

Recon (`recon_engine.Recon`) uses the same scanners and the same classifier (`recon`) as Drive Alerts, but writes no
WiGLE log. The radio ownership lock (`radios`) makes sure only one of the two runs at a time.

## Code map

The package is grouped by layer. Arrows point from a layer to the layers it may import.

```mermaid
flowchart TD
    entry["__main__"] --> ui
    ui["UI<br/>ui.*"] --> domain
    domain["Domain<br/>wardrive, Recon, alerts, mesh, aircraft, nodes, online"] --> base
    base["Foundation<br/>config, faults, names, radios, hardware, power"]
```

| Area | Modules | Responsibility |
| --- | --- | --- |
| Entry | `__main__` | Parse arguments, open the display and input for the device, start the GPS, run the app |
| Foundation | `config`, `faults`, `names`, `radios`, `hardware`, `power`, `powerguard`, `selfupdate` | Settings on disk, error notes, safe display of names heard on the air, who owns the radios, hardware discovery, the battery and the 5 V rails, USB power budgeting, noticing an update |
| Radios | `wifi`, `ble`, `deepscan`, `monitor`, `radio_helper` | Managed Wi-Fi scans on every adapter, Bluetooth LE, monitor-mode listening and its frame parser, the client of the privileged helper |
| Wardrive | `engine`, `tracker`, `wigle`, `gnss` | The wardrive itself, per-device records, the WiGLE CSV format, GPS |
| Alerts and Recon | `drive_watch`, `recon`, `recon_engine`, `recon_vendors`, `dragon_link`, `tones` | Classifying surveillance devices, Drive Alerts, Recon mode, a Dragon Detector on USB, alert sounds |
| LoRa | `lora`, `mesh`, `meshpackets`, `lorawan` | The Cap LoRa-1262 driver, Meshtastic and MeshCore nodes, LoRaWAN operators |
| Aircraft | `adsb`, `modes`, `skyview` | RTL-SDR receiver, Mode S and ADS-B decoding, the aircraft viewer |
| Nodes | `nodes`, `planner`, `flasher`, `biscuit`, `jcmk` | ESP32 nodes over USB serial, sharing channels between them, flashing them, and the two modes in which Quartermaster is itself a 6 GHz node |
| Online | `uploads`, `accounts`, `stats`, `sitelogos`, `updates_check`, `setup_server`, `qr` | Uploads, upload keys, your standing on each site, update checks, the phone setup page and its QR code |
| UI | `ui.app`, `ui.screens`, `ui.*_screen(s)`, `ui.square`, `ui.gfx`, `ui.icons`, `ui.splash` | Navigation and the main loop, every screen, the square HAT layouts, themes and drawing |
| UI devices | `ui.display`, `ui.hat`, `ui.keys` | The CardputerZero framebuffer, the Waveshare HATs, keyboard input mapped to logical keys |

`tests/test_architecture.py` enforces these boundaries: nothing below the UI imports the UI, and every module states
its purpose in a docstring.

### Screens

Every screen is a subclass of `ui.screens.Screen`. It draws into the content area of a `ui.gfx.Canvas` in
`render`, handles logical keys (`up`, `down`, `ok`, `esc` and letters) in `handle`, and sets `refresh` to say how
often it needs a new frame. `ui.app.App` keeps a stack of screens, draws the status bar, banners and key hints
around the current one, and pushes a `Modal` such as `Confirm` or `TextInput` on top when it asks something.

On a DIY Pi the same screens run, and `ui.square.SquareUI` gives the ones that need it a layout of their own for the
square HAT screens. Words that differ on the Pi (button names instead of key letters) come from the `PI_WORDS`
tables and the `diy` flags fed from `app.square`. Themes recolor every canvas as it is drawn, so screens name colors from `ui.gfx` and never mix their
own.

## State on disk

| Path | Written by | Contents |
| --- | --- | --- |
| `~/.config/quartermaster/config.json` | `config` | Settings |
| `~/.config/quartermaster/accounts.json` | `accounts` | Upload keys, readable only by the user |
| `~/quartermaster/logs/` | `engine`, `wigle` | WiGLE logs, summaries, aircraft and mesh files. Dot files are journals still being written |
| `~/quartermaster/recon/`, `aircraft/` | `recon_engine`, `drive_watch`, `skyview` | Recon findings, Drive Alerts, aircraft captures |
| `~/quartermaster/uploads.json` | `uploads` | Which site already has which file |
| `~/quartermaster/errors.log` | `faults` | Unexpected errors, capped at 200 KB |

`QUARTERMASTER_HOME`, `QUARTERMASTER_CONFIG` and `QUARTERMASTER_ACCOUNTS` move these, which the tests use to run in
a temporary folder.

## Packaging

`tools/build_deb.py` builds both packages from the same tree:

- `quartermaster_<version>_all.deb` for the CardputerZero AppStore: the app under `/usr/share/APPLaunch/apps`, with
  the launcher entry and icon, byte-compiled at build time.
- `quartermaster-pi_<version>_all.deb` for a DIY Pi: the app under `/usr/lib/quartermaster/app`, a `quartermaster`
  command that reads the HAT from `/etc/quartermaster/display`, and a systemd unit per user.

Both install the radio helper, its socket, a udev rule and a tmpfiles entry. `tools/build_image.sh` turns the Pi
package into ready-to-flash SD card images. The ESP32 node firmware in `firmware/quartermaster-node` is built with
ESP-IDF, and its binaries ship inside the app so a node can be flashed from the device (`flasher`). The serial
protocol between app and node is described in [firmware/PROTOCOL.md](../firmware/PROTOCOL.md).

## Testing

The suite runs on two library sets in CI, matching Debian 12 and Debian 13 (the CardputerZero), because Pillow
versions draw text slightly differently.

- **Unit tests** drive each module through injected clocks, launchers and fakes (`tests/fakes.py`), so no test needs
  a radio, a GPS or the network. `tests/conftest.py` points every web address at a closed local port.
- **Screen tests** render every screen and compare it with the committed pictures in `docs/screens`, so a change to
  the UI cannot slip through unnoticed.
- **Packaging tests** build both packages and check them against the AppStore's own install path policy.
- **Documentation tests** check that the README and the guides match the code: version numbers, key names, the
  wording on a DIY Pi.
