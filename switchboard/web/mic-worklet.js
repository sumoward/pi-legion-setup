"use strict";

/* Switchboard microphone worklet (SB-12).
 *
 * Resamples the microphone stream (usually 48000 Hz, always in
 * blocks of exactly 128 frames) down to 16000 Hz mono with linear
 * interpolation and posts Int16 samples to the page.
 *
 * Two rules learned the hard way from a turned-down attempt:
 *  - Never index before the start of a block. An output whose left
 *    neighbour fell in the previous block is interpolated across the
 *    join between the kept last sample (``this.last``) and this
 *    block's first sample, so every output is finite and none is
 *    skipped or repeated.
 *  - An output whose right neighbour would fall in the next block is
 *    held (``this.next`` stays at or past the block end) and emitted
 *    at the start of the next block, across the same join.
 *
 * The global ``sampleRate`` is the AudioContext rate, provided by
 * the worklet runtime.
 */

const TARGET_RATE = 16000;
const BLOCK = 128; // AudioWorklet quantum size, in frames

class MicResampler extends AudioWorkletProcessor {
  constructor(options) {
    super(options);
    this.step = sampleRate / TARGET_RATE;
    this.base = 0;     // stream index of this block's first sample
    this.last = null;  // last sample of the previous block
    this.next = 0;     // stream index of the next output to emit
  }

  process(inputs, outputs, parameters) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel || channel.length === 0) return true;
    const block = channel;
    const start = this.base;
    const out = [];

    // Outputs held from the previous block whose two neighbours now
    // exist: this.last (stream index start-1) and block[0] (index
    // start). Interpolate across the join; never read index -1.
    while (this.next < start) {
      const frac = this.next - (start - 1);
      out.push(this.last + (block[0] - this.last) * frac);
      this.next += this.step;
    }
    // Outputs whose left and right neighbours are both inside this
    // block. floor(this.next) - start is at most 126 here, so
    // floor + 1 is at most 127: frames[-1] and frames[128] are
    // impossible.
    while (this.next < start + BLOCK - 1) {
      const left = Math.floor(this.next) - start;
      const frac = this.next - Math.floor(this.next);
      out.push(block[left] + (block[left + 1] - block[left]) * frac);
      this.next += this.step;
    }

    if (out.length > 0) {
      const samples = new Int16Array(out.length);
      for (let i = 0; i < out.length; i++) {
        const v = out[i];
        // Clamped after rounding: 32768 would wrap round to a loud click.
        samples[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32768)));
      }
      this.port.postMessage(samples);
    }

    this.last = block[block.length - 1];
    this.base += block.length;
    return true;
  }
}

registerProcessor("switchboard-mic", MicResampler);
