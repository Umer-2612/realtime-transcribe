// AudioWorklet processor. Loaded by app.js, so it must be served over HTTP (not file://).
//
// Collects microphone samples into 4096-sample chunks (256 ms at 16 kHz) and posts each
// chunk to the main thread as a Float32Array. The service expects exactly this chunk
// size: its partial-transcript timing is based on it.
const CHUNK_SAMPLES = 4096;

class MicProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._buf = new Float32Array(CHUNK_SAMPLES);
    this._pos = 0;
  }

  process(inputs) {
    const channel = inputs[0]?.[0];
    if (!channel) return true;
    for (let i = 0; i < channel.length; i++) {
      this._buf[this._pos++] = channel[i];
      if (this._pos >= CHUNK_SAMPLES) {
        this.port.postMessage(this._buf.slice());
        this._pos = 0;
      }
    }
    return true;
  }
}

registerProcessor("mic-processor", MicProcessor);
