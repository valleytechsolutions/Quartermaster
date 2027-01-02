# Spoken alert

`yes-oh-my-god.wav` is an original formant synthesis of the words “Yes! Oh my God!” using the standard `en-us` voice from [eSpeak NG 1.52.0](https://github.com/espeak-ng/espeak-ng/tree/1.52.0). It ships under Quartermaster’s GPL-3.0-only license. The speech engine is used offline to create the asset.

To reproduce it with the eSpeak NG C API, initialize synchronous output, choose `en-us` and set the rate to 162, pitch to 64 and pitch range to 69. Synthesize the text above as UTF-8 with `espeakCHARS_UTF8`. The result is mono 22,050 Hz PCM. Keep 220 samples before the first sample and 660 after the last sample with an absolute value above 95. Scale the signed 16-bit samples to a peak of 30,000, rounding to the nearest integer.

## Rangers recording

`rangers.wav` is a format conversion of a supplied recording to mono 22,050 Hz signed 16-bit PCM. The complete clip and its existing artist metadata are retained. The original-synthesis and GPL statement above applies only to `yes-oh-my-god.wav`; no new recording authorship or license is asserted for Rangers.
