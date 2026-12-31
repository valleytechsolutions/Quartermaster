# Listen with RTL-SDR or HackRF

[Back to the guide](README.md)

**Radio > Listen** receives one selected frequency through the speaker. Choose
**FM radio** for broadcast wide FM, **AM** for airband or AM broadcast, or narrow
FM for a compatible voice channel. This is separate from the aircraft ADS-B
decoder: changing a Listen receiver does not change the saved Aircraft source.

![AM broadcast controls with a simulated HackRF Pro](../screens/listen-receivers/cardputer-am.png)

The pictures use simulated receiver data and do not show physical reception.

## Choose a receiver

1. Save and stop any wardrive, Recon or Fox hunt, then open **Radio > Listen**.
2. Open **More > Receiver**. With exactly one receiver attached, **Only connected
   receiver** uses it. With several attached, select the intended receiver.
3. Open **Presets**, choose a band, then press **Listen**. Use **More > Type a
   frequency** to enter MHz directly, such as `0.999` for 999 kHz.
4. **More** also contains mode, step, gain, volume, mute and local recording.
   Stop Listen before changing its receiver or HF input.
5. Leave Listen to release the receiver. Starting collection takes priority and
   stops Listen. GPS and the Wi-Fi channel plan are not changed by this selection.

A saved receiver that is unplugged stays selected and is reported as missing.
Quartermaster does not silently replace it with another receiver. Multiple
RTL-SDR sticks need distinguishable serials; an ambiguous selector is rejected.

## AM broadcast and airband

Airband uses AM at VHF frequencies. Ordinary AM broadcast is below the tuning
range of many RTL-SDR sticks. Quartermaster only offers the AM broadcast preset
when the identified receiver and selected input cover it.

| Receiver | AM broadcast input | Airband and broadcast FM |
| --- | --- | --- |
| RTL-SDR Blog V4 or V4L | Normal tuner, with the matching model's driver confirmed | Normal tuner |
| RTL-SDR Blog V3 | Select **More > HF reception > Blog V3 direct sampling**; Q branch below 24 MHz | Normal tuner |
| An ordinary tuner-only RTL-SDR | Not assumed available; no generic HF preset | Within the identified tuner's supported range |
| HackRF Pro | Normal receive input, within the supported range | Normal receive input |
| HackRF One | Only the part of AM broadcast at or above 1 MHz | Normal receive input |

The V4/V4L path starts at 500 kHz. V3 direct sampling requires host tools with the
Q-branch option; it is never enabled merely because a generic RTL-SDR is attached.
The V4L retains the V4's built-in HF upconverter; its different tuner and filtering
still require a compatible driver. See the manufacturer's
[V4L description](https://www.rtl-sdr.com/rtl-sdr-blog-v4l-lite-now-available-for-purchase/) and the
[RTL-SDR host tools guide](rtl-host-tools.md) for matched driver selection. An
external upconverter is not automatically identified or compensated for.

The HackRF ranges follow the manufacturer's [One specification](https://hackrf.readthedocs.io/en/latest/hackrf_one.html)
and [Pro specification](https://greatscottgadgets.com/hackrf/pro/). Quartermaster also
reserves space for its receive-frequency offset at the upper end of the range.

AM presets use 10 kHz steps for US, Canada and Mexico and 9 kHz elsewhere. These
presets are tuning aids, not a complete station database. A suitable antenna,
usable reception conditions and receiver support still determine what is heard.

## HackRF Listen implementation

HackRF Listen uses compatible `hackrf_transfer` host tools and Quartermaster's
packaged receive-only demodulator. The package includes verified helpers for
32-bit ARMv7, ARM64 and x86-64 Linux. The handheld never downloads or compiles a
helper on demand. A missing, modified or incompatible helper produces an error.

The receiver sends signed 8-bit IQ at 8 MS/s to a fixed-buffer native process.
Channel filtering and demodulation happen there, before the existing bounded
audio pipeline receives mono PCM. AM, narrow FM and wide FM use 12, 16 and 32 kHz
audio respectively. Wide FM uses the configured country's 50 or 75 microsecond
de-emphasis. The RF amplifier and antenna-port power remain off. Gain changes
adjust LNA and VGA stages only.

Listen, Spectrum and HackRF aircraft reception share receiver ownership. Stop
the current use before selecting another. The existing aircraft IQ profile and
saved Aircraft source remain unchanged. See the
[HackRF host tools guide](hackrf-host-tools.md) for Pro-compatible tools.

## Validation status

HackRF USB aircraft reception and FM listening are supported features. On the
tested CardputerZero/HackRF Pro setup, 100.3 MHz produced clear station audio at
normal speed; mute/unmute and the return to wardriving with Bluetooth and LC29H
GPS also passed. The interface uses ordinary receiver names rather than an
experimental label.

AM broadcast and airband processing remain available within the receiver's
frequency limits. A physical AM check still needs a known station or signal,
its frequency and AM mode confirmed. General scanning does not establish AM
audio acceptance. RTL-SDR models, receiver unplug/replug, other hosts and
sustained audio load retain their separate checks. RTL-SDR tuning failures are
reported instead of playing samples from a rejected tune. Synthetic IQ tests
and emulated ARM checks cover software behavior, not physical RF reception.

Listen recordings are local WAV files and are never included in wardrive uploads.
Quartermaster's existing listening notice applies.

## Building the packaged helper

From a Linux development environment with the ARM cross-compilers, corresponding
libc development packages and `qemu-user` installed:

```sh
python3 tools/build_receive_demod_assets.py
python3 -m pytest tests/test_receive_demod_assets.py tests/test_receive_demod_signal.py
```

The builder checks the native and emulated helpers, records their source and
binary hashes, and rejects symbols requiring glibc newer than Debian 12. Rebuild
all three targets after changing the C source. Package construction validates
the manifest and every target before including executable helpers.
