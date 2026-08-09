import { useRef, useEffect } from 'react'

/**
 * ChatArea - メッセージ一覧＋入力欄（Phase 4 Step 4B で App.jsx から分離）
 *
 * props:
 *   messages          : メッセージ配列
 *   loading           : 処理中フラグ
 *   quickActions      : クイックアクション（空状態で表示）
 *   input, setInput   : 入力テキストの状態
 *   onSend(text?)     : 送信
 *   connectionStatus  : 'connected' | 'connecting' | ...
 *   inputDisabled     : 承認待機中など、入力を無効化する追加条件
 *   disabledNote      : 入力欄下に出す注記（承認待機中の案内など）
 */
export default function ChatArea({
  messages, loading, quickActions = [],
  input, setInput, onSend,
  connectionStatus, inputDisabled = false, disabledNote = '',
}) {
  const chatEndRef = useRef(null)

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, loading])

  const connected = connectionStatus === 'connected'
  const disabled = !connected || inputDisabled
  const placeholder = !connected
    ? 'サーバーに接続中...'
    : inputDisabled
      ? '承認の応答をお待ちしています...'
      : '指示を入力... 例: 「3月の仕訳一覧を見せて」'

  return (
    <>
      {/* メッセージエリア */}
      <div style={{ flex: 1, overflowY: 'auto', padding: '20px 24px' }}>
        {messages.length === 0 && (
          <div style={{ maxWidth: 600, margin: '60px auto 0', textAlign: 'center' }}>
            <div style={{ width: 64, height: 64, borderRadius: 16, margin: '0 auto 20px', background: 'linear-gradient(135deg, #2563eb, #7c3aed)', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 28 }}>🧠</div>
            <h2 style={{ fontSize: 20, fontWeight: 700, color: '#f1f5f9', margin: '0 0 8px' }}>YaroTech AI Cowork</h2>
            <p style={{ fontSize: 13, color: '#64748b', lineHeight: 1.6, margin: '0 0 28px' }}>
              バックオフィス業務を自律的に処理する「デジタルワーカー」<br />
              Claude Agent SDK + MFクラウド会計 MCP で構築
            </p>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, justifyContent: 'center' }}>
              {quickActions.map((qa, i) => (
                <button key={i} onClick={() => onSend(qa.label)} disabled={disabled} style={{
                  padding: '8px 16px', borderRadius: 20, border: '1px solid #1e293b',
                  background: '#0f172a', color: '#94a3b8', fontSize: 12,
                  cursor: disabled ? 'default' : 'pointer', opacity: disabled ? 0.6 : 1,
                }}
                  onMouseEnter={e => { if (!disabled) { e.target.style.borderColor = '#2563eb'; e.target.style.color = '#38bdf8' } }}
                  onMouseLeave={e => { e.target.style.borderColor = '#1e293b'; e.target.style.color = '#94a3b8' }}
                >{qa.label}</button>
              ))}
            </div>
          </div>
        )}

        {messages.map((msg, i) => (
          <div key={i} style={{ display: 'flex', justifyContent: msg.role === 'user' ? 'flex-end' : 'flex-start', marginBottom: 16 }}>
            <div style={{ maxWidth: '85%' }}>
              {msg.role === 'assistant' && msg.agent && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 6 }}>
                  <span style={{ fontSize: 14 }}>{msg.agent.icon}</span>
                  <span style={{ fontSize: 11, fontWeight: 600, color: msg.agent.color }}>{msg.agent.name}</span>
                  <span style={{ fontSize: 10, color: '#475569' }}>{msg.time}</span>
                  {msg._streaming && <span style={{ fontSize: 10, color: '#38bdf8' }}>● ストリーミング中</span>}
                </div>
              )}
              {msg.role === 'assistant' && msg.toolsUsed?.length > 0 && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginBottom: 8 }}>
                  {msg.toolsUsed.map((tool, ti) => (
                    <span key={ti} style={{ padding: '2px 8px', borderRadius: 4, fontSize: 10, background: '#1e293b', color: '#38bdf8', border: '1px solid #334155' }}>
                      🔧 {tool.name}
                    </span>
                  ))}
                </div>
              )}
              <div style={{
                padding: '12px 16px', borderRadius: 14, fontSize: 13, lineHeight: 1.7,
                background: msg.role === 'user' ? '#1d4ed8' : msg._system ? '#0b1220' : '#1e293b',
                color: msg.role === 'user' ? '#fff' : '#cbd5e1',
                border: msg._system ? '1px solid #334155' : 'none',
                borderBottomRightRadius: msg.role === 'user' ? 4 : 14,
                borderBottomLeftRadius: msg.role === 'user' ? 14 : 4,
              }}>
                {msg.role === 'user' ? msg.text : renderContent(msg.text)}
              </div>
              {msg.role === 'user' && (
                <div style={{ textAlign: 'right', marginTop: 4 }}>
                  <span style={{ fontSize: 10, color: '#475569' }}>{msg.time}</span>
                </div>
              )}
            </div>
          </div>
        ))}

        {loading && !messages.some(m => m._streaming) && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 16 }}>
            <div style={{ display: 'flex', gap: 4, padding: '12px 16px', background: '#1e293b', borderRadius: 14, borderBottomLeftRadius: 4 }}>
              {[0, 1, 2].map(n => (
                <div key={n} style={{
                  width: 8, height: 8, borderRadius: '50%', background: '#38bdf8',
                  animation: `pulse 1.2s ease-in-out ${n * 0.2}s infinite`
                }} />
              ))}
            </div>
            <span style={{ fontSize: 11, color: '#64748b' }}>エージェント処理中...</span>
          </div>
        )}
        <div ref={chatEndRef} />
      </div>

      {/* 入力エリア */}
      <div style={{ padding: '16px 24px', borderTop: '1px solid #1e293b', background: '#0f172a' }}>
        <div style={{
          display: 'flex', gap: 10, alignItems: 'flex-end',
          background: '#1e293b', borderRadius: 16, padding: '4px 4px 4px 16px',
          border: '1px solid #334155', opacity: disabled ? 0.7 : 1,
        }}>
          <textarea
            value={input}
            onChange={e => setInput(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); if (!disabled) onSend() } }}
            placeholder={placeholder}
            disabled={disabled}
            rows={1}
            style={{
              flex: 1, background: 'transparent', border: 'none', outline: 'none',
              color: '#e2e8f0', fontSize: 13, resize: 'none', padding: '10px 0',
              fontFamily: 'inherit', lineHeight: 1.5, maxHeight: 120, overflowY: 'auto'
            }}
          />
          <button onClick={() => onSend()} disabled={!input.trim() || loading || disabled} style={{
            width: 40, height: 40, borderRadius: 12, border: 'none',
            background: input.trim() && !loading && !disabled ? 'linear-gradient(135deg, #2563eb, #7c3aed)' : '#334155',
            color: '#fff', cursor: input.trim() && !loading && !disabled ? 'pointer' : 'default',
            display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 18, flexShrink: 0
          }}>↑</button>
        </div>
        <div style={{ textAlign: 'center', marginTop: 8, fontSize: 10, color: '#334155' }}>
          {disabledNote
            ? <span style={{ color: '#f59e0b' }}>{disabledNote}</span>
            : 'YaroTech AI Cowork v0.1.1 | Claude Agent SDK + MFクラウド会計 MCP | © 2026'}
        </div>
      </div>
    </>
  )
}

