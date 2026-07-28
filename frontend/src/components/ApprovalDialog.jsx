import { useState, useEffect } from 'react'

/**
 * ApprovalDialog - Draft & Approve 承認ダイアログ（Phase 4 Step 4B / 修正1・3）
 *
 * バックエンドの書き込みインターセプト（agents.py）から届く
 *   {"type":"approval_request","request_id","tool","input","office_name","name_map"}
 * を受けてモーダル表示する。承認/却下を押すと親が approval_response を送信する。
 *
 * props:
 *   request       : approval_request イベント本体（null なら非表示）
 *   onApprove(id) : 承認ボタン
 *   onReject(id)  : 却下ボタン
 *
 * 【修正1】送信中フラグ固着の解消:
 *   - 親側で key={request_id} を付けて新規要求ごとに本コンポーネントを remount する
 *     ことを推奨（最も確実）。加えて本体でも request_id 変化時に内部状態を初期化する
 *     二重防御を入れている。これにより「1回目却下→2回目のダイアログが最初から
 *     『送信中…』でクリック不能」になる不具合を解消する。
 *   - フッターに「閉じる（却下扱い）」ボタンを追加し、万一固着しても脱出できるようにする
 *     （approved=false を送って閉じる）。
 */
export default function ApprovalDialog({ request, onApprove, onReject }) {
  const [showRaw, setShowRaw] = useState(false)
  const [submitting, setSubmitting] = useState(false)

  // request_id を安全に取り出す（request が null でもフックは常に同じ順序で呼ぶ）
  const requestId = request?.request_id

  // 【修正1-②】新しい approval_request（request_id 変化）を受けたら内部状態を完全初期化。
  // key remount と併用しても無害（belt-and-suspenders）。request が null→値 でも発火する。
  useEffect(() => {
    setSubmitting(false)
    setShowRaw(false)
  }, [requestId])

  if (!request) return null

  const { request_id, tool, input, office_name, name_map } = request
  const rawJson = safeStringify(input)

  const handle = (approved) => {
    if (submitting) return
    setSubmitting(true)
    if (approved) onApprove?.(request_id)
    else onReject?.(request_id)
  }

  // 【修正1-③】「閉じる（却下扱い）」: 送信中でも押せる脱出用。却下応答を送って閉じる。
  const handleEscapeClose = () => {
    onReject?.(request_id)
  }

  return (
    <div style={overlay}>
      <div style={panel}>
        {/* ヘッダー */}
        <div style={{ padding: '18px 22px 14px', borderBottom: '1px solid #1e293b' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 }}>
            <span style={{ fontSize: 22 }}>📝</span>
            <div style={{ fontSize: 16, fontWeight: 700, color: '#f1f5f9' }}>
              書き込みの承認が必要です
            </div>
          </div>
          {/* 登録先事業者を太字・目立つ色で表示 */}
          <div style={{
            display: 'flex', alignItems: 'center', gap: 8,
            padding: '10px 12px', borderRadius: 10,
            background: '#7c2d1220', border: '1px solid #f59e0b55',
          }}>
            <span style={{ fontSize: 12, color: '#fcd34d' }}>登録先事業者</span>
            <span style={{ fontSize: 15, fontWeight: 800, color: '#fbbf24' }}>
              {office_name || '（事業者名不明）'}
            </span>
          </div>
          <div style={{ marginTop: 10, display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 11, color: '#64748b' }}>ツール</span>
            <span style={{
              padding: '2px 8px', borderRadius: 6, fontSize: 11, fontWeight: 600,
              background: '#1e293b', color: '#38bdf8', border: '1px solid #334155',
            }}>{tool}</span>
          </div>
        </div>

        {/* 本体: 仕訳内容 */}
        <div style={{ padding: '16px 22px', overflowY: 'auto', flex: 1 }}>
          {renderInput(tool, input, name_map)}

          {/* 生JSON 折りたたみ */}
          <div style={{ marginTop: 14 }}>
            <button
              onClick={() => setShowRaw(v => !v)}
              style={{
                background: 'transparent', border: 'none', cursor: 'pointer',
                color: '#64748b', fontSize: 11, padding: 0,
              }}
            >
              {showRaw ? '▼' : '▶'} 生JSONを{showRaw ? '隠す' : '表示'}
            </button>
            {showRaw && (
              <pre style={{
                marginTop: 6, padding: '10px 12px', borderRadius: 8,
                background: '#0b1220', border: '1px solid #1e293b',
                color: '#94a3b8', fontSize: 11, lineHeight: 1.5,
                overflowX: 'auto', whiteSpace: 'pre-wrap', wordBreak: 'break-word',
              }}>{rawJson}</pre>
            )}
          </div>
        </div>

        {/* フッター: 注記 + ボタン */}
        <div style={{ padding: '12px 22px 18px', borderTop: '1px solid #1e293b' }}>
          <div style={{ fontSize: 10, color: '#64748b', marginBottom: 12, lineHeight: 1.5 }}>
            承認するとこの内容で書き込みが実行されます。却下すると実行されません。
            5分間応答が無い場合はサーバー側で自動的に却下されます。
          </div>
          <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
            {/* 【修正1-③】脱出用: 送信中でも押せる。却下扱いで閉じる。 */}
            <button
              onClick={handleEscapeClose}
              style={{
                padding: '9px 16px', borderRadius: 10, fontSize: 13, fontWeight: 600,
                background: 'transparent', color: '#94a3b8', border: '1px solid #334155',
                cursor: 'pointer', marginRight: 'auto',
              }}
              title="ダイアログを閉じます（却下として扱われ、書き込みは実行されません）"
            >閉じる（却下扱い）</button>
            <button
              onClick={() => handle(false)}
              disabled={submitting}
              style={{
                padding: '9px 20px', borderRadius: 10, fontSize: 13, fontWeight: 600,
                background: '#1e293b', color: '#f87171', border: '1px solid #7f1d1d',
                cursor: submitting ? 'default' : 'pointer', opacity: submitting ? 0.6 : 1,
              }}
            >却下</button>
            <button
              onClick={() => handle(true)}
              disabled={submitting}
              style={{
                padding: '9px 24px', borderRadius: 10, fontSize: 13, fontWeight: 700,
                background: submitting ? '#334155' : 'linear-gradient(135deg, #16a34a, #22c55e)',
                color: '#fff', border: 'none',
                cursor: submitting ? 'default' : 'pointer',
              }}
            >{submitting ? '送信中...' : '承認して実行'}</button>
          </div>
        </div>
      </div>
    </div>
  )
}

