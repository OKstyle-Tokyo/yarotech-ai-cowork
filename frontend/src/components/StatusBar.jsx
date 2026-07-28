/**
 * StatusBar - モデル名・使用量メーター・レート制限待機バナー
 * Phase 4 Step 2 で新設。事業者表示（OFFICE_DISPLAY）は Step 5A で App.jsx のヘッダー側に実装済み（このバーには持たせない）。
 */
export default function StatusBar({ model, input60s = 0, limit = 30000, cacheRead60s = 0, rateLimitWait = null }) {
  const safeLimit = limit > 0 ? limit : 30000
  const ratio = Math.min(input60s / safeLimit, 1)
  const pct = Math.round(ratio * 100)
  const warning = ratio >= 0.8
  // メーター色: 通常は青緑、80%超で警告色（オレンジ〜赤）
  const barColor = ratio >= 1 ? '#dc2626' : warning ? '#f59e0b' : '#38bdf8'

  return (
    <div style={{
      display: 'flex', alignItems: 'center', gap: 16, flexWrap: 'wrap',
      padding: '6px 24px', background: '#0b1220', borderBottom: '1px solid #1e293b',
      fontSize: 11, color: '#94a3b8',
    }}>
      {/* モデル名 */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <span style={{ color: '#475569' }}>モデル</span>
        <span style={{
          padding: '2px 8px', borderRadius: 6, background: '#1e293b',
          color: '#e2e8f0', fontWeight: 600, fontSize: 10,
        }}>{model || '不明'}</span>
      </div>

      {/* 使用量メーター（直近60秒の入力トークン / 上限） */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flex: 1, minWidth: 200 }}>
        <span style={{ color: '#475569', whiteSpace: 'nowrap' }}>直近60秒 入力</span>
        <div style={{
          flex: 1, height: 8, borderRadius: 4, background: '#1e293b',
          overflow: 'hidden', minWidth: 120,
        }}>
          <div style={{
            width: `${pct}%`, height: '100%', background: barColor,
            transition: 'width 0.3s ease, background 0.3s ease',
          }} />
        </div>
        <span style={{
          whiteSpace: 'nowrap', fontWeight: 600,
          color: warning ? '#f59e0b' : '#94a3b8',
        }}>
          {input60s.toLocaleString()} / {safeLimit.toLocaleString()}
        </span>
        {/* キャッシュ読取はレート制限の分子から除外されるため参考表示 */}
        {cacheRead60s > 0 && (
          <span style={{ whiteSpace: 'nowrap', fontSize: 10, color: '#475569' }}>
            +キャッシュ読取 {cacheRead60s.toLocaleString()}
          </span>
        )}
      </div>

      {/* レート制限待機中バナー */}
      {rateLimitWait != null && (
        <div style={{
          display: 'flex', alignItems: 'center', gap: 6,
          padding: '2px 10px', borderRadius: 6,
          background: '#7f1d1d33', border: '1px solid #dc262655', color: '#fca5a5',
          fontWeight: 600,
        }}>
          <span style={{
            width: 6, height: 6, borderRadius: '50%', background: '#dc2626',
            animation: 'sb-blink 1s ease-in-out infinite',
          }} />
          レート制限待機中（約{Math.ceil(rateLimitWait)}秒）
        </div>
      )}

      <style>{`
        @keyframes sb-blink { 0%, 100% { opacity: 0.3; } 50% { opacity: 1; } }
      `}</style>
    </div>
  )
}
