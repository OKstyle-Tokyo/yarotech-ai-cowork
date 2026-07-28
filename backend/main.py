"""
YaroTech AI Cowork - FastAPI バックエンドサーバー
Claude 自前エージェントループ + MFクラウド会計 MCP 連携

Phase 4 Step 4:
- 承認ブロック機構（Draft & Approve）: 書き込みは approval_request/approval_response で承認制御
- 事業者ガード: 起動時に接続先事業者をバインド／検証し、不一致なら office_mismatch モード
- 監査ログJSONL永続化 / SQLite会話履歴 / エクスポート
- ナレッジベースフォールバック廃止（未接続時は応答せず再接続導線）
"""
import sys
import io
import re
import json
import logging
import asyncio
from contextlib import asynccontextmanager

# Windows環境でのUnicode出力対応
# line_buffering=True を指定しないと stdout がブロックバッファリングになり、
# 起動バナー等の print 出力がプロセス終了時までフラッシュされず、
# 「起動バナーがシャットダウン時に表示される」不具合の原因となる。
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(
        sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True
    )
    sys.stderr = io.TextIOWrapper(
        sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True
    )

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import oauth
from config import (
    ASSISTANT_INFO, QUICK_ACTIONS, API_HOST, API_PORT, FRONTEND_URL,
    MFC_CA_MCP_URL, MFC_CA_ACCESS_TOKEN, MODEL_MAIN,
    OFFICE_PROFILE, OFFICE_DISPLAY, HISTORY_RETENTION_DAYS,
    CORS_ALLOW_ORIGINS, APP_ACCESS_TOKEN,
    missing_required_settings, office_profiles,
)
from mcp_client import MFCloudMCPClient
from agents import (
    process_message_with_mcp,
    audit_logger,
    ApprovalBroker,
    OfficeGuard,
    classify_office_binding,
)
from audit_persist import read_month as read_audit_month
from history import HistoryStore


# ======================================================================
# アクセスログのトークン伏字化（Step 5 差し戻し対応）
# ======================================================================
# WebSocket 接続はブラウザ仕様上 ?token=<APP_ACCESS_TOKEN> でトークンを渡す。
# uvicorn の標準アクセスログ（HTTP は uvicorn.access、WS 接続は uvicorn.error が
# get_path_with_query_string を使用）は「クエリ込みのパス」を平文でコンソール出力する
# ため、対策しないと WS 接続のたびにトークン値がログへ漏れる。
# 「トークン値はログに一切出さない」保証（app_token_guard のコメント・.env.example に
# 明記）を守るため、アクセスログを全無効化せず
# （ログの有用性を残す）、redaction フィルタで query の token 値のみ *** に置換する。

# `token=<値>` の値部分（& / 空白 / 引用符までの非区切り文字列）を捕捉。
# 大文字小文字を無視し、URL のどの位置でも（?token= でも &token= でも）マッチする。
_TOKEN_REDACT_RE = re.compile(r"(token=)[^&\s\"']*", re.IGNORECASE)


def _redact_token(text: str) -> str:
    """文字列中の token=<値> を token=*** に置換する（値は出力しない）。"""
    return _TOKEN_REDACT_RE.sub(r"\1***", text)


