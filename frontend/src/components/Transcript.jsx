import { useEffect, useRef, useState } from 'react'

export default function Transcript({ lines, partial, canType, live, onSend }) {
  const [text, setText] = useState('')
  const end = useRef(null)
  useEffect(() => { end.current?.scrollIntoView({ block: 'end' }) }, [lines, partial])

  const submit = (e) => {
    e.preventDefault()
    if (!text.trim()) return
    onSend(text)
    setText('')
  }

  return (
    <section className="panel transcript">
      <header className="panel-head"><h2>Transcript</h2></header>
      <div className="scroll lines">
        {lines.length === 0 && !partial.agent && !partial.retailer && <p className="muted">The conversation appears here.</p>}
        {lines.map((l, i) => (
          <div key={i} className={`line ${l.role}`}>
            <span className="who">{l.role === 'agent' ? 'Agent' : 'Retailer'}</span>
            <p>{l.text}</p>
          </div>
        ))}
        {['retailer', 'agent'].map((role) => partial[role] && (
          <div key={role} className={`line ${role} partial`}>
            <span className="who">{role === 'agent' ? 'Agent' : 'Retailer'}</span>
            <p>{partial[role]}</p>
          </div>
        ))}
        <div ref={end} />
      </div>
      {canType && (
        <form className="say" onSubmit={submit}>
          <input value={text} onChange={(e) => setText(e.target.value)} autoFocus
                 placeholder={live ? 'Speak, or type a reply as the retailer…' : 'Type the retailer’s reply (e.g. haan ji)…'} />
          <button type="submit">Send</button>
        </form>
      )}
    </section>
  )
}
