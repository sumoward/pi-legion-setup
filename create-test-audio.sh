#!/bin/bash
# Create a 10-minute WAV test file with known content

SAMPLE_RATE=44100
DURATION_SEC=600
FREQUENCY=440

# Calculate total samples
TOTAL_SAMPLES=$(($SAMPLE_RATE * $DURATION_SEC))

echo "Creating 10-minute WAV file ($DURATION_SEC seconds)..."

# Generate WAV header and simple tone using Python if available
if command -v python3 &>/dev/null; then
  python3 << 'PYEOF'
import struct
import math

SAMPLE_RATE = 44100
DURATION_SEC = 600
FREQUENCY = 440

# WAV parameters
channels = 2
bits_per_sample = 16
bytes_per_sample = bits_per_sample // 8
block_align = channels * bytes_per_sample
byte_rate = SAMPLE_RATE * block_align

# Calculate number of frames (samples per channel pair)
num_frames = int(DURATION_SEC * SAMPLE_RATE)

# Generate WAV file header
def create_wav_header(num_frames):
    wav_data = bytearray()
    
    # RIFF header
    wav_data.extend(b'RIFF')
    wav_data.extend(struct.pack('<I', 36 + num_frames * block_align * bytes_per_sample))
    wav_data.extend(b'WAVE')
    wav_data.extend(b'fmt ')
    wav_data.extend(struct.pack('<I', 16))  # format chunk size
    wav_data.extend(struct.pack('<H', 1))   # PCM format
    wav_data.extend(struct.pack('<H', channels))
    wav_data.extend(struct.pack('<I', SAMPLE_RATE))
    wav_data.extend(struct.pack('<I', byte_rate))
    wav_data.extend(struct.pack('<H', block_align))
    wav_data.extend(struct.pack('<H', bytes_per_sample * 8))  # bit depth
    wav_data.extend(b'data')
    wav_data.extend(struct.pack('<I', num_frames * block_align * bytes_per_sample))
    
    return b''.join(wav_data)

# Generate PCM audio data (simple tone)
wav_header = create_wav_header(num_frames)

amplitude = 32767.0 / math.sqrt(2)  # -3dBFS for full scale
sample_index = 0

for i in range(num_frames):
    t = float(i) / SAMPLE_RATE
    sample = int(amplitude * math.sin(2 * math.pi * FREQUENCY * t))
    
    # Write stereo samples
    wav_data = struct.pack('<hh', sample, -sample)  # Left: tone, Right: inverted for test
    
print(f"WAV header created: {len(wav_header)} bytes")

# Calculate total output size
total_bytes = len(wav_header) + (num_frames * block_align * bytes_per_sample)
print(f"Total file size: {total_bytes:,} bytes ({total_bytes / 1024 / 1024:.2f} MB)")
PYEOF

fi
