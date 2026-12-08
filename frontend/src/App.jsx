import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import { useCallSocket } from './hooks/useCallSocket.js'
import CallList from './components/CallList.jsx'
import CallScreen from './components/CallScreen.jsx'
import OrderCart from './components/OrderCart.jsx'
import OrderOutput from './components/OrderOutput.jsx'
import RecordsPanel from './components/RecordsPanel.jsx'
import RetailerCard from './components/RetailerCard.jsx'
import ToolLog from './components/ToolLog.jsx'
import Transcript from './components/Transcript.jsx'

const MODE_LABELS = {
  auto: 'Auto', live: 'Live voice (Gemini)', text: 'Typed (Gemini text)', mock: 'Typed (free mock)',
}

export default function App() {
  const [health, setHealth] = useState(null)
  const [healthError, setHealthError] = useState(null)
  const [mode, setMode] = useState('auto')
  const [daysElapsed, setDaysElapsed] = useState(0)
  const [view, setView] = useState('calls')
  const [rows, setRows] = useState([])
  const [listState, setListState] = useState({ loading: true, error: null })
  const [showAll, setShowAll] = useState(false)
  const [selectedId, setSelectedId] = useState(null)
  const [detail, setDetail] = useState(null)
  const sock = useCallSocket()
  const { call } = sock
  const busy = call.status === 'connecting' || call.status === 'in_call'

  useEffect(() => {
    api.health().then(setHealth).catch((e) => setHealthError(`Backend not reachable: ${e.message}`))
  }, [])

  const loadList = useCallback(() => {
    setListState({ loading: true, error: null })
    api.callList(daysElapsed, showAll)
      .then((r) => { setRows(r); setListState({ loading: false, error: null }) })
      .catch((e) => setListState({ loading: false, error: e.message }))
  }, [daysElapsed, showAll])

  useEffect(() => { loadList() }, [loadList])
  useEffect(() => { if (call.status === 'ended') loadList() }, [call.status, loadList])

  useEffect(() => {
    if (!selectedId) return undefined
    let live = true
    setDetail(null)
    api.retailer(selectedId, daysElapsed).then((d) => live && setDetail(d)).catch(() => live && setDetail(null))
    return () => { live = false }
  }, [selectedId, daysElapsed])

  const select = (id) => {
    if (busy) return
    if (call.status !== 'idle') sock.reset()
    setSelectedId(id)
  }

  const resolvedMode = mode === 'auto' ? health?.default_mode || 'mock' : mode
  const canCall = Boolean(detail && !detail.retailer.do_not_call)

  return (
    <div className="app">
      <header className="top">
        <h1>Marico AI Telecaller</h1>
        <nav className="tabs">
          <button className={view === 'calls' ? 'tab active' : 'tab'} onClick={() => setView('calls')}>Calls</button>
          <button className={view === 'records' ? 'tab active' : 'tab'} onClick={() => setView('records')}>Records</button>
        </nav>
        <span className="spacer" />
        <label>
          Agent
          <select value={mode} onChange={(e) => setMode(e.target.value)} disabled={busy}>
            {Object.entries(MODE_LABELS).map(([k, label]) => (
              <option key={k} value={k} disabled={k !== 'auto' && health && !health.modes[k]}>
                {k === 'auto' && health ? `Auto (${MODE_LABELS[health.default_mode]})` : label}
                {k !== 'auto' && health && !health.modes[k] ? ' – not configured' : ''}
              </option>
            ))}
          </select>
        </label>
        <label title="Simulate calling N days after the data snapshot">
          Day +
          <input type="number" min={0} max={60} value={daysElapsed} disabled={busy}
                 onChange={(e) => setDaysElapsed(Math.max(0, Number(e.target.value) || 0))} />
        </label>
        <span className={`health ${health ? 'ok' : 'bad'}`}>
          {health ? `Data as of ${health.as_of_date}` : healthError || 'Connecting…'}
        </span>
      </header>

      {view === 'records' ? <main className="records-view"><RecordsPanel /></main> : (
        <main className="grid">
          <CallList rows={rows} loading={listState.loading} error={listState.error} selectedId={selectedId}
                    onSelect={select} showAll={showAll} onShowAll={setShowAll} busy={busy} />
          <div className="col">
            {detail ? <RetailerCard detail={detail} /> :
              <section className="panel"><p className="muted">{selectedId ? 'Loading retailer…' : 'Pick a retailer from the call list.'}</p></section>}
          </div>
          <div className="col">
            <CallScreen retailerId={selectedId} canCall={canCall} call={call} mode={mode}
                        onStart={({ retailerId }) => sock.start({ retailerId, mode, daysElapsed })}
                        onEnd={sock.endCall} onReset={sock.reset}
                        micOn={sock.micOn} micReady={sock.micReady} micLevel={sock.micLevel}
                        onToggleMic={sock.toggleMic} agentSpeaking={sock.agentSpeaking} />
            {call.status !== 'idle' && (
              <>
                <Transcript lines={call.lines} partial={call.partial} canType={call.status === 'in_call'}
                            live={call.mode === 'live'} onSend={sock.sendText} />
                <OrderCart cart={call.cart} />
                <OrderOutput key={call.callId} end={call.end} />
                <ToolLog tools={call.tools} />
              </>
            )}
            {call.status === 'idle' && selectedId && (
              <section className="panel muted small">
                {resolvedMode === 'live'
                  ? 'Live voice: allow the microphone and use headphones. The agent speaks first.'
                  : 'Typed call: the agent greets first; reply as the retailer, e.g. "haan ji", "haan bhej do", "Jasmine 10", "bas", "nahi", "haan".'}
              </section>
            )}
          </div>
        </main>
      )}
    </div>
  )
}