class _AccessLogTokenRedactor(logging.Filter):
    """uvicorn アクセスログ（HTTP/WS）の token クエリ値を伏字化するログフィルタ。

    ログレコードの msg / args（クエリ込みパスは args 内の文字列）を書き換える。
    フォーマット前に適用されるため、最終出力にはトークン値が残らない。
    `token=***` は再マッチしても `token=***` のままで冪等（多重装着でも安全）。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str) and "token=" in record.msg.lower():
                record.msg = _redact_token(record.msg)
            args = record.args
            if isinstance(args, tuple):
                record.args = tuple(
                    _redact_token(a) if isinstance(a, str) else a for a in args
                )
            elif isinstance(args, dict):
                record.args = {
                    k: (_redact_token(v) if isinstance(v, str) else v)
                    for k, v in args.items()
                }
        except Exception:
            # 伏字化の失敗でアプリ／ログ出力自体を止めない（常にレコードは通す）。
            pass
        return True


def install_access_log_redaction() -> None:
    """uvicorn のロガー／ハンドラに token 伏字化フィルタを装着する。

    uvicorn は起動時（Config.configure_logging）に uvicorn.access / uvicorn.error
    ロガーとハンドラを構成する。log_config を書き換えると uvicorn の再構成と競合し
    得るため触らず、アプリ起動後（lifespan 内）に本関数を呼ぶことで、構成済みの
    ロガー／ハンドラへ確実にフィルタを後付けする。

    - HTTP アクセスログ → uvicorn.access ロガー（独自ハンドラ access を持つ）
    - WebSocket 接続ログ → uvicorn.error ロガー（ハンドラを持たず uvicorn の
      default ハンドラへ伝播する）
    ロガー本体（発火元でのフィルタ適用）とハンドラ（伝播先で通る全レコード）の
    双方に装着することで、ロガー跨ぎでも確実に伏字化する。フィルタは冪等なので
    重複装着チェックは同一種別の再追加防止のみ行う。
    """
    redactor = _AccessLogTokenRedactor()
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        lg = logging.getLogger(name)
        if not any(isinstance(f, _AccessLogTokenRedactor) for f in lg.filters):
            lg.addFilter(redactor)
        for handler in lg.handlers:
            if not any(isinstance(f, _AccessLogTokenRedactor) for f in handler.filters):
                handler.addFilter(redactor)


# ======================================================================
# 事業者ガードのバインド／検証（Step 4-4）
# ======================================================================
async def bind_office(app: FastAPI, mcp_client: MFCloudMCPClient) -> None:
    """MCP接続後に currentOffice を実行し、事業者をバインド／検証する。

    - TokenStore の office_id/office_name が空なら今回の値を記録（初回バインド）。
    - 記録済みで一致 → mode="mcp"。OfficeGuard を有効化。
    - 記録済みで不一致 → mode="office_mismatch"。書き込み・応答をブロックする状態にする。
    - currentOffice 取得に失敗しても起動は継続する（記録済み値でガードを構成）。
    """
    try:
        info = await mcp_client.get_current_office()
        cur_id, cur_name = info.get("office_id"), info.get("office_name")
    except Exception as e:
        print(f"   [事業者ガード] currentOffice 取得に失敗: {type(e).__name__}")
        cur_id, cur_name = None, None

    stored_id, stored_name = oauth.load_office_info(OFFICE_PROFILE)
    decision = classify_office_binding(stored_id, stored_name, cur_id, cur_name)

    if decision == "bind":
        # 初回バインド: 今回の接続先を記録
        if cur_id or cur_name:
            try:
                oauth.FileTokenStorage(OFFICE_PROFILE).set_office_info(cur_id, cur_name)
                print(f"   [事業者ガード] 初回バインド: {cur_name or cur_id}")
                audit_logger.add("事業者バインド", "システム",
                                 f"profile={OFFICE_PROFILE} office={cur_name or cur_id}")
            except Exception as e:
                print(f"   [事業者ガード] バインド記録に失敗: {type(e).__name__}")
        app.state.office_mode = "mcp"
        app.state.office_id = cur_id
        app.state.office_name = cur_name
        app.state.office_guard = OfficeGuard(mcp_client, cur_id, cur_name)
    elif decision == "match":
        app.state.office_mode = "mcp"
        app.state.office_id = stored_id
        app.state.office_name = stored_name or cur_name
        app.state.office_guard = OfficeGuard(mcp_client, stored_id, stored_name)
        print(f"   [事業者ガード] 一致OK: {stored_name or stored_id}")
    else:  # mismatch
        app.state.office_mode = "office_mismatch"
        app.state.office_id = cur_id
        app.state.office_name = cur_name
        app.state.office_guard = None
        print("   [事業者ガード] 不一致を検出 → office_mismatch モード")
        print(f"      バインド済み: {stored_name or stored_id} / 接続先: {cur_name or cur_id}")
        audit_logger.add(
            "事業者不一致", "システム",
            f"profile={OFFICE_PROFILE} bound={stored_name or stored_id} "
            f"connected={cur_name or cur_id}",
        )


async def connect_and_bind(app: FastAPI, *, interactive: bool) -> dict:
    """MCP接続（必要なら再認可）→ 事業者バインドを実行し、状態を返す。

    reconnect/reauthorize エンドポイントとライフサイクル起動から共用する。
    """
    # 既存接続を破棄
    old = getattr(app.state, "mcp_client", None)
    if old is not None:
        try:
            await old.disconnect()
        except Exception:
            pass
    app.state.mcp_client = None
    app.state.office_mode = "disconnected"
    app.state.office_guard = None

    if not MFC_CA_MCP_URL:
        raise RuntimeError(
            "MFC_CA_MCP_URL が未設定です。backend/.env.example に記載のURLを "
            "backend/.env へコピーしてください。"
        )

    mcp_client = MFCloudMCPClient(
        server_url=MFC_CA_MCP_URL,
        auth_token=MFC_CA_ACCESS_TOKEN or None,
        office_profile=OFFICE_PROFILE,
        allow_interactive_auth=interactive,
    )
    tools = await mcp_client.connect()
    app.state.mcp_client = mcp_client
    await bind_office(app, mcp_client)
    return {
        "mode": app.state.office_mode,
        "office_name": getattr(app.state, "office_name", None),
        "mcp_tools_count": len(tools),
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    """アプリケーションライフサイクル: MCP接続の初期化・事業者バインド・切断"""
    # アクセスログのトークン伏字化フィルタを装着（uvicorn 構成後のこのタイミングで確実に効く）。
    # WS 接続時に ?token= がアクセスログへ平文出力されるのを防ぐ（値は token=*** に置換）。
    install_access_log_redaction()

    # 既定状態
    app.state.mcp_client = None
    app.state.office_mode = "disconnected"
    app.state.office_id = None
    app.state.office_name = None
    app.state.office_guard = None
    app.state.office_profile = OFFICE_PROFILE
    app.state.office_display = OFFICE_DISPLAY

    # 会話履歴ストア（SQLite）を初期化し、保持期間クリーンアップ（既定で無効）
    history_store = HistoryStore()
    app.state.history_store = history_store
    if HISTORY_RETENTION_DAYS:
        deleted = history_store.apply_retention(HISTORY_RETENTION_DAYS)
        if deleted:
            audit_logger.add("履歴自動削除", "システム",
                             f"保持{HISTORY_RETENTION_DAYS}日超のエクスポート済み{deleted}件を削除")

    # セットアップ診断: 未設定・未認可があれば「何をすればよいか」を先に案内する。
    # （クリーン環境で .env 未編集のまま起動したときに迷わないようにするため）
    setup_problems = missing_required_settings()
    if setup_problems:
        print("=" * 60)
        print("⚠️  セットアップが未完了です（下記を設定してから再起動してください）")
        print("=" * 60)
        for i, msg in enumerate(setup_problems, 1):
            print(f"  {i}. {msg}")
        print("  詳細な手順は README.md の「セットアップ」を参照してください。")
        print("=" * 60)
        sys.stdout.flush()

    # MCP接続＋事業者バインドを試行
    try:
        status = await connect_and_bind(app, interactive=False)
        mcp_client = app.state.mcp_client
        print("=" * 60)
        print("YaroTech AI Cowork サーバー起動")
        print(f"   モード: {app.state.office_mode}")
        print(f"   MCP: mfc_ca ({status['mcp_tools_count']} ツール利用可能)")
        if mcp_client and mcp_client.tools:
            print(f"   ツール: {', '.join(t.name for t in mcp_client.tools[:5])}...")
        print(f"   事業者: {app.state.office_name or '(不明)'}")
        print(f"   フロントエンド: {FRONTEND_URL}")
        print("=" * 60)
        sys.stdout.flush()
    except Exception as e:
        app.state.mcp_client = None
        app.state.office_mode = "disconnected"
        app.state.office_guard = None
        print("=" * 60)
        print("YaroTech AI Cowork サーバー起動")
        print(f"   モード: disconnected（MCP接続失敗）")
        print(f"   MCP接続エラー: {e}")
        print(f"   再接続/再認可は /api/mfc/reconnect · /api/mfc/reauthorize で実行できます。")
        print(f"   フロントエンド: {FRONTEND_URL}")
        print("=" * 60)
        sys.stdout.flush()

    yield

    # 終了時: MCP切断
    mcp_client = getattr(app.state, "mcp_client", None)
    if mcp_client and mcp_client.is_connected:
        await mcp_client.disconnect()
    print("サーバー停止")


app = FastAPI(
    title="YaroTech AI Cowork",
    description="バックオフィスAIエージェント - 自前エージェントループ + MCP",
    version="0.1.0",
    lifespan=lifespan,
)

# Step 5-4: 簡易アクセストークンによる保護（LAN公開時の最低限の防御）。
# APP_ACCESS_TOKEN が設定されている場合のみ有効化し、/api/* へのリクエストに
# ヘッダ X-App-Token またはクエリ ?token= のトークンを必須とする。
# 【重要】トークン値はログ・監査ログに一切出力しない（不一致でも値は記録しない）。
# ※ この後で CORSMiddleware を add するため CORS が最外層となり、401応答にもCORSヘッダが付く。
@app.middleware("http")
async def app_token_guard(request, call_next):
    if APP_ACCESS_TOKEN and request.url.path.startswith("/api"):
        # CORSプリフライト(OPTIONS)は検証対象外
        if request.method != "OPTIONS":
            token = request.headers.get("X-App-Token") or request.query_params.get("token")
            if token != APP_ACCESS_TOKEN:
                return JSONResponse(status_code=401, content={"error": "unauthorized"})
    return await call_next(request)


# CORS設定（Step 5-4: allow_origins を .env の CORS_ALLOW_ORIGINS で上書き可能に）
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOW_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ========== REST API ==========

@app.get("/api/health")
async def health_check():
    """ヘルスチェック。mode: "mcp" | "office_mismatch" | "disconnected"。"""
    mcp_client: MFCloudMCPClient | None = getattr(app.state, "mcp_client", None)
    mcp_connected = mcp_client is not None and mcp_client.is_connected
    mode = getattr(app.state, "office_mode", "disconnected")
    if not mcp_connected:
        mode = "disconnected"
    return {
        "status": "ok",
        "mode": mode,
        "model": MODEL_MAIN,
        "mcp_connected": mcp_connected,
        "mcp_tools_count": len(mcp_client.tools) if mcp_connected else 0,
        "office_name": getattr(app.state, "office_name", None),
        "office_display": getattr(app.state, "office_display", ""),
        "office_profile": getattr(app.state, "office_profile", OFFICE_PROFILE),
        # マルチアカウント: `.env` の OFFICE_PROFILES に列挙したプロファイルと認可状況。
        # 切り替えは `.env` の OFFICE_PROFILE を変更して再起動する（1PC＝1事業者の原則）。
        "office_profiles": office_profiles(),
    }


@app.get("/api/agents")
async def get_agents():
    """アシスタント情報（Step 3: 6エージェント廃止→単一アシスタント）。

    フロント互換のため、旧一覧APIと同じキー（id/name/icon/description/color）を持つ
    単一オブジェクトを返す。カテゴリ分類は裏側（Haikuルーター）で自動的に行われる。
    """
    return ASSISTANT_INFO


@app.get("/api/quick-actions")
async def get_quick_actions():
    """クイックアクション一覧"""
    return QUICK_ACTIONS


@app.get("/api/audit-log")
async def get_audit_log(limit: int = 50, month: str | None = None):
    """監査ログ取得。month=YYYYMM 指定時は永続化JSONLから過去分を読み出す。"""
    if month:
        return read_audit_month(month, limit)
    return audit_logger.get_recent(limit)


@app.get("/api/mcp/tools")
async def get_mcp_tools():
    """MCP接続中のツール一覧"""
    mcp_client: MFCloudMCPClient | None = getattr(app.state, "mcp_client", None)
    if not mcp_client or not mcp_client.is_connected:
        return {"connected": False, "tools": []}
    return {
        "connected": True,
        "tools": mcp_client.get_tool_definitions(),
    }


# ---------- 会話履歴（Step 4-6） ----------

@app.get("/api/history/sessions")
async def get_history_sessions(limit: int = 100):
    """会話履歴セッション一覧を返す。"""
    store: HistoryStore | None = getattr(app.state, "history_store", None)
    if store is None:
        return []
    return store.list_sessions(limit)


@app.post("/api/history/export")
async def post_history_export(payload: dict | None = None):
    """会話履歴を Markdown＋JSON でエクスポートする（期間指定オプション）。

    リクエストボディ（任意）: {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}
    """
    store: HistoryStore | None = getattr(app.state, "history_store", None)
    if store is None:
        return {"error": "history store 未初期化"}
    payload = payload or {}
    start = payload.get("start")
    end = payload.get("end")
    result = store.export(start=start, end=end)
    audit_logger.add(
        "履歴エクスポート", "システム",
        f"files={result['files']} sessions={result['session_count']}",
    )
    return result


# ---------- MFクラウド再接続／再認可（Step 4-7） ----------

@app.post("/api/mfc/reconnect")
async def post_mfc_reconnect():
    """保存済みトークンでMCPへ再接続を試みる（ブラウザは開かない）。"""
    try:
        status = await connect_and_bind(app, interactive=False)
        audit_logger.add("MFC再接続", "システム", f"mode={status['mode']}")
        return {"ok": True, **status}
    except Exception as e:
        app.state.office_mode = "disconnected"
        audit_logger.add("MFC再接続失敗", "システム", type(e).__name__)
        return {"ok": False, "mode": "disconnected", "message": str(e)}


@app.post("/api/mfc/reauthorize")
async def post_mfc_reauthorize():
    """ブラウザで再認可（初回認可フロー）を起動し、MCPへ再接続する。

    backend はローカルPC上で動く前提のため、webbrowser で既定ブラウザが開く。
    コールバックは oauth.py の 8765 ポートで受信する。
    """
    try:
        status = await connect_and_bind(app, interactive=True)
        audit_logger.add("MFC再認可", "システム", f"mode={status['mode']}")
        return {"ok": True, **status}
    except Exception as e:
        app.state.office_mode = "disconnected"
        audit_logger.add("MFC再認可失敗", "システム", type(e).__name__)
        return {"ok": False, "mode": "disconnected", "message": str(e)}


# ========== WebSocket（ストリーミングチャット） ==========

class ConnectionManager:
    """WebSocket接続管理"""

    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self.conversation_histories: dict[str, list[dict]] = {}

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        conn_id = str(id(websocket))
        self.conversation_histories[conn_id] = []
        return conn_id

    def disconnect(self, websocket: WebSocket):
        conn_id = str(id(websocket))
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        self.conversation_histories.pop(conn_id, None)

    def get_history(self, conn_id: str) -> list[dict]:
        return self.conversation_histories.get(conn_id, [])

    def update_history(self, conn_id: str, role: str, content: str):
        if conn_id not in self.conversation_histories:
            self.conversation_histories[conn_id] = []
        self.conversation_histories[conn_id].append({
            "role": role,
            "content": content,
        })


manager = ConnectionManager()


def _mode_error(mode: str) -> dict:
    """未接続／不一致モードのエラーイベントを生成する（フォールバック廃止）。"""
    if mode == "office_mismatch":
        return {
            "type": "error",
            "error_code": "office_mismatch",
            "message": (
                "接続中の事業者がこのPCにバインドされた事業者と一致しません"
                "（事業者不一致）。設定を確認してください。"
            ),
        }
    return {
        "type": "error",
        "error_code": "mcp_disconnected",
        "message": (
            "MFクラウドに接続されていません。再接続または再認可を行ってください。"
        ),
    }


@app.websocket("/ws/chat")
async def websocket_chat(websocket: WebSocket):
    """
    チャット用WebSocket

    クライアント → サーバー:
        {"type": "message", "text": "3月の仕訳を見せて"}
        {"type": "approval_response", "request_id": "...", "approved": true}
        {"type": "clear_history"}

    サーバー → クライアント:
        {"type": "category_detected", "category": "journal", "classified": true, "assistant": {...}}
        {"type": "tool_use", "tool": {"name": "mfc_ca_getJournals"}}
        {"type": "approval_request", "request_id": "...", "tool": "...", "input": {...}, "office_name": "..."}
        {"type": "approval_resolved", "request_id": "...", "approved": true, "reason": "approved"}
        {"type": "tools_expanded", "reason": "..."}
        {"type": "text_delta", "text": "..."}
        {"type": "text_done", "full_text": "...", "tools_used": [...]}
        {"type": "usage_update", "usage": {...}, "input_60s": N}
        {"type": "error", "message": "...", "error_code": "..."}
        {"type": "audit_log", "entry": {...}}
    """
    # Step 5-4: 簡易アクセストークン検証（有効時のみ）。接続クエリ ?token= で照合し、
    # 不一致なら accept せず即 close する（トークン値はログ・監査ログに残さない）。
    if APP_ACCESS_TOKEN:
        if websocket.query_params.get("token") != APP_ACCESS_TOKEN:
            await websocket.close(code=1008)
            return

    conn_id = await manager.connect(websocket)
    audit_logger.add("接続", "システム", f"新しいセッション開始: {conn_id[:8]}")

    broker = ApprovalBroker()
    store: HistoryStore | None = getattr(app.state, "history_store", None)
    session_db_id = (
        store.create_session(office_profile=getattr(app.state, "office_profile", None))
        if store else None
    )

    # 並行送信の競合を避けるロック（監査配信タスク・エージェントタスク・受信ループが共有）
    send_lock = asyncio.Lock()

    async def safe_send(event: dict):
        async with send_lock:
            await websocket.send_text(json.dumps(event, ensure_ascii=False))

    # 監査ログのリアルタイム配信タスク
    log_queue = audit_logger.subscribe()

    async def send_audit_logs():
        try:
            while True:
                entry = await log_queue.get()
                await safe_send({"type": "audit_log", "entry": entry})
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except Exception:
            pass

    log_task = asyncio.create_task(send_audit_logs())
    agent_task: asyncio.Task | None = None

    async def run_agent(user_text: str):
        """1メッセージ分のエージェント処理（承認待機のため別タスクで実行）。"""
        mode = getattr(app.state, "office_mode", "disconnected")
        mcp = getattr(app.state, "mcp_client", None)
        # フォールバック廃止: MCP未接続 or 事業者不一致なら応答せずエラーを返す
        if mode != "mcp" or not (mcp and mcp.is_connected):
            await safe_send(_mode_error(mode if mcp and mcp.is_connected else "disconnected"))
            return

        # 直近履歴（現ユーザー発話は含めない）をコピーで渡す（二重追加防止）
        history = list(manager.get_history(conn_id))
        manager.update_history(conn_id, "user", user_text)
        if session_db_id and store:
            store.add_message(session_db_id, "user", user_text)

        full_response = ""
        async for event in process_message_with_mcp(
            user_message=user_text,
            conversation_history=history,
            mcp_client=mcp,
            approval_broker=broker,
            office_guard=getattr(app.state, "office_guard", None),
        ):
            await safe_send(event)
            if event.get("type") == "text_done":
                full_response = event.get("full_text", "")
            elif event.get("type") == "error" and not event.get("error_code"):
                full_response = event.get("message", "エラー")

        if full_response:
            manager.update_history(conn_id, "assistant", full_response)
            if session_db_id and store:
                store.add_message(session_db_id, "assistant", full_response)

    try:
        while True:
            data = await websocket.receive_text()
            msg = json.loads(data)
            mtype = msg.get("type")

            if mtype == "approval_response":
                # 承認応答は即座に Future を解決（エージェントタスクが待機中）
                request_id = msg.get("request_id")
                approved = bool(msg.get("approved"))
                resolved = broker.resolve(request_id, approved)
                if not resolved:
                    audit_logger.add("承認応答(無効)", "システム",
                                     f"req={str(request_id)[:8]} 対応する待機なし")
                continue

            if mtype == "message":
                user_text = msg.get("text", "").strip()
                if not user_text:
                    continue
                if agent_task and not agent_task.done():
                    await safe_send({
                        "type": "error",
                        "message": "前の処理が進行中です。完了までお待ちください。",
                    })
                    continue
                agent_task = asyncio.create_task(run_agent(user_text))
                continue

            if mtype == "clear_history":
                manager.conversation_histories[conn_id] = []
                await safe_send({"type": "history_cleared"})
                audit_logger.add("履歴クリア", "システム", conn_id[:8])
                continue

    except WebSocketDisconnect:
        audit_logger.add("切断", "システム", f"セッション終了: {conn_id[:8]}")
    except Exception as e:
        audit_logger.add("エラー切断", "システム", str(e))
    finally:
        # 修正2: WS切断時は5分タイマー到達を待たず、未解決の承認を即時却下する。
        # reject_all() が Future を False で解決するため、承認待機中の run_agent タスクの
        # await asyncio.wait_for(...) は直ちに「却下」で解け、書き込みは実行されない
        # （その後 agent_task.cancel() で残処理も確実に停止）。ゾンビ／リークは残さない。
        rejected = broker.reject_all()
        if rejected:
            audit_logger.add(
                "承認待ち自動却下(切断)", "システム",
                f"WS切断により未承認{rejected}件を即時却下（タイムアウト前）sid={conn_id[:8]}",
            )
        if agent_task and not agent_task.done():
            agent_task.cancel()
        log_task.cancel()
        audit_logger.unsubscribe(log_queue)
        manager.disconnect(websocket)


# ========== 起動 ==========

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host=API_HOST,
        port=API_PORT,
        reload=True,
        log_level="info",
    )
