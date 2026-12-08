// One call over the backend WebSocket: JSON messages -> reducer, binary audio -> player,
// mic chunks -> socket (live mode).
import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { callSocketUrl } from '../api.js'
import { callReducer, initialCall } from '../callReducer.js'
import { startMic } from '../audio/mic.js'
import { createPlayer } from '../audio/player.js'

export function useCallSocket() {
  const [call, dispatch] = useReducer(callReducer, initialCall)
  const [micLevel, setMicLevel] = useState(0)
  const [micOn, setMicOn] = useState(false)
  const [micReady, setMicReady] = useState(false)
  const [agentSpeaking, setAgentSpeaking] = useState(false)
  const ws = useRef(null)
  const mic = useRef(null)
  const player = useRef(null)

  const stopMic = useCallback(async () => {
    const m = mic.current
    mic.current = null
    setMicOn(false)
    setMicReady(false)
    if (m) await m.stop().catch(() => {})
  }, [])

  const teardown = useCallback(async ({ keepAudio = false } = {}) => {
    await stopMic()
    if (!keepAudio && player.current) {
      const p = player.current
      player.current = null
      await p.close().catch(() => {})
    }
  }, [stopMic])

  const startAudio = useCallback(async (socket) => {
    try {
      mic.current = await startMic({
        onChunk: (buf) => { if (socket.readyState === WebSocket.OPEN) socket.send(buf) },
        onLevel: setMicLevel,
      })
      setMicOn(true)
      setMicReady(true)
    } catch (e) {
      dispatch({ type: 'local_error', message: `Microphone unavailable (${e.message}). You can still type replies.` })
    }
  }, [])

  const start = useCallback(async ({ retailerId, mode = 'auto', daysElapsed = 0 }) => {
    if (ws.current) ws.current.close()
    await teardown()
    dispatch({ type: 'connect', retailerId, mode })
    // Created inside the click handler so the browser allows audio playback.
    if (mode === 'auto' || mode === 'live') player.current = createPlayer({ onSpeaking: setAgentSpeaking })
    const socket = new WebSocket(callSocketUrl(retailerId, mode, daysElapsed))
    socket.binaryType = 'arraybuffer'
    ws.current = socket
    socket.onmessage = (e) => {
      if (typeof e.data !== 'string') {
        player.current?.play(e.data)
        return
      }
      const msg = JSON.parse(e.data)
      if (msg.type === 'call_start' && msg.mode === 'live') startAudio(socket)
      if (msg.type === 'interrupted') player.current?.stop()
      if (msg.type === 'call_end') stopMic()          // let the goodbye finish playing
      dispatch({ type: 'message', msg })
    }
    socket.onerror = () => dispatch({ type: 'local_error', message: 'WebSocket error: is the backend running on port 8000?' })
    socket.onclose = () => {
      if (ws.current === socket) ws.current = null
      stopMic()
      dispatch({ type: 'closed' })
    }
  }, [startAudio, stopMic, teardown])

  const send = useCallback((obj) => {
    if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(JSON.stringify(obj))
  }, [])

  const sendText = useCallback((text) => {
    const t = text.trim()
    if (t) send({ type: 'text', text: t })
  }, [send])

  const endCall = useCallback(() => send({ type: 'control', action: 'end_call' }), [send])

  const toggleMic = useCallback(() => {
    if (!mic.current) return
    const next = !micOn
    mic.current.setMuted(!next)
    setMicOn(next)
    if (!next) send({ type: 'control', action: 'mic_off' })
  }, [micOn, send])

  const reset = useCallback(async () => {
    if (ws.current) ws.current.close()
    await teardown()
    dispatch({ type: 'reset' })
  }, [teardown])

  useEffect(() => () => {
    if (ws.current) ws.current.close()
    teardown()
  }, [teardown])

  return { call, start, sendText, endCall, toggleMic, reset, micLevel, micOn,
    micReady, agentSpeaking }
}
