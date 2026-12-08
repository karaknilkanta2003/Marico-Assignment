// Gapless playback of the agent's 24 kHz PCM16 chunks. stop() flushes everything (barge-in).
import { AGENT_RATE, int16BytesToFloat } from './pcm.js'

const LEAD_S = 0.05   // small jitter buffer before the first chunk

export function createPlayer({ onSpeaking } = {}) {
  const ctx = new AudioContext({ sampleRate: AGENT_RATE })
  let nextTime = 0
  const sources = new Set()
  let speaking = false

  const setSpeaking = (v) => {
    if (v !== speaking) {
      speaking = v
      onSpeaking?.(v)
    }
  }

  return {
    async play(bytes) {
      if (ctx.state === 'suspended') await ctx.resume()
      const samples = int16BytesToFloat(bytes)
      if (!samples.length) return
      const buffer = ctx.createBuffer(1, samples.length, AGENT_RATE)
      buffer.copyToChannel(samples, 0)
      const src = ctx.createBufferSource()
      src.buffer = buffer
      src.connect(ctx.destination)
      nextTime = Math.max(nextTime, ctx.currentTime + LEAD_S)
      src.start(nextTime)
      nextTime += buffer.duration
      sources.add(src)
      setSpeaking(true)
      src.onended = () => {
        sources.delete(src)
        if (!sources.size) setSpeaking(false)
      }
    },
    stop() {
      for (const s of sources) {
        try { s.stop() } catch { /* already stopped */ }
      }
      sources.clear()
      nextTime = 0
      setSpeaking(false)
    },
    async close() {
      this.stop()
      await ctx.close()
    },
  }
}
