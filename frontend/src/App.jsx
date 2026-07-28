import { useState, useRef, useEffect } from 'react'
import {
  CoworkClient, fetchAgents, fetchQuickActions, fetchHealth,
  exportHistory, reconnectMfc, reauthorizeMfc,
} from './api'
import StatusBar from './components/StatusBar'
import SidePanel from './components/SidePanel'
import ChatArea from './components/ChatArea'
import ApprovalDialog from './components/ApprovalDialog'

// Step 3: 単一アシスタント（6エージェント表示を廃止）。
const ASSISTANT = {
  id: 'assistant',
  name: 'YaroTech アシスタント',
  icon: '🤖',
  color: '#38bdf8',
  description: '自然言語の指示でMFクラウド会計のデータにアクセスするデジタルワーカー。裏側でHaikuが意図を分類し、必要なツールだけを使います。',
}

// 意図分類カテゴリの表示ラベル（メッセージ付近の小バッジ用）
const CATEGORY_LABELS = {
  journal: '仕訳',
  report: 'レポート',
  master: 'マスタ',
  statement: '明細',
  general: '一般',
}

export default function App() {
  const [agents, setAgents] = useState([])
  const [quickActions, setQuickActions] = useState([])
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [loading, setLoading] = useState(false)
  const [sidePanel, setSidePanel] = useState('agents')
  const [auditLog, setAuditLog] = useState([])
  const [connectionStatus, setConnectionStatus] = useState('connecting')
  const [serverMode, setServerMode] = useState('')
  const [officeName, setOfficeName] = useState('')
  // Step 5-1: 事業者バインディング表示（常時ヘッダー表示・法人/実験用は配色差）
  const [officeDisplay, setOfficeDisplay] = useState('')
  const [officeProfile, setOfficeProfile] = useState('')
  // Step 3: 直近の意図分類カテゴリ（小バッジ表示用）
  const [lastCategory, setLastCategory] = useState(null)
  // Step 2: モデル名・使用量メーター・レート制限待機
  const [model, setModel] = useState('')
  const [usage60s, setUsage60s] = useState(0)
  const [usageLimit, setUsageLimit] = useState(30000)
  const [cacheRead60s, setCacheRead60s] = useState(0)
  const [rateLimitWait, setRateLimitWait] = useState(null)
  // Step 4B: 承認ダイアログ・エクスポート・再接続・トースト
  const [approvalReq, setApprovalReq] = useState(null)
  const [exporting, setExporting] = useState(false)
  const [reconnecting, setReconnecting] = useState(false)
  const [toast, setToast] = useState('')

  const clientRef = useRef(null)
  const currentResponseRef = useRef('')
  const currentToolsRef = useRef([])
  const currentAgentRef = useRef(null)
  const rateLimitTimerRef = useRef(null)
  const toastTimerRef = useRef(null)

  const showToast = (text) => {
    setToast(text)
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current)
    toastTimerRef.current = setTimeout(() => setToast(''), 5000)
  }

  const pushSystemMessage = (text) => {
    setMessages(prev => [...prev, {
      role: 'assistant', text, _system: true,
      agent: { icon: 'ℹ️', name: 'システム', color: '#94a3b8' },
      time: new Date().toLocaleTimeString('ja-JP'),
    }])
  }

  const refreshHealth = async () => {
    try {
      const h = await fetchHealth()
      setServerMode(h.mode || 'unknown')
      setOfficeName(h.office_name || '')
      if (h.office_display) setOfficeDisplay(h.office_display)
      if (h.office_profile) setOfficeProfile(h.office_profile)
      if (h.model) setModel(h.model)
    } catch (e) {
      console.error('health取得失敗:', e)
    }
  }

  // 初期化
  useEffect(() => {
    const init = async () => {
      try {
        const [agentsData, actionsData, healthData] = await Promise.all([
          fetchAgents().catch(() => []),
          fetchQuickActions().catch(() => []),
          fetchHealth().catch(() => ({ status: 'error', mode: 'unknown' })),
        ])
        setAgents(Array.isArray(agentsData) ? agentsData : [agentsData].filter(Boolean))
        setQuickActions(actionsData)
        setServerMode(healthData.mode || 'unknown')
        setModel(healthData.model || '')
        setOfficeName(healthData.office_name || '')
        setOfficeDisplay(healthData.office_display || '')
        setOfficeProfile(healthData.office_profile || '')
      } catch (e) {
        console.error('初期化エラー:', e)
      }

      const client = new CoworkClient()
      clientRef.current = client

      client.on('connection', (data) => setConnectionStatus(data.status))

      // Step 3: agent_detected を category_detected に置換
      client.on('category_detected', (data) => {
        currentAgentRef.current = data.assistant || ASSISTANT
        setLastCategory(data.category || null)
        currentResponseRef.current = ''
        currentToolsRef.current = []
      })

      // Step 3: ツール不足フォールバック
      client.on('tools_expanded', (data) => {
        setAuditLog(prev => [{
          time: new Date().toLocaleTimeString('ja-JP'),
          action: 'ツール拡張再試行',
          agent: ASSISTANT.name,
          detail: `全ツールで再試行: ${data.reason || ''}`,
        }, ...prev].slice(0, 100))
      })

      client.on('tool_use', (data) => {
        currentToolsRef.current = [...currentToolsRef.current, data.tool]
        setMessages(prev => {
          const last = prev[prev.length - 1]
          if (last?.role === 'assistant' && last._streaming) {
            return [...prev.slice(0, -1), { ...last, toolsUsed: [...currentToolsRef.current] }]
          }
          return prev
        })
      })

      client.on('text_delta', (data) => {
        currentResponseRef.current += data.text
        setMessages(prev => {
          const last = prev[prev.length - 1]
          if (last?.role === 'assistant' && last._streaming) {
            return [...prev.slice(0, -1), { ...last, text: currentResponseRef.current }]
          }
          return [...prev, {
            role: 'assistant',
            text: currentResponseRef.current,
            agent: currentAgentRef.current,
            toolsUsed: currentToolsRef.current,
            time: new Date().toLocaleTimeString('ja-JP'),
            _streaming: true,
          }]
        })
      })

      client.on('text_done', (data) => {
        setLoading(false)
        setRateLimitWait(null)
        setMessages(prev => {
          const last = prev[prev.length - 1]
          if (last?.role === 'assistant' && last._streaming) {
            return [...prev.slice(0, -1), {
              ...last,
              text: data.full_text,
              toolsUsed: data.tools_used || [],
              agent: data.agent || last.agent,
              _streaming: false,
            }]
          }
          return prev
        })
      })

      // Step 4B: 承認要求 → ダイアログ表示（入力を無効化）
      client.on('approval_request', (data) => {
        setApprovalReq({
          request_id: data.request_id,
          tool: data.tool,
          input: data.input,
          office_name: data.office_name,
          // 修正3: 科目名/税区分名の解決マップ（無ければ null → ダイアログはID表示）
          name_map: data.name_map || null,
        })
      })

      // Step 4B: 承認結果 → ダイアログを閉じ、チャットに反映
      client.on('approval_resolved', (data) => {
        setApprovalReq(null)
        const label = data.reason === 'approved' ? '✅ 承認済み: 書き込みを実行しました。'
          : data.reason === 'timeout' ? '⏱️ タイムアウト: 承認されなかったため書き込みは実行していません。'
          : '🚫 却下: 書き込みは実行していません。'
        pushSystemMessage(label)
      })

      client.on('error', (data) => {
        setLoading(false)
        setRateLimitWait(null)
        // 未接続/不一致はバナー用モードに連動
        if (data.error_code === 'mcp_disconnected') setServerMode('disconnected')
        else if (data.error_code === 'office_mismatch') setServerMode('office_mismatch')
        setApprovalReq(null)
        setMessages(prev => [...prev, {
          role: 'assistant',
          text: `⚠️ ${data.message}`,
          agent: currentAgentRef.current || { icon: '❌', name: 'エラー', color: '#dc2626' },
          time: new Date().toLocaleTimeString('ja-JP'),
        }])
      })

      client.on('audit_log', (data) => {
        setAuditLog(prev => [data.entry, ...prev].slice(0, 100))
      })

      // Step 2: 使用量メーター
      client.on('usage_update', (data) => {
        if (typeof data.input_60s === 'number') setUsage60s(data.input_60s)
        if (typeof data.limit === 'number') setUsageLimit(data.limit)
        if (typeof data.cache_read_60s === 'number') setCacheRead60s(data.cache_read_60s)
      })

      // Step 2: レート制限待機バナー
      client.on('rate_limit_wait', (data) => {
        const sec = Number(data.retry_after) || 0
        setRateLimitWait(sec)
        if (rateLimitTimerRef.current) clearTimeout(rateLimitTimerRef.current)
        rateLimitTimerRef.current = setTimeout(() => setRateLimitWait(null), (sec + 1) * 1000)
      })

      try {
        await client.connect()
      } catch (e) {
        console.error('WebSocket接続失敗:', e)
        setConnectionStatus('error')
      }
    }

    init()
    return () => {
      clientRef.current?.disconnect()
      if (rateLimitTimerRef.current) clearTimeout(rateLimitTimerRef.current)
      if (toastTimerRef.current) clearTimeout(toastTimerRef.current)
    }
  }, [])

  const handleSend = (text) => {
    const msg = text || input.trim()
    if (!msg || loading || connectionStatus !== 'connected' || approvalReq) return
    setInput('')
    setMessages(prev => [...prev, {
      role: 'user', text: msg, time: new Date().toLocaleTimeString('ja-JP')
    }])
    setLoading(true)
    clientRef.current?.sendMessage(msg)
  }

  // Step 4B: 承認/却下
  const handleApprove = (id) => clientRef.current?.sendApprovalResponse(id, true)
  const handleReject = (id) => clientRef.current?.sendApprovalResponse(id, false)

  // Step 4B: 履歴エクスポート
  const handleExport = async () => {
    if (exporting) return
    setExporting(true)
    try {
      const res = await exportHistory({})
      if (res && res.files) {
        const names = (Array.isArray(res.files) ? res.files : [res.files])
          .map(f => String(f).split(/[\\/]/).pop()).join(' / ')
        showToast(`エクスポート完了: ${names}（${res.session_count ?? '?'}セッション）`)
      } else if (res && res.error) {
        showToast(`エクスポート失敗: ${res.error}`)
      } else {
        showToast('エクスポートを実行しました。')
      }
    } catch (e) {
      showToast(`エクスポート失敗: ${e.message || e}`)
    } finally {
      setExporting(false)
    }
  }

  // Step 4B: 再接続
  const handleReconnect = async () => {
    if (reconnecting) return
    setReconnecting(true)
    try {
      const res = await reconnectMfc()
      if (res.ok) {
        setServerMode(res.mode || 'mcp')
        if (res.office_name) setOfficeName(res.office_name)
        showToast(`再接続: モード=${res.mode}`)
      } else {
        setServerMode('disconnected')
        showToast(`再接続に失敗しました: ${res.message || ''}`)
      }
    } catch (e) {
      showToast(`再接続に失敗しました: ${e.message || e}`)
    } finally {
      setReconnecting(false)
      refreshHealth()
    }
  }

  // Step 4B: 再認可（ブラウザで認可画面が開く）
  const handleReauthorize = async () => {
    if (reconnecting) return
    showToast('ブラウザで認可画面が開きます。MFクラウドでログイン・事業者を選択してください。')
    setReconnecting(true)
    try {
      const res = await reauthorizeMfc()
      if (res.ok) {
        setServerMode(res.mode || 'mcp')
        if (res.office_name) setOfficeName(res.office_name)
        showToast(`再認可完了: モード=${res.mode}`)
      } else {
        setServerMode('disconnected')
        showToast(`再認可に失敗しました: ${res.message || ''}`)
      }
    } catch (e) {
      showToast(`再認可に失敗しました: ${e.message || e}`)
    } finally {
      setReconnecting(false)
      refreshHealth()
    }
  }

  const pendingApproval = approvalReq != null
  const theme = headerTheme(officeProfile)

  return (
    <div style={{ display: 'flex', height: '100vh', width: '100%', background: '#0a0f1e', overflow: 'hidden' }}>

      {/* === サイドパネル === */}
      <SidePanel
        activeTab={sidePanel}
        onTab={setSidePanel}
        assistant={ASSISTANT}
        categoryLabels={CATEGORY_LABELS}
        agents={agents}
        auditLog={auditLog}
        connectionStatus={connectionStatus}
        serverMode={serverMode}
        onExport={handleExport}
        exporting={exporting}
      />

      {/* === メインチャットエリア === */}
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0 }}>
        {/* ヘッダー（Step 5-1: 事業者バインディングを常時大きく表示・profile別に配色） */}
        <div style={{ padding: '14px 24px', borderBottom: `1px solid ${theme.border}`, background: theme.background, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, minWidth: 0 }}>
            <span style={{ fontSize: 20 }}>{ASSISTANT.icon}</span>
            <div style={{ minWidth: 0 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ fontSize: 14, fontWeight: 600, color: '#f1f5f9' }}>{ASSISTANT.name}</span>
                {lastCategory && (
                  <span style={{
                    padding: '1px 8px', borderRadius: 10, fontSize: 10, fontWeight: 600,
                    background: `${ASSISTANT.color}18`, color: ASSISTANT.color, border: `1px solid ${ASSISTANT.color}30`,
                  }}>
                    {CATEGORY_LABELS[lastCategory] || lastCategory}
                  </span>
                )}
              </div>
              <div style={{ fontSize: 11, color: theme.subtext }}>自然言語で指示 → MFクラウドのデータに直接アクセス</div>
            </div>
          </div>

          {/* 事業者バインディング表示（常時・大きく）。法人=琥珀系 / 実験用=紫系 で誤操作を防止 */}
          {officeDisplay && (
            <div style={{
              display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 2,
              padding: '5px 18px', borderRadius: 12,
              background: theme.badgeBg, border: `1.5px solid ${theme.badgeBorder}`,
              boxShadow: officeProfile === 'corporate' ? '0 0 0 2px #f59e0b22' : 'none',
            }}>
              <span style={{ fontSize: 17, fontWeight: 800, color: theme.badgeColor, whiteSpace: 'nowrap' }}>
                {officeDisplay}
              </span>
              {officeProfile === 'corporate' && (
                <span style={{ fontSize: 9, fontWeight: 700, color: '#fca5a5', letterSpacing: 1 }}>
                  法人アカウント・操作注意
                </span>
              )}
              {officeProfile && officeProfile !== 'corporate' && officeProfile !== 'personal' && (
                <span style={{ fontSize: 9, fontWeight: 700, color: '#c4b5fd', letterSpacing: 1 }}>
                  実験用プロファイル
                </span>
              )}
            </div>
          )}

          <div style={{ display: 'flex', gap: 8 }}>
            <div style={{ padding: '4px 10px', borderRadius: 20, fontSize: 10, fontWeight: 600, background: '#22c55e18', color: '#22c55e', border: '1px solid #22c55e30' }}>
              Draft & Approve
            </div>
            <button onClick={() => { setMessages([]); clientRef.current?.clearHistory() }} style={{
              padding: '4px 10px', borderRadius: 20, fontSize: 10, fontWeight: 600,
              background: '#1e293b', color: '#94a3b8', border: '1px solid #334155', cursor: 'pointer'
            }}>リセット</button>
          </div>
        </div>

        {/* ステータスバー（モデル名・使用量メーター・レート制限待機） */}
        <StatusBar model={model} input60s={usage60s} limit={usageLimit} cacheRead60s={cacheRead60s} rateLimitWait={rateLimitWait} />

        {/* Step 4B: 未接続/事業者不一致バナー */}
        {(serverMode === 'disconnected' || serverMode === 'office_mismatch') && (
          <ConnectionBanner
            mode={serverMode}
            officeName={officeName}
            reconnecting={reconnecting}
            onReconnect={handleReconnect}
            onReauthorize={handleReauthorize}
          />
        )}

        {/* メッセージ一覧＋入力欄 */}
        <ChatArea
          messages={messages}
          loading={loading}
          quickActions={quickActions}
          input={input}
          setInput={setInput}
          onSend={handleSend}
          connectionStatus={connectionStatus}
          inputDisabled={pendingApproval}
          disabledNote={pendingApproval ? '承認待機中です。ダイアログで承認または却下してください。' : ''}
        />
      </div>

      {/* Step 4B: 承認ダイアログ
          修正1-②: key={request_id} で新規承認要求ごとに強制 remount し、
          前回の「送信中」フラグ持ち越しによる固着を根絶する。 */}
      <ApprovalDialog
        key={approvalReq?.request_id || 'no-approval'}
        request={approvalReq}
        onApprove={handleApprove}
        onReject={handleReject}
      />

      {/* Step 4B: トースト */}
      {toast && (
        <div style={{
          position: 'fixed', bottom: 24, left: '50%', transform: 'translateX(-50%)', zIndex: 1100,
          padding: '10px 18px', borderRadius: 10, fontSize: 12, fontWeight: 600,
          background: '#1e293b', color: '#e2e8f0', border: '1px solid #334155',
          boxShadow: '0 8px 24px rgba(0,0,0,0.4)', maxWidth: '80vw',
        }}>{toast}</div>
      )}

      <style>{`
        @keyframes pulse {
          0%, 100% { opacity: 0.3; transform: scale(0.8); }
          50% { opacity: 1; transform: scale(1.2); }
        }
        textarea::placeholder { color: #475569; }
      `}</style>
    </div>
  )
}

