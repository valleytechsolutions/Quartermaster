# Pingequa Scout Cap Companion firmware

This folder contains the unmodified Scout Cap merged image from Pingequa
Labs' [ESP32-C5 Companion v0.4.1 release](https://github.com/pingequalab/esp32-c5-companion/releases/tag/v0.4.1).
The source is pinned to
[`b529da7fcae00802cc6e989720292a28fb4833b4`](https://github.com/pingequalab/esp32-c5-companion/tree/b529da7fcae00802cc6e989720292a28fb4833b4).
The upstream MIT license is included as `LICENSE` without modification.

The release's `SHA256SUMS.txt` declares:

| Release asset | SHA-256 |
| --- | --- |
| `scout-cap-v0.4.1.merged.bin` | `8bd25a5e132ba8b775e30975cc941250419833a9da0414cef9774f98d51882af` |
| `scout-cap-v0.4.1.app.bin` | `2c54a48f4138ff9b6b5d81b6a413674b059b75cfe521e8c635b74d1384e5bf90` |

The application slice begins at `0x10000` and is 1,506,880 bytes. The merged
image is exactly 4,194,304 bytes and is written at offset zero only after an
explicit **First install** and detached-USB confirmation. That installation
clears the Scout's own saved firmware settings. Quartermaster does not infer
a settings-preserving update from a firmware version or migrate the host's
GPIO configuration automatically.

The application's ESP image identifies chip 23 (ESP32-C5), project
`PINGEQUA-scout-cap`, and version `0.4.1`. The flasher checks these identities,
both hashes, the exact flash size, and native USB. ROM identity alone cannot
distinguish Scout from every generic 4 MB C5 board; the user must select the
physical Scout explicitly. Generic Companion board images are not bundled
under this Scout target.

The matching host uses SYNC-2W v4. Legacy Quartermaster Scout USB and FLOW2
images are different firmware families and are not interchangeable with it.
Flashing and readback do not establish that the seated C5 link, GPS, scanner
or wireless hub works; those require the separate setup and acceptance steps.