// ======================================================================
// Markdown 風レンダリング（App.jsx から移設）
// ======================================================================

export function renderContent(text) {
  if (!text) return null
  const lines = text.split('\n')
  const elements = []
  let inTable = false
  let tableRows = []
  let tableKey = 0

  const flushTable = () => {
    if (tableRows.length > 0) {
      const headers = tableRows[0]
      const dataRows = tableRows.slice(2)
      elements.push(
        <div key={`tbl-${tableKey++}`} style={{ overflowX: 'auto', margin: '12px 0' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
            <thead>
              <tr>{headers.map((h, i) => <th key={i} style={{ padding: '8px 12px', borderBottom: '2px solid #334155', textAlign: 'left', fontWeight: 600, color: '#e2e8f0', background: '#1e293b' }}>{h.trim()}</th>)}</tr>
            </thead>
            <tbody>
              {dataRows.map((row, ri) => (
                <tr key={ri} style={{ background: ri % 2 === 0 ? '#0f172a' : '#1e293b' }}>
                  {row.map((cell, ci) => <td key={ci} style={{ padding: '6px 12px', borderBottom: '1px solid #1e293b', color: '#cbd5e1' }}>{cell.trim()}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )
      tableRows = []
      inTable = false
    }
  }

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (line.trim().startsWith('|') && line.trim().endsWith('|')) {
      inTable = true
      const cells = line.split('|').filter((_, idx, arr) => idx > 0 && idx < arr.length - 1)
      if (!line.includes('---')) tableRows.push(cells)
      else tableRows.push(null)
      continue
    }
    if (inTable) flushTable()
    if (line.startsWith('### ')) elements.push(<h3 key={i} style={{ fontSize: 15, fontWeight: 700, color: '#f1f5f9', margin: '16px 0 8px' }}>{line.slice(4)}</h3>)
    else if (line.startsWith('## ')) elements.push(<h2 key={i} style={{ fontSize: 17, fontWeight: 700, color: '#f1f5f9', margin: '16px 0 8px' }}>{line.slice(3)}</h2>)
    else if (line.startsWith('- ')) elements.push(<div key={i} style={{ paddingLeft: 16, position: 'relative', margin: '2px 0', color: '#cbd5e1' }}><span style={{ position: 'absolute', left: 4 }}>•</span>{renderInline(line.slice(2))}</div>)
    else if (line.trim() === '') elements.push(<div key={i} style={{ height: 8 }} />)
    else elements.push(<p key={i} style={{ margin: '4px 0', color: '#cbd5e1', lineHeight: 1.6 }}>{renderInline(line)}</p>)
  }
  if (inTable) flushTable()
  return elements
}

function renderInline(text) {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((part, i) => {
    if (part.startsWith('**') && part.endsWith('**')) return <strong key={i} style={{ color: '#f1f5f9', fontWeight: 600 }}>{part.slice(2, -2)}</strong>
    if (part.startsWith('`') && part.endsWith('`')) return <code key={i} style={{ background: '#1e293b', padding: '1px 5px', borderRadius: 3, fontSize: 12, color: '#38bdf8' }}>{part.slice(1, -1)}</code>
    return part
  })
}
