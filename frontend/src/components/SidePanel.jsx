/**
 * SidePanel - サイドパネル（アシスタント情報 / 監査ログ / 履歴エクスポート / 接続ステータス）
 * Phase 4 Step 4B で App.jsx から分離。
 *
 * props:
 *   activeTab, onTab      : タブ状態 'agents' | 'log'
 *   assistant             : 単一アシスタント情報
 *   categoryLabels        : カテゴリ表示ラベル辞書
 *   agents                : /api/agents 由来（先頭要素を表示に使う）
 *   auditLog              : 監査ログ配列
 *   connectionStatus      : WebSocket 状態
 *   serverMode            : 'mcp' | 'office_mismatch' | 'disconnected'
 *   onExport, exporting   : 履歴エクスポート
 */
export default function SidePanel({
  activeTab, onTab, assistant, categoryLabels = {}, agents = [],
  auditLog = [], connectionStatus, serverMode, onExport, exporting = false,
}) {
  const statusColor = connectionStatus === 'connected' ? '#22c55e' : connectionStatus === 'error' ? '#dc2626' : '#eab308'
  const statusText = connectionStatus === 'connected' ? '接続中' : connectionStatus === 'error' ? '切断' : '接続中...'
  const modeText = serverMode === 'mcp' ? 'MCP接続'
    : serverMode === 'office_mismatch' ? '事業者不一致'
    : serverMode === 'disconnected' ? '未接続'
    : '不明'
  const modeColor = serverMode === 'mcp' ? '#22c55e' : serverMode === 'office_mismatch' ? '#f59e0b' : '#64748b'

  return (
    <div style={{ width: 280, flexShrink: 0, background: '#0f172a', borderRight: '1px solid #1e293b', display: 'flex', flexDirection: 'column' }}>
      {/* ロゴ */}
      <div style={{ padding: '20px 16px 16px', borderBottom: '1px solid #1e293b' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div style={{ width: 36, height: 36, borderRadius: 10, background: 'linear-gradient(135deg, #2563eb, #7c3aed)', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 18, fontWeight: 800, color: '#fff' }}>Y</div>
          <div>
            <div style={{ fontSize: 14, fontWeight: 700, color: '#f1f5f9' }}>YaroTech AI Cowork</div>
            <div style={{ fontSize: 10, color: '#64748b', marginTop: 1 }}>Claude Agent SDK × FastAPI</div>
          </div>
        </div>
      </div>

      {/* タブ */}
      <div style={{ display: 'flex', borderBottom: '1px solid #1e293b' }}>
        {[{ id: 'agents', label: 'アシスタント' }, { id: 'log', label: '監査ログ' }].map(tab => (
          <button key={tab.id} onClick={() => onTab(tab.id)} style={{
            flex: 1, padding: '10px 0', border: 'none', cursor: 'pointer', fontSize: 12, fontWeight: 600,
            background: activeTab === tab.id ? '#1e293b' : 'transparent',
            color: activeTab === tab.id ? '#38bdf8' : '#64748b',
            borderBottom: activeTab === tab.id ? '2px solid #38bdf8' : '2px solid transparent'
          }}>{tab.label}</button>
        ))}
      </div>

      {/* パネル内容 */}
      <div style={{ flex: 1, overflowY: 'auto', padding: 12 }}>
        {activeTab === 'agents' ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {/* 単一アシスタント表示 */}
            <div style={{
              display: 'flex', alignItems: 'flex-start', gap: 10, padding: '12px 10px', borderRadius: 10,
              background: `${assistant.color}14`, outline: `1px solid ${assistant.color}30`,
            }}>
              <span style={{ fontSize: 22, lineHeight: 1 }}>{assistant.icon}</span>
              <div>
                <div style={{ fontSize: 12, fontWeight: 600, color: '#e2e8f0' }}>{agents[0]?.name || assistant.name}</div>
                <div style={{ fontSize: 10, color: '#64748b', marginTop: 2 }}>{agents[0]?.description || assistant.description}</div>
              </div>
            </div>
            <div style={{ fontSize: 10, color: '#475569', lineHeight: 1.6, padding: '0 4px' }}>
              指示内容は裏側で自動的に分類され、必要なツールだけが使われます。分類は以下のカテゴリです:
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, padding: '0 4px' }}>
              {Object.values(categoryLabels).map(label => (
                <span key={label} style={{
                  padding: '2px 8px', borderRadius: 10, fontSize: 10,
                  background: '#1e293b', color: '#94a3b8', border: '1px solid #334155',
                }}>{label}</span>
              ))}
            </div>
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            {auditLog.length === 0 ? (
              <div style={{ color: '#475569', fontSize: 12, textAlign: 'center', padding: 20 }}>ログなし</div>
            ) : auditLog.map((log, i) => (
              <div key={i} style={{ padding: '8px 10px', borderRadius: 6, background: '#1e293b', fontSize: 11, lineHeight: 1.5 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span style={{ color: '#38bdf8', fontWeight: 600 }}>{log.action}</span>
                  <span style={{ color: '#475569' }}>{log.time}</span>
                </div>
                <div style={{ color: '#94a3b8', marginTop: 2 }}>{log.agent}</div>
                <div style={{ color: '#64748b', marginTop: 1, fontSize: 10 }}>{log.detail}</div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 履歴エクスポート */}
      <div style={{ padding: '10px 16px', borderTop: '1px solid #1e293b' }}>
        <button onClick={onExport} disabled={exporting} style={{
          width: '100%', padding: '8px 0', borderRadius: 8, fontSize: 12, fontWeight: 600,
          background: exporting ? '#1e293b' : '#1e293b', color: exporting ? '#64748b' : '#38bdf8',
          border: '1px solid #334155', cursor: exporting ? 'default' : 'pointer',
        }}>
          {exporting ? 'エクスポート中...' : '📤 履歴エクスポート'}
        </button>
      </div>

      {/* ステータス */}
      <div style={{ padding: '12px 16px', borderTop: '1px solid #1e293b', fontSize: 10, color: '#475569' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <div style={{ width: 6, height: 6, borderRadius: '50%', background: statusColor }} />
          WebSocket: {statusText}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginTop: 4 }}>
          <div style={{ width: 6, height: 6, borderRadius: '50%', background: modeColor }} />
          MFクラウド会計 MCP
        </div>
        <div style={{ marginTop: 4, color: '#334155' }}>
          モード: {modeText}
        </div>
      </div>
    </div>
  )
}
