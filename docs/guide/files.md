# Files and logs

[Back to the guide](README.md)

Everything Quartermaster writes is in the `quartermaster` folder in your home folder (`~/quartermaster`). Your settings and keys are in `~/.config/quartermaster`. Removing the app keeps all of them.

## The quartermaster folder

| File | What it is |
| --- | --- |
| `logs/quartermaster_<date>-<time>.wigle.csv` | The wardrive, in the WiGLE format (WigleWifi-1.6). This is what goes to WiGLE, WDGWars and Wardrift. |
| `logs/quartermaster_<date>-<time>.summary.csv` | One line per recorded visit: name, security, channel, first and last seen, and the strongest and weakest sighting with position and time. An identity can have another visit after leaving the live tracker. For you, not uploaded. |
| `logs/quartermaster_<date>-<time>.aircraft.json.gz` | The aircraft of the wardrive, for WDGWars and Wardrift. |
| `logs/quartermaster_<date>-<time>.aircraft.csv` | One line per aircraft, for you. |
| `logs/quartermaster_<date>-<time>.mesh.json.gz` | The Meshtastic and MeshCore nodes of the wardrive, for WDGWars and Wardrift. |
| `logs/quartermaster_<date>-<time>.mesh.csv` | One line per mesh node, for you. |
| `aircraft/quartermaster_<date>-<time>.track.csv` | A capture from the [aircraft viewer](aircraft-and-lora.md#aircraft-viewer): one line per position heard. Never uploaded. |
| `aircraft/quartermaster_<date>-<time>.frames.avr` | The raw Mode S frames of that capture. Never uploaded. |
| `listen/quartermaster_<date>-<time>_<frequency>MHz_<mode>.wav` | A recording from [Listen](aircraft-and-lora.md#listen): what was heard, as 16-bit sound on one channel. Never uploaded. |
| `recon/recon_<date>-<time>.jsonl` | What Recon flagged. |
| `recon/drive_<date>-<time>.jsonl` | What Drive Alerts found during a wardrive, alerted or not. Never uploaded. |
| `uploads.json` | Which site already has which file. |
| `wifi-names.json` | Private local history of names actually observed for exact Wi-Fi access-point addresses. Used only for historical display hints; never uploaded. |
| `errors.log` | The reason, when something goes wrong. Attach it when you report a problem. |

Files whose name starts with a dot in `logs` are wardrives still being written. After a crash or a power cut, Quartermaster finishes that log the next time it opens and says "Finished the log of your last wardrive."

On a long drive, memory pressure is measured against the combined detailed Wi-Fi and Bluetooth working set, not the total number of identities recorded. The pressure threshold is 25,000 retained records for **Closest and furthest**, or 35,000 for **Full track**. With healthy storage, Quartermaster saves pending observations and summaries before retiring the oldest records toward 20,000 or 28,000 respectively. Recent records can be retired too; they no longer have to be unheard for two minutes. These are working-set thresholds, not absolute process-memory ceilings.

If an identity returns after retirement, it creates another live visit. The live counter and summary therefore describe visits rather than an exact lifetime count of distinct identities. Existing per-part endpoint selection and saved observations are preserved. If storage cannot safely retire accepted records, further recording admissions pause and the app reports omitted-observation counts while scanning, GPS and alerts continue. See [dense-recording memory](../design/dense-recording-memory.md) and [Performance](performance.md) for limits and recovery behavior.

A log is split into parts at 8 MB, so that every site accepts it. After the drive is saved, **Logs** shows those parts as one entry: its report covers the whole drive, **Upload** sends every part and **Delete** removes every part. A part whose performance report is missing, for example after a crash, stays a separate entry. Each new part is a new file, named after the time of its first row. A `-1`, `-2` and so on is only added when that name is already taken, for example when two files start in the same second.

## Remembered Wi-Fi names

`wifi-names.json` keeps up to 20,000 names for exact access-point addresses. A name stops being offered as a hint after 90 days without another named observation. Expired entries are removed when the cache is loaded and rewritten; this is not a scheduled deletion while the app is closed. An entry contains the address, the name and when that name was heard; it contains no GPS coordinates, passwords or upload keys. On Linux the file is created with owner-only permissions. It is not included in uploads or phone log downloads.

The screen marks an unconfirmed historical name as **Previously:**. Only an actual named observation refreshes the history; repeated hidden sightings do not prove the old name is still in use. Names learned by Wardrive and Recon share this cache. Ignored or filtered Wardrive observations do not add entries. Existing recording files are not read to populate it.

File loading and saving run on a background worker. Scan callbacks use bounded memory lookups and updates; there is no per-observation disk write. Saves are grouped at roughly one-minute intervals and on normal app exit. A power loss can lose the most recent cache updates without changing the recording's recovery behavior. A missing, unreadable or malformed history file leaves the app able to record normally.

The cache is independent of recordings. Deleting or discarding a drive does not erase remembered names. To clear it, close Quartermaster completely and remove only `~/quartermaster/wifi-names.json`. On a ready DIY image, use the app's data folder described below. The next session learns names again. Keep this file private if sharing diagnostic files; access-point addresses and names may identify places even though this cache stores no coordinates.

## How rows are chosen

By default each device has at most two rows in a log: its **strongest** sighting (the closest pass) and its **weakest** (the far edge of its range), each with its own position and time. A very weak sighting (below -92 dBm), or one whose position is less sure than 25 m, is not used as the far edge. With **Settings > Rows per device** on **Full track**, more rows are added as you move.

Uploadable rows require a usable fresh GPS fix and a set clock. Optional recording without GPS keeps local rows or summaries separate; it never invents coordinates or makes those observations uploadable. Meeting the local recording rules does not guarantee a service will accept a file or award credit.

## The settings folder

| File | What it is |
| --- | --- |
| `~/.config/quartermaster/config.json` | Your settings. |
| `~/.config/quartermaster/accounts.json` | Your upload keys. Only your user can read it. |
| `~/.config/quartermaster/stats.json` | What [Stats](stats.md) read last from each site, one number a day for the growth, and your Wardrift sign-in. Never your password. Only your user can read it. |
| `~/.config/quartermaster/logos` | The WiGLE and WDGWars logos that Stats read from the two sites. |

## Copying logs off the Cardputer

- Open the [phone setup page](uploads.md#entering-keys-from-your-phone-or-computer-easiest) and tap a log to download it. The page offers the WiGLE logs and summaries.
- Or use SFTP (file transfer over SSH) from a computer, and copy the `~/quartermaster/logs` folder.

## Deleting a log

On the Logs screen, open the log and press **D**. Its summary file is deleted with it.

To end a wardrive and keep none of it, choose **Stop, don't save** when you stop it. See [Wardriving](wardrive.md#stopping-without-saving).

## On a DIY Raspberry Pi

**On a ready SD card image,** Quartermaster runs under its own account, `_quartermaster`, and not under your login. So its files are not in your home folder:

| What | Where on a ready image |
| --- | --- |
| Logs, Recon and Drive Alert files, aircraft captures, Listen recordings, `uploads.json` and `errors.log` | `/var/lib/quartermaster/quartermaster` |
| Your settings, your upload keys and what Stats read last | `/var/lib/quartermaster/.config/quartermaster` |

Your login has a link called `quartermaster` in its home folder. So `~/quartermaster/logs`, `~/quartermaster/recon`, `~/quartermaster/aircraft` and `~/quartermaster/listen` are the folders above, and your login may read the files in them. The settings, the keys and `errors.log` can only be read with `sudo`, for example `sudo cat ~/quartermaster/errors.log`.

**After a manual install,** Quartermaster runs under your own login. Its files are in your home folder, as on the CardputerZero.

**Copying logs off the Pi.** Use the phone setup page, as on the CardputerZero. Or copy them to your computer over SSH, as [Log in](../diy.md#log-in) in the DIY guide shows. It copies the saved drives, the Recon and Drive Alert logs and the aircraft captures.

**What is in a log.** A Pi without a configured supported mesh receiver makes no mesh files (`.mesh.json.gz` and `.mesh.csv`). A supported USB receiver or the separate experimental DIY AIO configuration can supply mesh observations; the CardputerZero header Cap LoRa-1262 route is not assumed on a Pi. The first line of each WiGLE log names the device it was made on. On a Pi that is the Pi's model, such as "Raspberry Pi Zero 2 W Rev 1.0", with the size of the HAT's screen.