// ======================================================================
// 入力内容のレンダリング
// ======================================================================

const JOURNAL_TOOL = /journal|journalize/i

function renderInput(tool, input, nameMap) {
  if (input == null || typeof input !== 'object') {
    return <div style={{ fontSize: 12, color: '#94a3b8' }}>入力データがありません。</div>
  }
  // 仕訳系ツール（postJournals / putJournals / postTransactionJournalize）は
  // 借方/貸方・金額・税区分・摘要を整形して表示する。
  if (JOURNAL_TOOL.test(tool)) {
    // 【修正3】実キー構造（journal.branches[].debitor/creditor + remark）を優先処理。
    const branched = renderJournalBranches(input, nameMap)
    if (branched) return branched
    // 従来の汎用仕訳テーブル（branches 構造でない未知入力への防御的フォールバック）
    const rendered = renderJournal(input)
    if (rendered) return rendered
  }
  // その他ツールは汎用キー/値テーブル
  return <KeyValueTable obj={input} />
}

// ======================================================================
// 【修正3 / Step 5-4改善】branches 構造の仕訳テーブル（縦積みレイアウト）
//   journal.branches[].debitor / creditor（各 account_id / value / tax_id）
//   摘要: branches[].remark
//   name_map があれば account_id→科目名 / tax_id→税区分名 を「名称(ID)」表示。
//   無ければ ID 表示にフォールバック。
//
//   【表示改善】従来は借方/貸方を横1行7列で並べていたため、科目名が長いと
//   横スクロールが発生し1画面に収まらなかった。1明細=1カードとし、借方/貸方を
//   縦2行に積む「区分/科目/金額/税区分」の4列テーブルへ変更（横スクロール解消・情報欠落なし）。
// ======================================================================
function renderJournalBranches(input, nameMap) {
  // branches は input.journal.branches または input.branches のいずれか
  const journal = (input.journal && typeof input.journal === 'object') ? input.journal : input
  const branches = Array.isArray(journal.branches) ? journal.branches : null
  if (!branches || branches.length === 0) return null

  const accounts = (nameMap && typeof nameMap.accounts === 'object') ? nameMap.accounts : null
  const taxes = (nameMap && typeof nameMap.taxes === 'object') ? nameMap.taxes : null

  // 仕訳日付（journal.*date* / input.*date*）
  const dateVal = pickValue(journal, /date/i) ?? pickValue(input, /date/i)

  return (
    <div>
      {dateVal != null && (
        <div style={{ marginBottom: 10, fontSize: 12 }}>
          <span style={{ color: '#64748b' }}>日付</span>
          <span style={{ marginLeft: 8, color: '#e2e8f0', fontWeight: 600 }}>{String(dateVal)}</span>
        </div>
      )}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {branches.map((b, i) => {
          const br = (b && typeof b === 'object') ? b : {}
          const d = (br.debitor && typeof br.debitor === 'object') ? br.debitor : {}
          const c = (br.creditor && typeof br.creditor === 'object') ? br.creditor : {}
          const hasRemark = br.remark != null && br.remark !== ''
          return (
            <div key={i} style={{
              border: '1px solid #334155', borderRadius: 10, overflow: 'hidden', background: '#0b1220',
            }}>
              {branches.length > 1 && (
                <div style={{ padding: '5px 10px', background: '#1e293b', fontSize: 11, color: '#94a3b8', fontWeight: 600 }}>
                  明細 {i + 1}
                </div>
              )}
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, tableLayout: 'fixed' }}>
                <thead>
                  <tr>
                    <th style={{ ...thStyle, width: '15%' }}>区分</th>
                    <th style={thStyle}>科目</th>
                    <th style={{ ...thStyle, width: '24%', textAlign: 'right' }}>金額</th>
                    <th style={{ ...thStyle, width: '26%' }}>税区分</th>
                  </tr>
                </thead>
                <tbody>
                  <tr style={{ background: '#0f172a' }}>
                    <td style={{ ...tdStyle, color: '#38bdf8', fontWeight: 700 }}>借方</td>
                    <td style={{ ...tdStyle, wordBreak: 'break-word' }}>{resolveName(accounts, d.account_id)}</td>
                    <td style={{ ...tdStyle, textAlign: 'right' }}>{fmtAmount(d.value)}</td>
                    <td style={{ ...tdStyle, wordBreak: 'break-word' }}>{resolveName(taxes, d.tax_id)}</td>
                  </tr>
                  <tr style={{ background: '#131c30' }}>
                    <td style={{ ...tdStyle, color: '#f472b6', fontWeight: 700 }}>貸方</td>
                    <td style={{ ...tdStyle, wordBreak: 'break-word' }}>{resolveName(accounts, c.account_id)}</td>
                    <td style={{ ...tdStyle, textAlign: 'right' }}>{fmtAmount(c.value)}</td>
                    <td style={{ ...tdStyle, wordBreak: 'break-word' }}>{resolveName(taxes, c.tax_id)}</td>
                  </tr>
                </tbody>
              </table>
              {hasRemark && (
                <div style={{ padding: '6px 10px', fontSize: 11, color: '#cbd5e1', borderTop: '1px solid #1e293b', wordBreak: 'break-word' }}>
                  <span style={{ color: '#64748b' }}>摘要: </span>{fmt(br.remark)}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

// name_map があれば「名称 (ID)」、無ければ ID をそのまま表示。未指定は「—」。
function resolveName(map, id) {
  if (id == null || id === '') return '—'
  const key = String(id)
  const name = map ? map[key] : undefined
  return name ? `${name} (${key})` : key
}

function renderJournal(input) {
  // 明細配列を探す（items / journals / details など）
  const itemsKey = Object.keys(input).find(
    k => Array.isArray(input[k]) && input[k].some(v => v && typeof v === 'object')
  )
  const items = itemsKey ? input[itemsKey] : null
  const dateVal = pickValue(input, /date/i)

  // 明細配列が無い単票の場合は、input 自体を1明細として扱う
  const rows = items && items.length > 0 ? items : [input]

  return (
    <div>
      {dateVal != null && (
        <div style={{ marginBottom: 10, fontSize: 12 }}>
          <span style={{ color: '#64748b' }}>日付</span>
          <span style={{ marginLeft: 8, color: '#e2e8f0', fontWeight: 600 }}>{String(dateVal)}</span>
        </div>
      )}
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
          <thead>
            <tr>
              {['借方科目', '借方金額', '貸方科目', '貸方金額', '税区分', '摘要'].map(h => (
                <th key={h} style={thStyle}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((it, i) => {
              const o = (it && typeof it === 'object') ? it : {}
              return (
                <tr key={i} style={{ background: i % 2 === 0 ? '#0f172a' : '#1e293b' }}>
                  <td style={tdStyle}>{fmt(pickValue(o, /debit.*(name|item)|debit_account/i) ?? pickValue(o, /^debit/i))}</td>
                  <td style={{ ...tdStyle, textAlign: 'right' }}>{fmtAmount(pickValue(o, /debit.*(amount|value)/i))}</td>
                  <td style={tdStyle}>{fmt(pickValue(o, /credit.*(name|item)|credit_account/i) ?? pickValue(o, /^credit/i))}</td>
                  <td style={{ ...tdStyle, textAlign: 'right' }}>{fmtAmount(pickValue(o, /credit.*(amount|value)/i))}</td>
                  <td style={tdStyle}>{fmt(pickValue(o, /tax/i))}</td>
                  <td style={tdStyle}>{fmt(pickValue(o, /description|memo|remark|摘要|summary/i))}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

// 汎用キー/値テーブル（ネストは1段まで整形、それ以上はJSON文字列）
function KeyValueTable({ obj }) {
  const entries = Object.entries(obj)
  return (
    <div style={{ overflowX: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
        <tbody>
          {entries.map(([k, v]) => (
            <tr key={k} style={{ borderBottom: '1px solid #1e293b' }}>
              <td style={{ ...tdStyle, color: '#94a3b8', fontWeight: 600, width: '35%', verticalAlign: 'top' }}>{k}</td>
              <td style={{ ...tdStyle, color: '#e2e8f0', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                {v != null && typeof v === 'object' ? safeStringify(v) : String(v)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ======================================================================
// ヘルパー
// ======================================================================

function pickValue(obj, pattern) {
  if (!obj || typeof obj !== 'object') return undefined
  const key = Object.keys(obj).find(k => pattern.test(k))
  return key ? obj[key] : undefined
}

function fmt(v) {
  if (v == null || v === '') return '—'
  if (typeof v === 'object') return safeStringify(v)
  return String(v)
}

function fmtAmount(v) {
  if (v == null || v === '') return '—'
  const n = Number(v)
  if (!Number.isNaN(n) && typeof v !== 'boolean') return n.toLocaleString('ja-JP')
  return String(v)
}

function safeStringify(v) {
  try {
    return JSON.stringify(v, null, 2)
  } catch {
    return String(v)
  }
}

const overlay = {
  position: 'fixed', inset: 0, zIndex: 1000,
  background: 'rgba(2, 6, 23, 0.75)',
  display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 20,
}

const panel = {
  width: 'min(680px, 96vw)', maxHeight: '88vh',
  display: 'flex', flexDirection: 'column',
  background: '#0f172a', borderRadius: 16,
  border: '1px solid #334155', boxShadow: '0 20px 60px rgba(0,0,0,0.6)',
}

const thStyle = {
  padding: '7px 10px', borderBottom: '2px solid #334155', textAlign: 'left',
  fontWeight: 600, color: '#e2e8f0', background: '#1e293b', whiteSpace: 'nowrap',
}

const tdStyle = {
  padding: '6px 10px', borderBottom: '1px solid #1e293b', color: '#cbd5e1',
}
