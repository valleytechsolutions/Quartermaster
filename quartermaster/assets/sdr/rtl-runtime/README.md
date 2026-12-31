# Packaged RTL-SDR runtime

Matched `rtl_test`, `rtl_fm`, `rtl_adsb`, `rtl_power` and `librtlsdr` from Osmocom
**rtl-sdr 2.0.3**, commit `797f8143266d983c56d8f35d2d442527529dd8a5`, for 32-bit
ARMv7, ARM64 and x86-64 Linux with glibc 2.34 or newer. Quartermaster uses them
only while an RTL-SDR Blog V4L is connected. They replace no system file.

These programs are licensed under the GNU GPL, version 2 or later; see `COPYING`.
`rtl-sdr-2.0.3-source.tar.xz` is their complete, unmodified corresponding source.
Each `runtime.json` lists the file hashes, compiler and required libc.

Rebuild with `tools/build_rtl_runtime_assets.py`, as described in
`docs/guide/rtl-host-tools.md`. The build checks linkage and offline help on every
ABI, with ARM programs emulated. It does not establish radio reception.
