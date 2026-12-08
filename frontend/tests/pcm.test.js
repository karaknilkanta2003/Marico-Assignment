import { describe, expect, it } from 'vitest'
import { Chunker, Downsampler, floatToInt16, int16BytesToFloat, rms } from '../src/audio/pcm.js'

describe('Downsampler', () => {
  it('48 kHz -> 16 kHz gives exactly a third of the samples across blocks', () => {
    const d = new Downsampler(48000, 16000)
    let n = 0
    for (let i = 0; i < 375; i++) n += d.process(new Float32Array(128).fill(0.5)).length   // 1 s of audio
    expect(n).toBe(16000)
  })

  it('44.1 kHz -> 16 kHz does not drift', () => {
    const d = new Downsampler(44100, 16000)
    let n = 0
    for (let i = 0; i < 44100 / 147; i++) n += d.process(new Float32Array(147)).length
    expect(Math.abs(n - 16000)).toBeLessThanOrEqual(1)
  })

  it('keeps the signal level (averaging filter)', () => {
    const out = new Downsampler(48000).process(new Float32Array(480).fill(-0.25))
    expect(out.length).toBe(160)
    out.forEach((v) => expect(v).toBeCloseTo(-0.25))
  })

  it('rejects bad rates', () => {
    expect(() => new Downsampler(0)).toThrow()
  })
})

describe('PCM conversion', () => {
  it('clamps and scales float to int16', () => {
    expect(Array.from(floatToInt16(Float32Array.from([0, 1, -1, 2, -2, 0.5])))).toEqual([0, 32767, -32768, 32767, -32768, 16383])
  })

  it('reads little-endian int16 bytes back to float', () => {
    const bytes = new Uint8Array(floatToInt16(Float32Array.from([0, -1, 0.5])).buffer)
    const back = int16BytesToFloat(bytes.buffer)
    expect(back[0]).toBe(0)
    expect(back[1]).toBe(-1)
    expect(back[2]).toBeCloseTo(0.5, 3)
    expect(int16BytesToFloat(new Uint8Array([1, 0, 9])).length).toBe(1)   // odd byte ignored
  })

  it('rms of silence and a square wave', () => {
    expect(rms(new Float32Array(10))).toBe(0)
    expect(rms(Float32Array.from([0.5, -0.5, 0.5, -0.5]))).toBeCloseTo(0.5)
    expect(rms(new Float32Array(0))).toBe(0)
  })
})

describe('Chunker', () => {
  it('emits 40 ms chunks of 640 samples and keeps the rest', () => {
    const c = new Chunker()
    expect(c.push(new Float32Array(600))).toHaveLength(0)
    const chunks = c.push(new Float32Array(700))
    expect(chunks).toHaveLength(2)
    expect(chunks[0]).toBeInstanceOf(Int16Array)
    expect(chunks[0].byteLength).toBe(1280)
    expect(c.buf.length).toBe(20)
  })
})
