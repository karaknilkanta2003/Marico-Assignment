// Pure PCM helpers (no browser APIs), shared by the mic and the player and covered by unit tests.

export const MIC_RATE = 16000      // Gemini Live input: PCM16, 16 kHz, mono
export const AGENT_RATE = 24000    // Gemini Live output: PCM16, 24 kHz, mono

/** Streaming downsampler: averages the input samples that fall into each output sample (a simple
 *  anti-alias filter). Keeps the leftover input and the fractional position between calls, so
 *  128-frame worklet blocks join up exactly without drift. */
export class Downsampler {
  constructor(inRate, outRate = MIC_RATE) {
    if (!(inRate > 0 && outRate > 0)) throw new Error('sample rates must be positive')
    this.ratio = inRate / outRate
    this.rest = new Float32Array(0)
    this.t = 0
  }

  process(input) {
    const buf = new Float32Array(this.rest.length + input.length)
    buf.set(this.rest)
    buf.set(input, this.rest.length)
    const r = this.ratio
    const out = []
    let t = this.t
    while (t + r <= buf.length) {
      const s = Math.floor(t)
      const e = Math.max(s + 1, Math.floor(t + r))
      let sum = 0
      for (let j = s; j < e; j++) sum += buf[j]
      out.push(sum / (e - s))
      t += r
    }
    const keep = Math.floor(t)
    this.rest = buf.slice(keep)
    this.t = t - keep
    return Float32Array.from(out)
  }
}

/** Float32 [-1, 1] -> Int16 little-endian PCM. */
export function floatToInt16(float32) {
  const out = new Int16Array(float32.length)
  for (let i = 0; i < float32.length; i++) {
    const s = Math.max(-1, Math.min(1, float32[i]))
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff
  }
  return out
}

/** Int16 PCM bytes (ArrayBuffer or Uint8Array) -> Float32 [-1, 1]. Ignores a trailing odd byte. */
export function int16BytesToFloat(bytes) {
  const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes)
  const n = Math.floor(u8.byteLength / 2)
  const view = new DataView(u8.buffer, u8.byteOffset, n * 2)
  const out = new Float32Array(n)
  for (let i = 0; i < n; i++) out[i] = view.getInt16(i * 2, true) / 0x8000
  return out
}

/** Root-mean-square level 0..1, for the mic meter. */
export function rms(float32) {
  if (!float32.length) return 0
  let sum = 0
  for (let i = 0; i < float32.length; i++) sum += float32[i] * float32[i]
  return Math.sqrt(sum / float32.length)
}

/** Collects 16 kHz samples and hands out fixed-size Int16 chunks (default 40 ms = 640 samples). */
export class Chunker {
  constructor(size = 640) {
    this.size = size
    this.buf = []
  }

  push(float32) {
    for (const v of float32) this.buf.push(v)
    const chunks = []
    while (this.buf.length >= this.size) {
      chunks.push(floatToInt16(this.buf.splice(0, this.size)))
    }
    return chunks
  }
}