// ======================================================================
// Step 5-1: ヘッダー配色テーマ（事業者プロファイル別）
//   personal（通常）: 現行の紺系
//   corporate（法人）: 琥珀〜オレンジ系（誤操作防止で明確に区別）
//   その他（一時検証用プロファイル等）: 紫系（第3色）
// ======================================================================
function headerTheme(profile) {
  if (profile === 'corporate') {
    return {
      background: 'linear-gradient(90deg, #78350f 0%, #b45309 100%)',
      border: '#f59e0b',
      subtext: '#fde68a',
      badgeBg: '#7c2d12',
      badgeColor: '#fef3c7',
      badgeBorder: '#fbbf24',
    }
  }
  if (profile && profile !== 'personal') {
    return {
      background: 'linear-gradient(90deg, #4c1d95 0%, #6d28d9 100%)',
      border: '#a78bfa',
      subtext: '#ddd6fe',
      badgeBg: '#3b0764',
      badgeColor: '#ede9fe',
      badgeBorder: '#a78bfa',
    }
  }
  // personal（通常）
  return {
    background: '#0f172a',
    border: '#1e293b',
    subtext: '#64748b',
    badgeBg: '#1e293b',
    badgeColor: '#e2e8f0',
    badgeBorder: '#334155',
  }
}

