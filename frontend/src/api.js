/**
 * YaroTech AI Cowork - API Client
 * WebSocket（ストリーミングチャット）+ REST（設定取得）
 */

const API_BASE = '/api'

// ========== Step 5-4: 簡易アクセストークン（LAN公開時の最低限の保護） ==========
// バックエンドで APP_ACCESS_TOKEN が設定されている場合のみ必要。未設定なら素通り。
// 初回に localStorage から読み、無ければ（サーバーが401/1008を返したら）入力を促して保存する。
// 【重要】トークン値は console.log 等に出力しない。
const TOKEN_KEY = 'app_access_token'

function getAppToken() {
  try {
    return localStorage.getItem(TOKEN_KEY) || ''
  } catch {
    return ''
  }
}

function setAppToken(t) {
  try {
    if (t) localStorage.setItem(TOKEN_KEY, t)
    else localStorage.removeItem(TOKEN_KEY)
  } catch {
    /* localStorage 不可環境は無視 */
  }
}

function promptAppToken(message) {
  const t = window.prompt(message || 'アクセストークンを入力してください（LAN公開時の保護）')
  if (t) setAppToken(t.trim())
  return getAppToken()
}

// WS接続先。接続のたびに window.location ベースで組み立て、トークンがあればクエリに付与する。
// （localhost固定ではないため、LAN越しに自PCのbackendへ正しく届く）
function buildWsUrl() {
  const base = `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}/ws/chat`
  const token = getAppToken()
  return token ? `${base}?token=${encodeURIComponent(token)}` : base
}

// トークン付き fetch。401 の場合は一度だけ入力を促して再試行する。
async function authFetch(url, opts = {}) {
  const baseHeaders = opts.headers || {}
  const token = getAppToken()
  const headers = token ? { ...baseHeaders, 'X-App-Token': token } : { ...baseHeaders }
  let resp = await fetch(url, { ...opts, headers })
  if (resp.status === 401) {
    const t = promptAppToken('アクセストークンが必要です。トークンを入力してください。')
    if (t) {
      resp = await fetch(url, { ...opts, headers: { ...baseHeaders, 'X-App-Token': t } })
    }
  }
  return resp
}

export class CoworkClient {
  constructor() {
    this.ws = null
    this.listeners = new Map()
    this.reconnectAttempts = 0
    this.maxReconnectAttempts = 5
    this.connected = false
  }

  /**
   * WebSocket接続
   */
  connect() {
    return new Promise((resolve, reject) => {
      this.ws = new WebSocket(buildWsUrl())

      this.ws.onopen = () => {
        console.log('✅ WebSocket接続完了')
        this.connected = true
        this.reconnectAttempts = 0
        this.emit('connection', { status: 'connected' })
        resolve()
      }

      this.ws.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data)
          this.emit(data.type, data)
          this.emit('any', data)
        } catch (e) {
          console.error('メッセージ解析エラー:', e)
        }
      }

      this.ws.onclose = (ev) => {
        console.log('🔌 WebSocket切断')
        this.connected = false
        this.emit('connection', { status: 'disconnected' })
        // code 1008 = ポリシー違反（サーバーがトークン不一致で拒否）。入力を促して再接続。
        if (ev && ev.code === 1008) {
          promptAppToken('アクセストークンが必要です。トークンを入力してください。')
        }
        this.tryReconnect()
      }

      this.ws.onerror = (err) => {
        console.error('WebSocketエラー:', err)
        this.emit('connection', { status: 'error' })
        reject(err)
      }
    })
  }

  /**
   * 再接続
   */
  tryReconnect() {
    if (this.reconnectAttempts < this.maxReconnectAttempts) {
      this.reconnectAttempts++
      const delay = Math.min(1000 * Math.pow(2, this.reconnectAttempts), 10000)
      console.log(`🔄 再接続試行 ${this.reconnectAttempts}/${this.maxReconnectAttempts} (${delay}ms後)`)
      setTimeout(() => this.connect().catch(() => {}), delay)
    }
  }

  /**
   * メッセージ送信
   */
  sendMessage(text) {
    if (this.ws && this.connected) {
      this.ws.send(JSON.stringify({ type: 'message', text }))
    } else {
      console.error('WebSocket未接続')
    }
  }

  /**
   * 履歴クリア
   */
  clearHistory() {
    if (this.ws && this.connected) {
      this.ws.send(JSON.stringify({ type: 'clear_history' }))
    }
  }

  /**
   * 承認/却下の応答を送信（Draft & Approve）
   * バックエンドの approval_request に対する応答。
   */
  sendApprovalResponse(requestId, approved) {
    if (this.ws && this.connected) {
      this.ws.send(JSON.stringify({
        type: 'approval_response',
        request_id: requestId,
        approved: !!approved,
      }))
    } else {
      console.error('WebSocket未接続: 承認応答を送信できません')
    }
  }

  /**
   * イベントリスナー登録
   */
  on(event, callback) {
    if (!this.listeners.has(event)) {
      this.listeners.set(event, [])
    }
    this.listeners.get(event).push(callback)
    return () => {
      const cbs = this.listeners.get(event)
      const idx = cbs.indexOf(callback)
      if (idx !== -1) cbs.splice(idx, 1)
    }
  }

  /**
   * イベント発火
   */
  emit(event, data) {
    const callbacks = this.listeners.get(event) || []
    callbacks.forEach(cb => cb(data))
  }

  /**
   * 切断
   */
  disconnect() {
    this.maxReconnectAttempts = 0
    if (this.ws) {
      this.ws.close()
    }
  }
}

// ========== REST API ==========

export async function fetchAgents() {
  const resp = await authFetch(`${API_BASE}/agents`)
  return resp.json()
}

export async function fetchQuickActions() {
  const resp = await authFetch(`${API_BASE}/quick-actions`)
  return resp.json()
}

export async function fetchAuditLog(limit = 50) {
  const resp = await authFetch(`${API_BASE}/audit-log?limit=${limit}`)
  return resp.json()
}

export async function fetchHealth() {
  const resp = await authFetch(`${API_BASE}/health`)
  return resp.json()
}

// ---------- 会話履歴（Step 4-6） ----------

export async function fetchHistorySessions(limit = 100) {
  const resp = await authFetch(`${API_BASE}/history/sessions?limit=${limit}`)
  return resp.json()
}

export async function exportHistory(range = {}) {
  const resp = await authFetch(`${API_BASE}/history/export`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(range || {}),
  })
  return resp.json()
}

// ---------- MFクラウド再接続／再認可（Step 4-7） ----------

export async function reconnectMfc() {
  const resp = await authFetch(`${API_BASE}/mfc/reconnect`, { method: 'POST' })
  return resp.json()
}

export async function reauthorizeMfc() {
  const resp = await authFetch(`${API_BASE}/mfc/reauthorize`, { method: 'POST' })
  return resp.json()
}
