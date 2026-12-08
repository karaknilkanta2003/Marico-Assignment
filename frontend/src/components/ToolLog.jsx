export default function ToolLog({ tools }) {
  return (
    <details className="panel tool-log">
      <summary>Agent tool calls ({tools.length})</summary>
      <ol className="scroll">
        {tools.map((t, i) => (
          <li key={i} className={t.ok ? '' : 'not-ok'}>
            <code>{t.name}({Object.entries(t.args || {}).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(', ')})</code>
            <span className={`tag ${t.ok ? 'ok' : 'warn'}`}>{t.status}</span>
            {t.message && <div className="small muted">{t.message}</div>}
          </li>
        ))}
      </ol>
    </details>
  )
}
