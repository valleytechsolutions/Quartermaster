# Install and update

[Back to the guide](README.md)

This page is for the CardputerZero. The DIY version for a Raspberry Pi is installed in another way: see [On a DIY Raspberry Pi](#on-a-diy-raspberry-pi) at the end of this page.

## From the CardputerZero AppStore (easiest)

1. Open the **AppStore** app on the Cardputer.
2. Search for **Quartermaster**, or enter the share code **WARD**.
3. Install it.

To update later, you have two choices:

- **Inside Quartermaster, from 1.5.17:** open **Settings > Check for updates**, press **OK**, then choose **Install**. The app reopens by itself. [All the steps](#install-after-confirmation)
- **In the AppStore:** open it again. It lists the apps that have a newer version. Press **7** to update them. Versions before 1.5.17 need this once.

**"Not found" (404) right after a new release.** This has been seen on a CardputerZero when a new version had just come out. Wait a few minutes and try again. (This is the AppStore, not Quartermaster. Quartermaster's own update check says "Could not check. Try again later." when it gets no proper answer.)

## With one command (newest version first)

New versions reach GitHub first and the AppStore after a review. To get the newest one now, open a terminal on the Cardputer, or connect to it over SSH (a way to type commands on it from another computer), and paste:

```sh
wget -qO /tmp/quartermaster.deb https://github.com/valleytechsolutions/Quartermaster/releases/latest/download/quartermaster.deb && sudo apt install -y /tmp/quartermaster.deb
```

The same command also updates Quartermaster.

### Use apt, not dpkg

Quartermaster needs a few other packages, for example `rtl-sdr` for aircraft and `usb-modeswitch` for some Wi-Fi adapters. `sudo apt install -y /tmp/quartermaster.deb` fetches those for you. The older command `sudo dpkg -i` does not, so parts of Quartermaster may not work. If you already used `dpkg -i`, run `sudo apt install -f` to fetch what is missing.

## After the first install: restart once

Restart the Cardputer once after the first install. The install gives your user new permissions (for the RTL-SDR stick, the Cap LoRa-1262, Bluetooth, the speaker and the radio helper). They only apply after a restart. Until then you may see messages such as "No permission yet. Restart the Cardputer once."

Then open **Quartermaster** from the launcher.

## What the 1.5.21 update preserves

Use the package for your platform. An ordinary package upgrade retains saved settings, recordings and upload credentials, including your Channel priority and Monitor selection. It does not flash nodes, migrate Scout firmware or change the host's Wi-Fi country. Scout's experimental Companion migration remains a separate CardputerZero-only procedure.

If a tri-band adapter is detected but 6 GHz is unavailable, open Hardware or Performance and follow the [6 GHz availability guide](six-ghz.md). Linux driver and country restrictions are separate from Quartermaster's Country setting. Updating the application does not itself make disabled channels usable.

## Checking for updates

**Settings > Check for updates** asks the AppStore and GitHub if there is a newer version. Checking downloads release information only. When the installed app can verify a matching stable GitHub package and its SHA256 digest, the screen offers **OK Install**. Otherwise it keeps the check result or explains why in-app installation is unavailable.

Earlier versions only check and direct you to the AppStore or a package download. Those versions need one ordinary package update before they gain the install action. Source checkouts and the R36MAX build do not offer this installer.

### Install after confirmation

1. Stop the wardrive, Recon, node mode, flashing and any active radio tool. Finish saving any current log.
2. Open **Settings > Check for updates**. When the screen says the version is verified and ready, press **OK**, then choose **Install** in the confirmation. Checking alone never installs anything.
3. Keep power connected. This can take a few minutes, and the screen of a DIY Pi can stay dark until the app reopens. Quartermaster closes its connections and GPS worker before downloading and installing the selected app package. The verified installed app then reopens with the same display selection.

The Cardputer uses `quartermaster_<version>_all.deb` from the matching stable `v<version>` release. A DIY Pi uses `quartermaster-pi_<version>_all.deb` from `pi-v<version>`. Drafts, pre-releases, a missing authoritative SHA256 digest, a package for another platform, and a same-version install or downgrade are refused. The helper rechecks the release and downloaded bytes after confirmation.

This updates the application package. It does not fetch an OS image, upgrade the kernel or drivers, install missing dependency packages, flash a node, or change a cap profile. Saved settings, Monitor and GPS choices, logs, credentials and the DIY display configuration are retained. Updating Quartermaster does not prove or enable DIY 6 GHz hardware support; use the separate [6 GHz availability checks](six-ghz.md).

An active cap runtime owner or remembered startup cap must remain compatible with the incoming package's exact owner code and overlays. This check also applies after a reboot before the remembered cap has been restored. A mismatch stops before installation and asks for a separate cap/runtime migration review. The updater preserves the saved cap choice and does not clear that owner, change pins or request a reboot.

### If installation is refused or interrupted

- **No permission to install updates:** on the Cardputer, the login account uses its existing passwordless administrator permission. The Pi package gives the DIY image account, `_quartermaster`, and members of the `quartermaster-radio` group permission to run the fixed Pi updater command for a numeric release version. The package adds regular login users to that group. It adds no shell or general Python permission. Other restricted accounts use the manual package route or the AppStore. The package retains administrator edits to its narrow policy file.
- **Required packages missing or too old:** install the named prerequisites through the system package manager, then check again. The updater does not perform an automatic dependency repair or a system upgrade.
- **Recording, node work, a radio owner or an unfinished cap operation:** finish that operation through its normal screen or owner first. The updater does not stop a recording to make room for an install.
- **Radio recovery state is redirected:** older updaters can refuse the radio helper's normal systemd private-directory layout even after radio activity has stopped. Finish and save any recording, close radio activity, then use **Quit** to close Quartermaster cleanly. Use the [CardputerZero manual installation route](#with-one-command-newest-version-first), or the [DIY package instructions](../diy.md#assemble-and-install-manually) for a Pi. An ordinary package update preserves recordings and settings. The installed older helper runs before the incoming correction can be downloaded, so repeating its Install action cannot apply that correction. Do not delete the recovery journal, replace its link or loosen permissions to get past the refusal; a nonempty recovery journal still needs its normal owner to finish cleanup.
- **Download, digest or preflight refusal:** when the existing package is still configured, Quartermaster reopens and shows the reason.
- **Update outcome unknown or installation incomplete:** do not press Install repeatedly. The updater retains `/var/lib/quartermaster-app-update/journal.json` and the verified archive under `/var/cache/quartermaster-update/`. If safe restart cannot be verified, it returns to the launcher or leaves the DIY service stopped; the error is available in the launching terminal or service log. **On a DIY Pi, restart the Pi.** Before the app opens, it finishes installing the same verified archive, trying at most three starts. If that fails, install the Pi package by hand. **On the Cardputer, reinstall Quartermaster from the AppStore.** The updater does not roll back to the earlier version.

When no installable package is verified, the check can still show these earlier check messages:

| Message | What it means |
| --- | --- |
| "X is ready. Open the AppStore and press 7 to update it." | The AppStore has a newer version. |
| "X is ready. Open the Store, press R to refresh, then 7 to update." | The same on Gh0st OS. Its Store lists a new version only after a refresh. |
| "X is on GitHub. It reaches the AppStore after review." | Only GitHub has it so far. Use the one command above, or wait. |
| "You have the latest version (X)." | Nothing to do. |
| "Could not check. Join Wi-Fi in Settings > Home Wi-Fi." | The Cardputer is not online. |
| "Could not check. Try again later." | A site did not answer properly. |

Press **OK** to check again when no install action is offered. On the Cardputer, **R** checks again while an install action is shown.

**Gh0st OS catalog versions.** [Gh0st OS 0.6.0 and newer](https://github.com/therezor/CardPuterZeroOS/releases/tag/v0.6.0) read M5's stock catalog directly. After the WARD update reaches that catalog, open Store and press **R** to refresh, then **7** to update. Older Gh0st versions use a separate signed catalog and can lag behind; a retired package link needs a maintainer catalog refresh. The CardputerZero package in the GitHub **Latest** release remains an alternative download. Catalog availability does not by itself verify a physical installation or every OS permission.

When a newer Quartermaster is installed while the old one is still open, for example frozen in the background on Gh0st OS or running on a Pi while you install the new package, it saves your work and starts the new version by itself, and says "Updated from X to Y." During a wardrive, Recon, a flash or node mode it waits: it says "Quartermaster X is installed. It starts when you stop." and restarts once you stop.

## Removing Quartermaster

```sh
sudo apt remove quartermaster
```

Your logs and settings stay where they are. See [Files and logs](files.md).

## On a DIY Raspberry Pi

The AppStore and the one command above are only for the CardputerZero. The command always fetches the CardputerZero package from the release with GitHub's **Latest** badge, so do not run it on a Pi.

The DIY version comes from the Raspberry Pi releases on GitHub. Their tags start with `pi-v` and their names end in "for Raspberry Pi". They never have the **Latest** badge. A new Pi release is marked **Pre-release** until it has been tested. The release [Quartermaster 1.5.18 DIY for Raspberry Pi](https://github.com/valleytechsolutions/Quartermaster/releases/tag/pi-v1.5.18) lists the available downloads. The app package can appear before the image pair; use image files only after both builds and boot checks have passed and the assets are published. If images are pending, follow the release notes for the last published pair and update its app package. The release assets are:

- a ready SD card image for each HAT: `quartermaster-pi-1.5.18-waveshare-1.44inch-lcd-hat.img.xz` and `quartermaster-pi-1.5.18-waveshare-1.3inch-lcd-hat.img.xz`,
- `quartermaster.rpi-imager-manifest`, a small file that opens Raspberry Pi Imager with both images in its list,
- the Pi package `quartermaster-pi_1.5.18_all.deb` and its checksums, for a card you already use.

### Flash a ready image (easiest)

Flash the image for your HAT with Raspberry Pi Imager. In Imager's list, choose "Quartermaster 1.5.18 for the Waveshare 1.44inch LCD HAT (128×128)" or "Quartermaster 1.5.18 for the Waveshare 1.3inch LCD HAT (240×240)". The [DIY guide](../diy.md#easiest-way-flash-a-ready-image) has every step.

- The Pi starts Quartermaster by itself. The first start takes a few minutes, and the Pi may restart once. You do not need to restart it yourself.
- The image logs in as user `pi` with password `pi`, and SSH is on. From a computer on the same network, type `ssh pi@quartermaster.local`. A user set in Raspberry Pi Imager replaces this login.
- Change the password right away. Log in, type `passwd` and follow the prompts.

### Install the Pi package on a card you already use

Follow [Assemble and install manually](../diy.md#assemble-and-install-manually) in the DIY guide. It ends with one restart, which also gives your user the new permissions. Until then you may see messages such as "No permission yet. Restart the Pi once."

### Checking for updates on a Pi

**Settings > Check for updates** asks GitHub for a newer stable Pi release. A verified matching package offers **OK Install**, using the same [confirmation and preservation checks](#install-after-confirmation) described above. The 128×128 and 240×240 HAT layouts both provide this action. The existing HAT selection, AIO profile and a linked RaspyJack display connection are carried through the app restart.

Without an installable package, you can see one of these:

| Message | What it means |
| --- | --- |
| "X is ready. Install the Pi package from GitHub." | A newer Pi release is out. |
| "Your Pi version (X) is up to date." | Nothing to do. |
| "Could not check. Join Wi-Fi in Settings > Home Wi-Fi." | The Pi is not online. |
| "Could not find a Raspberry Pi release with an installer." | GitHub did not give a Pi release with its package. Try again later. |

Press **OK** on a check result to check again, or on a verified release to open the install confirmation.

To update, install the new Pi package, or flash the newest image. **Updating** and **Flashing the newest image** under [Good to know](../diy.md#good-to-know) in the DIY guide show both ways. Flashing erases the card, and your settings and upload keys go with it. Before you flash, copy the `logs`, `recon` and `aircraft` folders to your computer, as the DIY guide shows.

To see which version runs on your Pi, open **About**. It is the last setting: open **Settings**, move the joystick up once to go round to it, and press **OK**.

| Waveshare 1.44inch LCD HAT | Waveshare 1.3inch LCD HAT |
| --- | --- |
| <img src="../screens/diy/128/about.png" width="256" alt="The About screen on the 1.44inch HAT, with the version and the words Raspberry Pi DIY"> | <img src="../screens/diy/240/about.png" width="240" alt="The About screen on the 1.3inch HAT, with the version and the words Raspberry Pi DIY"> |

### Removing the DIY version

```sh
sudo apt remove quartermaster-pi
```

Your logs and settings stay where they are. See [Files and logs](files.md#on-a-diy-raspberry-pi).
