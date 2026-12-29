"use strict";

/* Switchboard page audio (SB-12).
 *
 * Two halves of one job, both driven from the tap that starts the
 * call (switchboard/CONTRACT.md, WebSocket /ws):
 *
 *  - createSpeaker(ctx): plays the streamed 44.1 kHz mono PCM16 the
 *    gateway sends for the last "say", gap-less, as a queue of
 *    AudioBufferSourceNodes; stop() drops everything at once.
 *  - startMicrophone(ctx, …): the microphone at 16 kHz mono PCM16
 *    through an AudioWorklet (mic-worklet.js) with echo cancellation
 *    on, posting each block of samples to onPcm.
 *
 * The AudioContext itself is created and resumed by the click handler
 * in app.js, inside the tap and before any await, or phones stay
 * silent; this module only receives it. Nothing here reaches outside
 * the page folder: mic-worklet.js is loaded by relative name.
 */

export const PLAY_RATE = 44100; // gateway sends 44.1 kHz mono PCM16

// A short lead-in so the first buffer is never scheduled in the past.
const LEAD_IN_S = 0.02;

export function createSpeaker(ctx) {
  let queueEnd = 0; // ctx time at which the next buffer starts
  const live = new Set();

  function playPcm16(bytes) {
    const u8 = new Uint8Array(bytes);
    const count = Math.floor(u8.length / 2);
    if (count === 0) return;
    const pcm = new Int16Array(u8.buffer, u8.byteOffset, count);
    const buffer = ctx.createBuffer(1, count, PLAY_RATE);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < count; i++) data[i] = pcm[i] / 32768;
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    // Queue behind whatever is already scheduled: no gaps, no drift.
    const startAt = Math.max(ctx.currentTime + LEAD_IN_S, queueEnd);
    queueEnd = startAt + buffer.duration;
    source.onended = () => live.delete(source);
    live.add(source);
    source.start(startAt);
  }

  function stop() {
    // "stop" drops what is being spoken at once (contract).
    for (const source of live) {
      try {
        source.stop();
      } catch (err) { /* already finished */ }
    }
    live.clear();
    queueEnd = 0;
  }

  return { playPcm16, stop };
}

export async function startMicrophone(ctx, { onPcm }) {
  let stream = null;
  let node = null;
  let source = null;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    await ctx.audioWorklet.addModule("mic-worklet.js");
    node = new AudioWorkletNode(ctx, "switchboard-mic");
    node.port.onmessage = (event) => onPcm(event.data);
    source = ctx.createMediaStreamSource(stream);
    source.connect(node);
    // The node is deliberately not connected to the destination:
    // the page only sends the microphone away, never plays it back.
  } catch (err) {
    // Starting failed for any reason: release every track.
    if (stream) {
      for (const track of stream.getTracks()) track.stop();
    }
    if (node) {
      try { node.port.onmessage = null; } catch (err2) { /* gone */ }
      try { node.disconnect(); } catch (err2) { /* gone */ }
    }
    if (source) {
      try { source.disconnect(); } catch (err2) { /* gone */ }
    }
    throw err;
  }

  return function stopMicrophone() {
    if (node) {
      try { node.port.onmessage = null; } catch (err) { /* gone */ }
      try { node.disconnect(); } catch (err) { /* gone */ }
    }
    if (source) {
      try { source.disconnect(); } catch (err) { /* gone */ }
    }
    if (stream) {
      for (const track of stream.getTracks()) track.stop();
    }
  };
}
