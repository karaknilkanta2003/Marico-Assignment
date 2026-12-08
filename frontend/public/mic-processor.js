// AudioWorklet: copies each 128-frame mic block to the main thread, which downsamples to 16 kHz
// (see pcm.js). Kept dependency-free because worklets load as a standalone module.
class MicProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const ch = inputs[0] && inputs[0][0]
    if (ch && ch.length) this.port.postMessage(ch.slice(0))
    return true
  }
}

registerProcessor('mic-processor', MicProcessor)
