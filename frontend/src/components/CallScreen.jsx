import { OUTCOME_TEXT } from '../callReducer.js'

const STATUS_TEXT = { idle: 'Ready', connecting: 'Connecting…', in_call: 'In call', ended: 'Call ended', error: 'Could not call' }

export default function CallScreen({ retailerId, canCall, call, mode, onStart, onEnd, onReset,
  micOn, micReady, micLevel, onToggleMic, agentSpeaking }) {
  const active = call.status === 'connecting' || call.status === 'in_call'
  return (
    <section className="panel call-screen">
      <div className="call-bar">
        <span className={`status-dot ${call.status}`} />
        <strong>{STATUS_TEXT[call.status]}</strong>
        {call.mode && <span className="tag">{call.mode} mode</span>}
        {call.callId && <span className="muted small">{call.callId}</span>}
        {call.end && <span className={`tag ${call.end.outcome === 'ORDERED' ? 'ok' : 'warn'}`}>{OUTCOME_TEXT[call.end.outcome] || call.end.outcome}</span>}
        <span className="spacer" />
        {call.mode === 'live' && active && (
          <>
            <span className={`speaking ${agentSpeaking ? 'on' : ''}`}>{agentSpeaking ? 'Agent speaking' : 'Agent listening'}</span>
            {micReady && (
              <button className="secondary" onClick={onToggleMic} title="Mute or unmute the microphone">
                {micOn ? 'Mute mic' : 'Unmute mic'}
              </button>
            )}
            <div className="meter" title="Mic level"><div style={{ width: `${Math.round(micLevel * 100)}%` }} /></div>
          </>
        )}
        {!active && (
          <button disabled={!retailerId || !canCall} onClick={() => onStart({ retailerId, mode })}>
            {call.status === 'idle' ? 'Start call' : 'Call again'}
          </button>
        )}
        {active && <button className="danger" onClick={onEnd}>End call</button>}
        {(call.status === 'ended' || call.status === 'error') && <button className="secondary" onClick={onReset}>Clear</button>}
      </div>
      {call.errors.map((e, i) => <p key={i} className="error">{e.message}</p>)}
    </section>
  )
}
