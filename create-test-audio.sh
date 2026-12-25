#!/bin/bash
# Create a 10-minute stereo PCM WAV fixture with a 440 Hz tone.
set -euo pipefail

if (( $# > 1 )); then
  printf 'Usage: %s [output.wav]\n' "$0" >&2
  exit 2
fi

exec python3 - "${1-test-audio.wav}" <<'PY'
import math
import struct
import sys
import wave

output = sys.argv[1]
sample_rate = 44100
duration = 600
frequency = 440
amplitude = 32767 / math.sqrt(2)

one_second = bytearray()
for frame in range(sample_rate):
    sample = round(amplitude * math.sin(math.tau * frequency * frame / sample_rate))
    one_second.extend(struct.pack("<hh", sample, -sample))

with open(output, "xb") as raw, wave.open(raw, "wb") as wav:
    wav.setparams((2, 2, sample_rate, sample_rate * duration, "NONE", "not compressed"))
    for _ in range(duration):
        wav.writeframesraw(one_second)

print(f"Created {output}: {duration}s, {sample_rate} Hz, 16-bit stereo PCM")
PY
