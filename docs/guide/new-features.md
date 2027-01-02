# New features, step by step

[Back to the guide](README.md)

This page has short directions for what was added to Quartermaster from December 2026 through January 2027, versions 1.5.0 to 1.5.22. Each part says which device it is for and links to the page with the details. Your version is in **Settings > About**, the last line of **Settings**.

**On a DIY Pi**, the joystick moves and selects, **K2** goes back, and holding **K3** opens the actions that have a letter key on the CardputerZero. See [DIY controls](../diy.md#controls).

- [Get 1.5.22 on CardputerZero](#get-1522-on-cardputerzero)
- [Keep several USB Wi-Fi adapters scanning](#keep-several-usb-wi-fi-adapters-scanning)
- [Set up upload keys from a phone](#set-up-upload-keys-from-a-phone)
- [Use a fitted LoRa cap on Gh0st OS](#use-a-fitted-lora-cap-on-gh0st-os)
- [Stop a wardrive with aircraft reception](#stop-a-wardrive-with-aircraft-reception)
- [Start while USB devices are connecting](#start-while-usb-devices-are-connecting)
- [Use several USB Wi-Fi adapters](#use-several-usb-wi-fi-adapters)
- [Check top-connector USB switching](#check-top-connector-usb-switching)
- [See a long drive as one log](#see-a-long-drive-as-one-log)
- [Update from inside the app](#update-from-inside-the-app)
- [Change between the Scout and LoRa caps](#change-between-the-scout-and-lora-caps)
- [Turn on 6 GHz on a DIY Pi](#turn-on-6-ghz-on-a-diy-pi)
- [Use an RTL-SDR Blog V4L](#use-an-rtl-sdr-blog-v4l)
- [Listen to FM, AM and airband](#listen-to-fm-am-and-airband)
- [Receive aircraft with HackRF or ADSBee](#receive-aircraft-with-hackrf-or-adsbee)
- [Send a LoRa message](#send-a-lora-message)
- [Choose where a log is uploaded](#choose-where-a-log-is-uploaded)
- [See what a drive found](#see-what-a-drive-found)
- [Record without GPS](#record-without-gps)
- [Choose how your radios scan](#choose-how-your-radios-scan)
- [Use your own alert sounds](#use-your-own-alert-sounds)
- [Change the language or turn the screen](#change-the-language-or-turn-the-screen)
- [Get help from Diagnostics](#get-help-from-diagnostics)

## Get 1.5.22 on CardputerZero

From 1.5.17, use [Check for updates](#update-from-inside-the-app). Older versions can check for updates but cannot install them, so update once as shown below. An app update keeps your settings and logs. A DIY Pi is offered a new version in the app only once its release is no longer marked **Pre-release** on GitHub.

Version 1.5.21 corrects an update refusal after the radio service has left its normal private runtime directory. If the installed updater reports **Radio recovery state is redirected**, it cannot install its own correction through that path. Quit Quartermaster normally and use the existing [manual package installation route](install.md) for your platform. Keep the recovery state and its permissions intact.

| Your device | What to do once |
| --- | --- |
| CardputerZero | Open the AppStore, find Quartermaster (share code **WARD**) and update it. On Gh0st OS, open Store, press **R** to refresh, then **7** to update. [All the ways to install](install.md) |
| DIY Pi | Install the 1.5.18 Pi package over the old one, or write the new SD image. Writing an image erases the card, so copy your logs first. [DIY guide](../diy.md) |
| RaspyJack | Update RaspyJack, then open Quartermaster from its menu and accept the update. [RaspyJack steps](raspyjack.md) |

**DIY downloads remain at 1.5.18.** The 1.5.22 CardputerZero update does not publish a new Pi package or image. Use the separate DIY download links above. Never install the DIY package on a CardputerZero, or the CardputerZero package on a Pi.

## Keep several USB Wi-Fi adapters scanning

**CardputerZero, from 1.5.22**

An adapter that stops during a drive comes back by itself and shares the channels again. Until then, the other adapters divide all the channels between them. You can unplug an adapter or plug one in while the wardrive runs; the channels are divided again within about a minute.

Two messages on the wardrive screen help when several adapters stop at once:

- **USB hub keeps dropping devices. Check its power cable.** See [All adapters on a hub stop together](wifi-adapters.md#all-adapters-on-a-hub-stop-together).
- **Too many USB adapters for this port. See Hardware.** See [the USB port limit](wifi-adapters.md#the-usb-port-limit).

## Set up upload keys from a phone

**CardputerZero, from 1.5.21:** open **Settings > Keys > Set up from a phone or PC**. Use the existing network, or choose **Setup Wi-Fi** and confirm the temporary switch. Scan the first QR to join the displayed network, then the second QR to open the page. Save the keys, close setup on the device, and test the services after Internet access returns. See the [complete first-time phone instructions](phone-setup.md), including manual entry and a phone's **No internet** message. Current DIY 1.5.18 downloads use the existing-network method.

## Use a fitted LoRa cap on Gh0st OS

**CardputerZero 1.5.21** corrects a startup refusal when the sandbox hides system ownership but no cap record exists. The app checks that absence before allowing the fitted cap's GPS, LoRa and header power. Existing or uncertain ownership keeps the header paused. Switching between Scout and LoRa remains unavailable inside that sandbox; a remembered selection is not proof that the hardware has switched. See [Switch cap on Gh0st OS](switch-cap.md) and [GPS troubleshooting](troubleshooting.md). Physical verification on Gh0st OS is still pending.

## Stop a wardrive with aircraft reception

**CardputerZero, from 1.5.21**

Press **OK** during a [wardrive](wardrive.md), then press **OK** again to confirm **Stop + save**. Leave the receiver connected until the save finishes.

Quartermaster asks the aircraft receiver to shut down before it waits for Wi-Fi scans to finish. The receiver reads the remaining messages and writes a final recovery checkpoint. If saving is interrupted, Quartermaster can use that checkpoint to recover the last aircraft sightings the next time it starts.

## Start while USB devices are connecting

**CardputerZero, from 1.5.20**

1. If you manually start Wardrive or Recon and see **Waiting for stable radios**, open **Hardware** to check the list.
2. Wait for **Checking…** to clear. If you saw **USB connection changed**, check that the adapters you expect are present, then start the mode again.

If you use **Auto start**, stay on Home and let Quartermaster retry. Pressing a key cancels the pending start for this launch and leaves the saved setting unchanged.

See [Waiting for stable radios](wifi-adapters.md#waiting-for-stable-radios) for what the app checks and why a device can keep a start waiting.

## Use several USB Wi-Fi adapters

**CardputerZero, from 1.5.19**

Shared-channel scanning has up to six places for eligible USB Wi-Fi adapters. Extra eligible adapters wait
as spares. This is a software limit, not a promise that a particular hub or supply can run six radios.

1. Stop the wardrive before changing **Settings > Scanning > Radio assignments**. Leave an adapter on
   **Auto** unless you need a supported band restriction.
2. Start the wardrive and open **Hardware** to check each adapter's status. An adapter must complete an
   initial qualifying scan before joining the shared plan. The built-in Wi-Fi keeps scanning independently
   and remains available for internet access.
3. If the radio helper is at capacity, an Auto adapter can continue ordinary scans when safe fallback is
   available. An adapter with chosen bands keeps waiting instead of broadening its scan. Capacity waits
   do not use up its radio-failure attempts.
4. When a shared place becomes available and cleanup finishes, a spare can join. Frequencies available
   only on that spare may be uncovered until then. Startup, handoff and fallback scans can overlap.

Reconnecting an adapter requires a confirmed new attachment and another qualifying scan. Software tests
cover these transitions; mixed-device USB stability and continuous GPS still need physical acceptance.
[Adapter capacity, spares and limits](wifi-adapters.md#three-or-more-adapters)

## Check top-connector USB switching

**CardputerZero, from 1.5.19**

Open **Settings > Top connector** to see the saved choice and observed route. A USB switch is remembered as
successful only after the controls confirm it. Switching makes up to three attempts in total,
at least five seconds apart, while keeping existing cap ownership and power protections.

Software confirmation does not prove the physical connection works. Check USB devices and GPS after a
hardware change, and follow the existing shutdown and power-off procedure when exchanging accessories.
[Top connector choices, checks and hardware changes](top-connector.md)

## See a long drive as one log

**CardputerZero, DIY Pi and RaspyJack, from 1.5.18**

A long drive is still saved as several files of up to 8 MB, because the upload sites limit file size. **Logs** now shows them as one entry.

1. Stop and save the drive.
2. Open **Logs** and choose the drive. Its report covers every part.
3. **Upload** sends every part, and the entry shows how many each site has.
4. **Delete** removes every part of that drive, after you confirm.

Parts left by a crash, without a performance report, stay separate entries. [How logs are saved](files.md)

## Update from inside the app

**CardputerZero, DIY Pi and RaspyJack, from 1.5.17**

1. Stop and save any wardrive. Connect the device to power. If it is not on your home Wi-Fi yet, open **Settings > Home Wi-Fi**, choose your network and enter its password.
2. Open **Settings > Check for updates**.
3. If a newer version is ready, press **OK**, then choose **Install**.
4. Wait. It can take a few minutes, and a DIY screen can stay dark until the app reopens. Do not switch the device off.
5. Quartermaster reopens and says which version is installed.

**If the power fails during an update:** on a DIY Pi, start it again and it finishes the update by itself. On a CardputerZero, reinstall Quartermaster from the AppStore. [Every update message](install.md)

## Change between the Scout and LoRa caps

**CardputerZero that is already set up for Scout, from 1.5.17**

Never add or remove a cap while the CardputerZero is on. M5Stack says that [caps do not support hot-swapping](https://docs.m5stack.com/en/CardputerZero).

1. Stop and save your wardrive, then quit Quartermaster.
2. Slide the power switch to the left. Wait until the device has fully shut down, not only until the screen goes dark.
3. Change the cap. Fit the antenna before you use the LoRa cap.
4. Switch the device on and open Quartermaster. It opens normally, with the cap paused.
5. Open **Hardware**, go to **Remembered cap**, and press **OK** to open **Switch cap**. If you have never used Switch cap, open it from **Radio > LoRa > Check LoRa cap** or **Settings > Scout Cap > GPIO link** instead.
6. Choose the cap that is fitted, press **OK: Use this cap**, and confirm. The app closes and reopens by itself. The device does not restart again.
7. When **Host now** shows your cap, check it: **R: Check cap** for LoRa, or **Connect C5** for Scout.

With no cap fitted, choose **Continue without cap**. USB radios and a USB GPS work as usual. [Switch cap in detail](switch-cap.md)

## Turn on 6 GHz on a DIY Pi

**DIY Pi and RaspyJack**

You need a USB adapter that supports 6 GHz, such as one with an MT7921AU or MT7925U chip. Linux also keeps every 6 GHz channel off until the Pi knows its country.

1. Set the country you are in. Do one of these:
   - **On a card made with the 1.5.17 image or later:** put the card in a computer, open `quartermaster.txt` on the **bootfs** drive, type your two-letter code after `country=`, for example `country=US`, save it and put the card back.
   - **On any other Pi:** log in and run this with your own code:

     ```sh
     sudo raspi-config nonint do_wifi_country US
     ```
2. Open **Settings > Diagnostics > Wi-Fi availability** and check that 6 GHz channels are enabled for the adapter.

**Settings > Country** inside Quartermaster is a different setting and does not turn on 6 GHz. Some countries do not allow it. [6 GHz checks](six-ghz.md)

## Use an RTL-SDR Blog V4L

**CardputerZero and DIY, from 1.5.17**

The driver is included, so there is nothing to install or select. It does not run on the original Pi Zero W.

1. Plug in the V4L and its antenna.
2. Open **Radio > Stick**. It should name the V4L. Run its check.
3. Open **Radio > Listen**, choose **Presets**, and pick a strong local FM station.

The included driver has not yet been confirmed with a real V4L. If the stick is found but you hear only static, export **Settings > Diagnostics** and report it. [V4L details](rtl-host-tools.md)

## Listen to FM, AM and airband

**CardputerZero and DIY, with an RTL-SDR or HackRF**

1. Stop any wardrive, then open **Radio > Listen**.
2. With more than one receiver plugged in, choose one in **More > Receiver**.
3. Press **P** for **Presets** and pick a band, or use **More > Type a frequency**.
4. Press **OK** to listen. **U** mutes and unmutes the speaker.

On a DIY HAT, hold **K3** for **More**. AM broadcast shows only when your receiver can tune it. HackRF needs its [host tools](hackrf-host-tools.md). [Listen in detail](listen-receivers.md)

## Receive aircraft with HackRF or ADSBee

**CardputerZero and DIY**

An RTL-SDR stick works without any change. For another receiver:

1. Stop any wardrive and plug in the receiver.
2. Open **Settings > Aircraft source** and choose **HackRF** or **ADSBee USB**.
3. Leave **Aircraft (ADS-B)** on **Auto**.
4. Open **Radio > Aircraft** to see them live, or start a wardrive to save them.

HackRF needs its [host tools](hackrf-host-tools.md), and a PortaPack must be in HRF mode. [ADSBee setup](adsbee.md)

## Send a LoRa message

**CardputerZero with the LoRa cap or a supported USB LoRa radio**

Fit the antenna first. Messages are public, and sending is off until you turn it on.

1. Set your country in **Settings > Country**.
2. Outside a wardrive, open **Radio > LoRa > Messaging** and choose a public network.
3. Press **S**. The first time, choose **Turn on** when it asks about LoRa sending.
4. Pick the network, type your message, and press **OK**. The chat shows whether it was sent and whether a relay repeated it.

To choose what the radio listens to, press **L** on the LoRa screen. **All in turn** covers every network in turns. Staying on one network hears all of its traffic. A wardrive never sends a message. [Sending in detail](aircraft-and-lora.md#sending-a-message)

## Choose where a log is uploaded

**CardputerZero and DIY, from 1.5.16**

1. Add your site keys once in **Settings > Keys**.
2. Open **Logs**.
3. On the **All** list, **U** uploads every saved log to all your sites. **T** lets you pick WiGLE, WDGWars or Wardrift for them.
4. To send one log, open it, then use **U** or **T** there.

Aircraft and mesh logs go to WDGWars and Wardrift. To stop automatic uploads, set **Settings > Send logs** to **Only when asked**. [Uploads](uploads.md)

## See what a drive found

**CardputerZero and DIY**

1. Open **Logs** and open a wardrive with **OK**.
2. Press **R** for its **Report**. The left and right arrows change the page.
3. Press **P** for **Performance**, which shows how each radio did.

## Record without GPS

**CardputerZero and DIY, from 1.5.11**

1. Open **Settings > Logging > Record without GPS**.
2. Choose **Summary only**, or **Summary + local rows** to keep each sighting too.
3. Start a wardrive as usual. These recordings are marked **LOCAL** in **Logs**.

They have no positions, so they are never uploaded. [Local recordings](local-recordings.md)

## Choose how your radios scan

**CardputerZero and DIY**

**Auto** shares the channels between your radios and suits most people. To change it, stop the wardrive first.

- **What each radio visits:** **Settings > Scanning > Channel priority**. [The three choices](channel-priority.md)
- **One radio's bands, or turn it off:** **Settings > Scanning > Radio assignments**. [Adapter choices](wifi-adapters.md)
- **Which Bluetooth radio scans:** **Settings > Scanning > Bluetooth radio**.
- **USB monitor mode:** **Settings > Deep scan > USB monitor mode**. It is off by default. [Deep scan](deep-scan.md)

During a drive, **Hardware** shows what each radio is doing.

## Use your own alert sounds

**CardputerZero and DIY**

1. Open **Settings > Keys > Set up from a phone or PC** and open the page it shows on your phone.
2. Under **Alert sounds**, choose an MP3 or WAV file, name it, and press **Add sound**.
3. On the device, open **Settings > Alert me about**, choose a kind of alert, and pick your sound.

[Alerts and tones](alerts.md)

## Change the language or turn the screen

- **Language, all devices:** **Settings > Screen > Language**. [The languages](languages.md)
- **Rotation, Waveshare DIY only:** **Settings > Waveshare DIY > Display rotation**. The joystick turns with the picture. [DIY guide](../diy.md#display-rotation-and-hg-expansion-preview)

## Get help from Diagnostics

1. Stop and save the wardrive, but leave the problem hardware plugged in.
2. Open **Settings > Diagnostics** and use its Export action.
3. Look through the file, then attach it to a [GitHub issue](https://github.com/valleytechsolutions/Quartermaster/issues). Add your device, the adapter or receiver model, and what you expected.

[Troubleshooting](troubleshooting.md) covers the common problems first.