// ======================================================================
// 未接続 / 事業者不一致バナー（Step 4B）
// ======================================================================
function ConnectionBanner({ mode, officeName, reconnecting, onReconnect, onReauthorize }) {
  if (mode === 'office_mismatch') {
    return (
      <div style={{
        display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap',
        padding: '10px 24px', background: '#7c2d1233', borderBottom: '1px solid #f59e0b55',
        fontSize: 12, color: '#fcd34d',
      }}>
        <span style={{ fontWeight: 700 }}>⚠️ 事業者不一致</span>
        <span style={{ color: '#fde68a' }}>
          起動プロファイルとトークンの事業者が一致しません。
          {officeName ? `（接続先: ${officeName}）` : ''}
          設定（OFFICE_PROFILE / トークン）を確認してください。
        </span>
      </div>
    )
  }
  // disconnected
  return (
    <div style={{
      display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap',
      padding: '10px 24px', background: '#7f1d1d33', borderBottom: '1px solid #dc262655',
      fontSize: 12, color: '#fca5a5',
    }}>
      <span style={{ fontWeight: 700 }}>🔌 MFクラウド未接続</span>
      <span style={{ color: '#fecaca' }}>MFクラウド会計に接続されていません。再接続または再認可を行ってください。</span>
      <div style={{ display: 'flex', gap: 8, marginLeft: 'auto' }}>
        <button onClick={onReconnect} disabled={reconnecting} style={{
          padding: '5px 14px', borderRadius: 8, fontSize: 11, fontWeight: 600,
          background: '#1e293b', color: '#38bdf8', border: '1px solid #334155',
          cursor: reconnecting ? 'default' : 'pointer', opacity: reconnecting ? 0.6 : 1,
        }}>{reconnecting ? '処理中...' : '再接続'}</button>
        <button onClick={onReauthorize} disabled={reconnecting} style={{
          padding: '5px 14px', borderRadius: 8, fontSize: 11, fontWeight: 600,
          background: '#1e293b', color: '#fbbf24', border: '1px solid #78350f',
          cursor: reconnecting ? 'default' : 'pointer', opacity: reconnecting ? 0.6 : 1,
        }}>再認可</button>
      </div>
    </div>
  )
}
