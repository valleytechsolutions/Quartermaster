# Quartermaster ALFA driver

An optional `mt7921u` driver for the CardputerZero and other Raspberry Pi boards whose USB goes through the built-in
controller, such as the Zero 2 W. It lets more MT7921AU adapters, such as the ALFA AWUS036AXML and AWUS036AXM, work at
the same time.

The USB controller has 8 channels. The driver that comes with Linux keeps two of them for each of these adapters, so a
fourth adapter, or three with an RTL-SDR and one more adapter, can stop all of them. This driver keeps one.

- It is used only with the kernels it was built for, or ones with exactly the same driver interface. Any other kernel
  keeps its own driver, and Quartermaster shows **USB port is full** when the adapters need more than the port has.
- It is checked again whenever a kernel is installed.
- Removing the package brings the original driver back at the next restart. The original file is never changed.

Install, then restart:

```sh
sudo apt install ./quartermaster-alfa-driver_*_arm64.deb
sudo reboot
```

To go back: `sudo apt remove quartermaster-alfa-driver`, then restart.

Use a powered USB hub with a supply and cable made for the current of all the adapters together.
