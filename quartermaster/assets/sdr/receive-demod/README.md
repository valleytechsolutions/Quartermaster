# Packaged receive demodulator

These Linux executables are built from `quartermaster/sdr/native/receive_demod.c`
under Quartermaster's GPL-3.0-only license. The adjacent manifest identifies the
normalized source hash, binary hashes, compiler flags and self-test results.

Rebuild with `python3 tools/build_receive_demod_assets.py` in the repository root.
The build requires the listed ARM cross-compilers and `qemu-user`; it checks all
three targets before writing the manifest. Packaged helpers require glibc 2.35
or newer and are intended for the supported Debian 12+ hosts. They do not open
USB, transmit, access the network or write files: stdin is signed IQ and stdout
is mono signed 16-bit PCM. Hardware acceptance remains separate from self-tests.
