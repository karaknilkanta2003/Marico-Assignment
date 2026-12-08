// Microphone capture: getUserMedia -> AudioWorklet -> downsample to 16 kHz -> PCM16 chunks of 40 ms.
import { Chunker, Downsampler, MIC_RATE, rms } from './pcm.js'

export async function startMic({ onChunk, onLevel }) {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  })
  const ctx = new AudioContext()
  await ctx.audioWorklet.addModule(`${import.meta.env.BASE_URL}mic-processor.js`)   // public/mic-processor.js
  const source = ctx.createMediaStreamSource(stream)
  const node = new AudioWorkletNode(ctx, 'mic-processor')
  const down = new Downsampler(ctx.sampleRate, MIC_RATE)
  const chunker = new Chunker(MIC_RATE / 25)          // 40 ms
  let muted = false
  let levelTick = 0
  node.port.onmessage = (e) => {
    if (muted) return
    const block = e.data
    if (onLevel && ++levelTick % 8 === 0) onLevel(Math.min(1, rms(block) * 4))
    for (const chunk of chunker.push(down.process(block))) onChunk(chunk.buffer)
  }
  source.connect(node)            // the worklet outputs silence; it is not connected to the speakers

  return {
    sampleRate: ctx.sampleRate,
    setMuted(m) {
      muted = m
      if (m && onLevel) onLevel(0)
    },
    async stop() {
      node.port.onmessage = null
      source.disconnect()
      stream.getTracks().forEach((t) => t.stop())
      await ctx.close()
      if (onLevel) onLevel(0)
    },
  }
}
