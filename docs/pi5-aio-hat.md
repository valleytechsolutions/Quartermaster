# Raspberry Pi 5 AIO HAT and Waveshare displays

This development profile combines the HackerGadgets **Raspberry Pi RTL-SDR / LoRa / GPS / RTC HAT** with either Quartermaster DIY display: the Waveshare 1.44-inch ST7735S at 128×128 or the 1.3-inch ST7789 at 240×240. It is restricted to Raspberry Pi 5 hardware and those two DIY display profiles. CardputerZero, Scout, R36MAX and the existing HG Zero 2 W battery HAT use their existing paths.

**This is not a direct-stack configuration.** Both Waveshare HATs electrically conflict with this AIO HAT. A physically isolated and remapped display connection is required before enabling the profile. The software support and pin map are prepared for testing; simultaneous reception on a real Pi 5 and both physical displays still need acceptance. Selecting a setting cannot change the copper traces on either board.

## Why a normal stacked header does not work

The default Waveshare backlight uses BCM24, which is the AIO LoRa BUSY output. Display DC uses BCM25, which resets the LoRa radio. Four controls also share the LoRa SPI/interrupt pins: BCM19, 20, 21 and 26. Optional GPS and RTC signals can conflict with other buttons. These conflicts follow the [AIO pin table](https://hackergadgets.com/pages/rpi-aio-instruction), [1.44-inch schematic](https://files.waveshare.com/upload/6/6f/1.44inch-LCD-HAT-Schematic.pdf) and [1.3-inch schematic](https://files.waveshare.com/upload/a/a6/1.3inch-LCD-HAT-Schematic.pdf).

The proposed `isolated-waveshare-v1` wiring uses a separate display cable or interposer. The AIO remains connected to its normal Pi header pins. Each display-side signal below must connect to **only** the stated Pi GPIO. In particular, the six remapped signals must have no remaining connection to their original Pi-side GPIO. Adding jumpers while retaining the original connections is not isolation.

| Display-side signal | Original BCM | AIO profile BCM | Pi physical pin |
|---|---:|---:|---:|
| SPI SCLK | 11 | 11 | 23 |
| SPI MOSI | 10 | 10 | 19 |
| SPI CE0 | 8 | 8 | 24 |
| Display DC | 25 | **4** | 7 |
| Display reset | 27 | 27 | 13 |
| Backlight | 24 | **12** | 32 |
| Joystick Up | 6 | 6 | 31 |
| Joystick Down | 19 | **17** | 11 |
| Joystick Left | 5 | 5 | 29 |
| Joystick Right | 26 | **22** | 15 |
| Joystick press | 13 | 13 | 33 |
| K1 / Enter | 21 | **23** | 16 |
| K2 / Escape | 20 | **7** | 26 |
| K3 / Home | 16 | 16 | 36 |

Use the display's documented 3.3 V and ground connections. GPIO signals are 3.3 V. BCM numbers and physical header pin numbers are different. Keep HAT power and ground routing separate from signal remapping. Before power is applied, verify the actual PCB revisions, pin-one orientation, continuity of every connection, and isolation from the six old signal connections. The map is a design for a tested interposer, not instructions to cut traces on an unidentified board.

Set AIO switches **SW1-2, SW1-4, SW1-5 and SW1-6 OFF**. This frees GPIO6, 22, 23 and 16 from PPS, GPS reset/enable and RTC interrupt. Basic GPS position and RTC timekeeping do not require those auxiliary connections. SW1-1 and SW1-3 retain the vendor's backup-power and constellation choices. Confirm switch direction from the PCB markings. SPI0 must have only CE0 enabled so BCM7 is free for Escape.

## Review the setup before changing the Pi

From a source checkout, generate the read-only plan:

```sh
python3 tools/pi_aio_setup.py --display st7735-128
```

Use `st7789-240` for the 1.3-inch display.

The Pi package also installs this planner at `/usr/lib/quartermaster/app/tools/pi_aio_setup.py` and this guide at `/usr/share/doc/quartermaster-pi/pi5-aio-hat.md`. It installs no selected AIO configuration and changes no boot routing.

Optional inputs inspect existing files or copies:

```sh
python3 tools/pi_aio_setup.py --display st7735-128 \
  --model-file /proc/device-tree/model \
  --boot-config /boot/firmware/config.txt \
  --cmdline /boot/firmware/cmdline.txt \
  --gpsd-defaults /etc/default/gpsd
```

The JSON output includes an inactive profile template, proposed declarations, conflicts, unchecked items and fingerprints of the supplied text. It never changes files, starts services, opens GPIO/SPI/UART, installs packages or reboots. It has no `--apply` option. A successfully generated plan is not proof of hardware readiness. Includes, conditional boot sections and extra overlays require manual review; the tool is not a complete Raspberry Pi firmware parser.

Keep copies of the original boot configuration, kernel command line, gpsd configuration, display selection and Quartermaster settings before manual setup. Preserve an offline SD-card recovery path. Do not change the display wiring while the Pi is powered.

The proposed Pi 5 declarations are:

```ini
[pi5]
dtparam=i2c_arm=on
dtoverlay=i2c-rtc,pcf85063a
dtparam=spi=on
dtoverlay=spi0-1cs
dtoverlay=spi1-1cs
dtparam=uart0=on
[all]
```

Merge these into the actual active configuration after reviewing existing declarations. Do not append conflicting chip-select, display, PPS, GPIO or UART overlays. Both SPI buses must use one chip select: `spi0-1cs` releases BCM7, and `spi1-1cs` keeps BCM17/16 free for the controls. The [Raspberry Pi overlay reference](https://github.com/raspberrypi/firmware/blob/master/boot/overlays/README) documents these overlays and their pin parameters. The profile refuses to start if `/dev/spidev0.1`, `/dev/spidev1.1` or `/dev/spidev1.2` is still present.

Remove a `console=serial0,...` or `console=ttyAMA0,...` token from the GPS UART's kernel command line only after confirming the actual UART routing. Preserve all other tokens and the single-line format. Do not disable the internal Wi-Fi or Bluetooth interfaces as part of this setup.

## GPS, aircraft, LoRa and RTC ownership

GPS uses UART0 on GPIO14/15, `/dev/ttyAMA0`, at 9600 baud for the documented HAT. Configure one gpsd service to own that UART. Quartermaster consumes its local GPS reports; it does not need a second serial reader. The plan supplies these defaults for review:

```ini
DEVICES="/dev/ttyAMA0"
GPSD_OPTIONS="-n -s 9600"
USBAUTO="false"
```

Check how the installed gpsd unit consumes its defaults before restarting it. Merge deliberately if another receiver is already configured. Do not leave Minicom, another gpsd instance, serial getty or meshtasticd reading the same UART. Confirm a fresh fix in Hardware and coordinates in a saved recording; detecting the serial device alone is insufficient.

Quartermaster's GPS source can be `Auto` or `gpsd` for this service. A source pinned to a different USB port will keep that saved choice; select `gpsd` deliberately when moving to the AIO receiver. The AIO profile does not rewrite the GPS source or any saved monitor/radio choices.

RTL-SDR needs its own Pi USB host connection through **J2 or J6, never both**. The 40-pin header does not carry SDR USB data. Quartermaster uses the existing RTL-SDR aircraft path. Verify enumeration, permissions and decoder ownership; do not run `rtl_test` while the aircraft decoder owns the receiver. A DVB driver or an unrelated decoder may already own it. Keep bias tee off unless the SDR antenna system specifically requires and accepts DC power.

Native LoRa uses `/dev/spidev1.0`, reset25, busy24 and DIO1/IRQ26. The backend locates the Pi 5 RP1 GPIO controller instead of assuming a fixed gpiochip number. It uses SX1262 DIO2 for the RF switch and a **1.8 V TCXO setting**. This follows the vendor's `DIO3_TCXO_VOLTAGE: true` configuration and the [pinned Meshtastic parser](https://github.com/meshtastic/firmware/blob/14bf6dc6fb5fb83df43c2b66dd7f7c5f031e87e4/src/platform/portduino/PortduinoGlue.cpp#L1204), which resolves that value to 1800 mV. It is a documented configuration, not a measured voltage on every board revision. Keep meshtasticd and other SPI owners stopped while Quartermaster owns the native radio. Use the existing receive-only LoRa wardriving flow; this integration adds no transmission mode. Explicit `tcxo_voltage: null` leaves native LoRa disabled during staged tests.

The kernel RTC overlay handles the PCF85063A at I²C address 0x51. Pi 5 also has an RTC, so identify the device by its driver before reading or setting a hardware clock. Do not assume the HAT is `rtc0`. This profile does not add alarms, wake-up or automatic clock writes.

## Explicit application selection

The initial `/etc/quartermaster/pi-aio.json` template is deliberately inactive:

```json
{
  "selected": false,
  "wiring": "isolated-waveshare-v1",
  "wiring_confirmed": false,
  "switches_off": [2, 4, 5, 6],
  "tcxo_voltage": 1.8
}
```

The two true/false fields must be changed to `true` only after the isolated wiring and switch positions are physically verified, and before launching Quartermaster on that wiring. The profile must be selected together with the matching DIY display. An invalid selected configuration stops initialization instead of falling back to stock GPIO pins. An absent or unselected profile preserves ordinary DIY behavior. CardputerZero does not select this profile.

Once the valid DIY profile is selected, **Settings → Pi AIO status** shows GPS, SDR inventory and receive-only LoRa status, including LoRa packet counts during a recording. The existing **LoRa mesh** setting becomes available on this profile. Wardrive uses the existing mesh recording path. A listed receiver is not evidence of packets received; check its contribution in the recording as well. The AIO entry is hidden on ordinary DIY and CardputerZero configurations.

Do not simply disable this file while leaving the isolated display and AIO attached: the ordinary display driver would use the stock pin map again. For rollback, first stop and save, close the app, shut down and remove power, restore the original hardware arrangement without the AIO, then restore the backed-up boot/display/profile configuration before starting the ordinary display path.

## Pi 5 and combined acceptance

Use a Pi 5 compatible OS/kernel and GPIO libraries. The current DIY image manifest advertises earlier Pi models and its emulated boot checks are not Pi 5 hardware qualification. Neither the image name nor an `RPi.GPIO` import proves which underlying GPIO implementation is installed. The Pi package permits `python3-rpi-lgpio`, and the installed library must support the current RP1 device. The AIO backend also requires the existing spidev/libgpiod dependencies. gpsd must be installed and configured separately for this UART. A future Pi 5 image should be advertised only after real boot/display/receiver checks pass.

Use a suitable Pi 5 supply and check the combined USB power budget for SDR and Wi-Fi. Preserve saved monitor selection, radio settings and network-manager ownership. A tri-band adapter receives only channels enabled by its actual driver, firmware and regulatory state; the AIO profile does not manufacture 6 GHz support.

Validate in this order, with a saved result for each stage:

1. Pi 5 boot, display orientation and every control on each physical display size.
2. GPS through one owner, including loss and recovery of a fix.
3. RTL-SDR aircraft contribution and a completed save.
4. Native LoRa receive contribution after bus/pin ownership is confirmed.
5. Wi-Fi/Bluetooth alongside GPS, SDR and LoRa, followed by a combined saved recording.
6. A long recording, clean shutdown/reopen and accessory removal/recovery.

Automated pin-map, configuration, display and radio tests cover software behavior. They cannot establish electrical isolation, RF reception, power stability or multi-hour reliability on the assembled stack. Keep those acceptance results separate when documenting a supported build.
