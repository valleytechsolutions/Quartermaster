# Source of the one-stream mt7921u driver

The driver is `drivers/net/wireless/mediatek/mt76/mt7921/usb.c` from Linux, with `mt7921u-one-stream.patch`. Linux
offers it under the BSD and GPL version 2 licenses; the file itself carries the ISC license.

What the patch changes:

- It leaves out a second receive request that the driver never uses. Each adapter then needs one USB channel instead
  of two.
- It stops work that is still waiting when an adapter is unplugged, so nothing runs for an adapter that is gone.
- It names the build, so Quartermaster can tell which driver is running.

Build it with the `mt76` folder of exactly the kernel it is for. The kernel's headers package does not contain those
files, and a build against another version's files may load and then fail.

1. Install the kernel's headers package, `gcc` and `make`.
2. Copy `drivers/net/wireless/mediatek/mt76` from that kernel's source and apply the patch.
3. In `mt76/mt7921`, replace the Makefile with two lines: `obj-m := mt7921u.o` and `mt7921u-y := usb.o`.
4. Run `make -C /lib/modules/$(uname -r)/build M=$PWD modules` in that folder.
