# RTL-SDR host tools for V4 and V4L

[Back to the guide](README.md)

**On the CardputerZero and most DIY Pis there is nothing to install for a V4L.** Plug it in with its antenna, open
**Radio > Stick** and run its check, then try a strong local FM station in **Radio > Listen > Presets**. See
[the short steps](new-features.md#use-an-rtl-sdr-blog-v4l). The rest of this page explains why, and covers other hosts.

The RTL-SDR Blog V4L needs a library that understands its R828S tuner and RF input
switching. An older library can open the receiver and deliver samples without
receiving the intended signal correctly. V4 support alone is not V4L support.
The manufacturer recommends updated Osmocom drivers for the V4L; see the
[V4L guide](https://www.rtl-sdr.com/V4l/) and the
[upstream V4L change](https://github.com/osmocom/rtl-sdr/commit/0204c9cfb1c5ff7bd64f466ce5b8fe53b40a636a).

Quartermaster carries a matched **Osmocom 2.0.3** runtime for the V4L. While USB
identifies a connected Blog V4L, Stick, Listen, RTL aircraft reception and Spectrum
use it automatically. There is nothing to install or select, and other apps keep
their own tools. With any other receiver, including the V4, Quartermaster keeps
using the distribution's `rtl-sdr` tools.

The packaged runtime covers 64-bit ARM, 32-bit ARMv7 and x86-64 Linux with glibc
2.34 or newer. The original Raspberry Pi Zero W has an ARMv6 processor, so it keeps
the distribution's tools. If the packaged files are damaged, Quartermaster also
returns to those tools and still asks for a confirmed V4L driver before it plays.
Reception on a physical V4L has not been confirmed yet.

**Radio >
Stick** and **Radio > Listen** check the known model's announcement from their own
running tool. A successful Stick check does not certify a different `rtl_fm` found
elsewhere on the system.

The rest of this page is optional. It builds a separate matched runtime from the
same source, for a host the packaged one does not cover or for a V4 whose
distribution tools are too old. A working setup can retain its existing tools. There is no driver purge, firmware flash, global
library change, udev-rule change, background service or automatic installation.

## Prepare a native Linux build

Build on the architecture and distribution where the runtime will run. A build
made for an x86 computer is not an arm64 CardputerZero build. Start with an official
[source checkout at the reviewed commit](https://github.com/osmocom/rtl-sdr/tree/797f8143266d983c56d8f35d2d442527529dd8a5):

```text
797f8143266d983c56d8f35d2d442527529dd8a5
```

The source may be copied from another computer. The builder does not download
anything and refuses a different commit or a modified checkout. It builds an
archive of that commit in a temporary directory, so ignored files in an existing
checkout cannot affect the build.

Review build dependencies before installing them:

```sh
sudo apt-get -s install --no-remove build-essential cmake pkg-config libusb-1.0-0-dev binutils python3 git
```

If the proposed changes are suitable, install those same dependencies without
`-s`. A receiver does not need to be attached. From the Quartermaster source
directory, run the staging build as an ordinary user:

```sh
python3 tools/build_rtl_runtime.py \
  --source "$HOME/src/rtl-sdr" \
  --out "$HOME/rtl-runtime-2.0.3" \
  --jobs 2
```

The output directory must not exist. A failed build is not ready to install; keep
its output for inspection and use a new output directory after correcting the
problem. Successful output contains:

- `stage/opt/quartermaster-rtl/2.0.3`: the matched tools, library, license and runtime manifest.
- `validation.json`: tool and library hashes, source commit and offline checks.
- `rtl-sdr-2.0.3-source.tar`: the exact corresponding upstream source. Retain it
  with the runtime if distributing the binaries under their upstream license.

The builder verifies `rtl_test`, `rtl_fm`, `rtl_adsb` and `rtl_power` against the
library in that same directory. The private ELF **RPATH** is `$ORIGIN/../lib`.
It rejects a missing library or a different resolved library and checks both
model announcements in the compiled library. Its `-h` checks return before USB
enumeration in the reviewed source; they do not tune or open a receiver. These
checks prove the staged dependencies and command interfaces, not RF reception.
The native Linux build and these offline checks have been exercised. They do not
establish reception on an attached V4L, validate a binary for another architecture,
or substitute for the target-device checks below.

## Optional installation

Stop and save recordings and close SDR applications before changing command
selection. Set the paths to the successful build, then copy only its versioned
directory. This block refuses an existing destination, including a dangling link:

```sh
(
  set -e
  staged="$HOME/rtl-runtime-2.0.3/stage/opt/quartermaster-rtl/2.0.3"
  prefix=/opt/quartermaster-rtl/2.0.3
  python3 tools/build_rtl_runtime.py --verify "$staged"
  sudo test ! -e "$prefix"
  sudo test ! -L "$prefix"
  sudo install -d -m 0755 /opt/quartermaster-rtl
  sudo cp -a -- "$staged" "$prefix"
  sudo chown -R root:root "$prefix"
  python3 tools/build_rtl_runtime.py --verify "$prefix"
)
```

This leaves the system `rtl-sdr` package installed. There is no `ldconfig`,
`LD_LIBRARY_PATH`, `/usr/local/bin` link or replacement of `/usr/bin` programs.
The runtime's existing distro USB access rules still apply. Keep the source
archive and validation report; the app does not need either on its scan path.

## Select it for Quartermaster only

The runtime is opt-in. For one CardputerZero launch, with the regular app closed:

```sh
env QUARTERMASTER_RTL_PREFIX=/opt/quartermaster-rtl/2.0.3 /usr/share/APPLaunch/bin/quartermaster
```

For DIY, use its normal executable and display profile through
`/usr/bin/quartermaster`. The same variable selects the complete matched runtime
for Stick, Listen, RTL aircraft reception and RTL Spectrum. An invalid or
incomplete configured runtime must be corrected; it is not permission to quietly
fall back to a different library. HackRF and ADSBee are separate receiver paths.

Keep `runtime.json` with the version directory. It records the reviewed source
commit, version, private library path and hashes of the four tools and library.
Quartermaster checks those files against the receipt before using the runtime.
It caches successful verification while their metadata remains unchanged, so
routine hardware-status refreshes do not repeatedly hash the binaries. Changing
a member invalidates that cached result. Do not edit the receipt to approve a
replacement tool or library; rebuild and verify the matched runtime instead.

The builder and app reject nonempty `LD_LIBRARY_PATH`, `LD_PRELOAD` or `LD_AUDIT`
overrides for this explicitly selected runtime. Such overrides could select or
inject a different library. Remove them from this app's launch environment before
retrying, rather than altering another application's environment. The staging
builder also refuses an inherited `DESTDIR`; it sets its own staging location.
These receipt checks detect incomplete or mixed installations. They are not a
digital signature or proof of radio reception.

For persistent use, put the variable in **Quartermaster's launch environment**
while preserving the launcher arguments, display profile and user data location.
Setting it in an SSH shell does not alter an already running app or desktop
launcher. To return to the previous tools, close the app and reopen it without
this variable entirely; setting it to an empty string is an invalid explicit
selection, not a return to defaults. Saved radio settings, Monitor choice, channel sharing and GPS
settings are unaffected by runtime selection.

## Rebuild the packaged runtimes

Maintainers can reproduce the packaged files on Debian 13 with `cmake`,
`pkg-config`, the ARM cross-compilers and `qemu-user`. Extract the Debian 12
`libusb-1.0-0`, `libusb-1.0-0-dev` and `libudev1` packages for each architecture
into `sysroots/arm64`, `sysroots/armhf` and `sysroots/amd64`, then run:

```sh
python3 tools/build_rtl_runtime_assets.py --sysroots sysroots
```

The upstream source, its license and the file hashes are kept beside the binaries
in `quartermaster/assets/sdr/rtl-runtime`.

## Reception acceptance

With recording stopped, choose the intended receiver in **Radio > Stick** and
run its check. The selected V4 or V4L must identify the matching model, and the
check must report usable samples. In **Radio > Listen**, use **Presets > FM radio**
for broadcast wide FM, with the correct station frequency. The ordinary FM mode
is narrow FM. Use AM only within the app's advertised frequency range; selecting
AM does not add low-frequency capability to every receiver.

Verify mute, stop and reopen behavior. Then check the normal RTL aircraft path
and, if used, Spectrum with the same receiver. Confirm a short saved wardrive
still collects Wi-Fi and Bluetooth with GPS working. A physical V4L reception
test and an extended shared-USB drive remain separate from the offline build
checks. Keep the previous runtime available until those pass on the target host.
