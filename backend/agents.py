"""YaroTech AI Cowork - エージェント管理・オーケストレーター

Step 4 で以下を追加:
- 承認ブロック機構（真の Draft & Approve）: 書き込み系ツール（WRITE_TOOLS）は
  ``ApprovalBroker`` 経由でUI承認を得るまで**物理的に実行しない**。
- 事業者ガード（``OfficeGuard``）: 書き込み前に接続中の事業者を再確認し、
  バインド済み事業者と不一致なら実行をブロックする。
- 監査ログのJSONL永続化（``audit_persist`` と連携）。
"""
import asyncio
import json
import logging
import time
import uuid
from datetime import datetime
from typing import AsyncGenerator, Any, TYPE_CHECKING

if TYPE_CHECKING:
    from mcp_client import MFCloudMCPClient

from config import (
    ASSISTANT_INFO, ORCHESTRATOR_SYSTEM_PROMPT_MCP,
    ANTHROPIC_API_KEY, MODEL_MAIN, RATE_LIMIT_INPUT_TPM,
)
# Step 3: 意図分類ルーター（Haiku）とツールマップ。
# WRITE_TOOLS は Step 4（承認ブロック機構）で使用する。
from router import classify_intent, TOOL_MAP, WRITE_TOOLS
from audit_persist import append_event as _persist_audit_event

logger = logging.getLogger(__name__)

# Anthropic Messages API エンドポイント
ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
# APIに送る会話履歴の上限メッセージ数（レート制限対策・履歴トリム）
MAX_API_MESSAGES = 20
# 429リトライの最大回数
MAX_RATE_LIMIT_RETRIES = 3
# 承認待機のタイムアウト（秒）。5分で却下扱いにする（Step 4-2）。
APPROVAL_TIMEOUT_SEC = 300

# Step 3: ツール不足フォールバック用の擬似ツール名。
# フィルタ済みツールセットに常に付与し、メインエージェントが「現在のツールでは
# 対応できない」と判断したときに呼ばせる。呼ばれたら全ツールセットで1回だけ再試行する。
REQUEST_MORE_TOOLS = "request_additional_tools"
_PSEUDO_TOOL_DEF: dict = {
    "name": REQUEST_MORE_TOOLS,
    "description": (
        "現在利用可能なツールでは対応できない場合に呼ぶ。理由（どのような操作・データが"
        "必要か）を reason に日本語で記述する。これを呼ぶと全ツールセットで自動的に再試行される。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "追加ツールが必要な理由"},
        },
        "required": ["reason"],
    },
}


class AuditLogger:
    """AI監査ログ管理（メモリ保持＋JSONL永続化）。"""

    def __init__(self):
        self.logs: list[dict] = []
        self._listeners: list[asyncio.Queue] = []

    def add(self, action: str, agent: str, detail: str) -> dict:
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "date": datetime.now().strftime("%Y-%m-%d"),
            "action": action,
            "agent": agent,
            "detail": detail[:200],
        }
        self.logs.insert(0, entry)
        # リスナーに通知
        for q in self._listeners:
            q.put_nowait(entry)
        # 永続化（best-effort。失敗してもメモリ版・応答生成は止めない）
        try:
            _persist_audit_event(entry)
        except Exception as e:  # pragma: no cover - 念のための保険
            logger.debug("監査ログ永続化に失敗（%s）", type(e).__name__)
        return entry

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._listeners.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        if q in self._listeners:
            self._listeners.remove(q)

    def get_recent(self, limit: int = 50) -> list[dict]:
        return self.logs[:limit]


# グローバル監査ログ
audit_logger = AuditLogger()


# ======================================================================
# Step 4-2: 承認ブロック機構（ApprovalBroker）
# ======================================================================
class ApprovalBroker:
    """書き込み承認の request_id ↔ Future 対応表（WS接続＝セッション単位で1個）。

    フロー:
      1. エージェントループが書き込みを検知 → ``create()`` で request_id と Future を発行し、
         ``approval_request`` を配信して Future を await する。
      2. main.py のWS受信ループが ``approval_response`` を受け取り ``resolve()`` で Future を解決。
      3. WS切断時は ``reject_all()`` で未解決をすべて却下し、await のリークを防ぐ。
    """

    def __init__(self) -> None:
        self._pending: dict[str, asyncio.Future] = {}

    def create(self) -> tuple[str, asyncio.Future]:
        request_id = uuid.uuid4().hex
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending[request_id] = fut
        return request_id, fut

    def resolve(self, request_id: str, approved: bool) -> bool:
        """承認応答で Future を解決する。解決できたら True。"""
        fut = self._pending.get(request_id)
        if fut is not None and not fut.done():
            fut.set_result(bool(approved))
            return True
        return False

    def discard(self, request_id: str) -> None:
        self._pending.pop(request_id, None)

    def reject_all(self) -> int:
        """未解決の承認をすべて即時却下（WS切断時のリーク防止）。

        Returns:
            却下した（未解決だった）承認の件数。呼び出し側（main.py）は
            0件超のとき監査ログに「切断による自動却下」を記録する。
        """
        count = 0
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_result(False)
                count += 1
        self._pending.clear()
        return count

    def pending_count(self) -> int:
        """未解決（承認待ち）の件数を返す（デバッグ・検証用）。"""
        return sum(1 for f in self._pending.values() if not f.done())


def office_matches(
    bound_id: str | None,
    bound_name: str | None,
    cur_id: str | None,
    cur_name: str | None,
) -> bool:
    """バインド済み事業者と接続中事業者が一致するかを機械的に判定する。

    優先順位: 双方に office_id があれば ID で比較。無ければ名称で比較。
    どちらでも比較できない（確認不能）場合は安全側で **False**（不一致扱い）とする。
    """
    if bound_id and cur_id:
        return str(bound_id) == str(cur_id)
    if bound_name and cur_name:
        return str(bound_name) == str(cur_name)
    return False


def classify_office_binding(
    stored_id: str | None,
    stored_name: str | None,
    cur_id: str | None,
    cur_name: str | None,
) -> str:
    """起動時の事業者バインド判定（Step 4-4）。

    Returns:
        "bind"     : 記録が空 → 今回の値を初回バインドする
        "match"    : 記録済みで接続先と一致 → MCPモード
        "mismatch" : 記録済みで不一致 → office_mismatch モード
    """
    if not stored_id and not stored_name:
        return "bind"
    return "match" if office_matches(stored_id, stored_name, cur_id, cur_name) else "mismatch"


class OfficeGuard:
    """書き込み直前に接続中事業者を再確認する事業者ガード（Step 4-4）。

    起動時にバインド済み（TokenStore記録済み）の事業者ID/名称を保持し、書き込み前に
    ``mfc_ca_currentOffice`` を再実行して一致を確認する。確認に失敗（例外）した場合も
    安全側でブロックする。
    """

    def __init__(
        self,
        mcp_client: "MFCloudMCPClient",
        bound_office_id: str | None,
        bound_office_name: str | None,
    ) -> None:
        self.mcp_client = mcp_client
        self.bound_office_id = bound_office_id
        self.bound_office_name = bound_office_name

    async def verify(self) -> tuple[bool, str | None, str | None]:
        """接続中事業者を取得し (一致?, 現事業者ID, 現事業者名) を返す。

        currentOffice の取得自体に失敗した場合は (False, None, None) を返す
        （＝確認不能につきブロック）。
        """
        try:
            info = await self.mcp_client.get_current_office()
        except Exception as e:
            logger.warning("事業者ガードのcurrentOffice取得に失敗（%s）", type(e).__name__)
            return False, None, None
        cur_id = info.get("office_id")
        cur_name = info.get("office_name")
        matched = office_matches(
            self.bound_office_id, self.bound_office_name, cur_id, cur_name
        )
        return matched, cur_id, cur_name


def _parse_cache_creation(usage: dict) -> int:
    """レスポンス usage から cache_creation（キャッシュ書込）トークンを抽出する。

    Anthropic のレスポンス usage 形式は2通り存在する:
      - フラット形式: ``usage["cache_creation_input_tokens"]``（整数）
      - ネスト形式:   ``usage["cache_creation"]`` = {"ephemeral_5m_input_tokens": N, ...}
    フラット形式を優先し、フラットキーが無い（None）場合のみネスト形式の各値を合算する。
    これにより「初回呼び出しで cache_write が常に0」になる取りこぼしを防ぐ。
    """
    flat = usage.get("cache_creation_input_tokens")
    if flat is not None:
        try:
            return int(flat or 0)
        except (ValueError, TypeError):
            return 0
    nested = usage.get("cache_creation")
    if isinstance(nested, dict):
        total = 0
        for v in nested.values():
            if isinstance(v, (int, float)):
                total += int(v)
        return total
    return 0


class UsageTracker:
    """トークン使用量トラッキング（レート制限メーター用）。

    毎レスポンスの usage を時刻付きで記録し、直近60秒の入力トークン合計を算出する。
    メモリ肥大を防ぐため一定時間より古いレコードは自動的に破棄する。
    """

    # レコード保持時間（秒）。メーターは60秒窓だが余裕を持たせて保持。
    _RETENTION_SEC = 300

    def __init__(self) -> None:
        self.records: list[dict] = []

    def record(self, usage: dict | None) -> dict:
        """1レスポンス分の usage を記録し、記録したエントリを返す。"""
        usage = usage or {}
        entry = {
            "ts": time.time(),
            "input_tokens": int(usage.get("input_tokens", 0) or 0),
            "output_tokens": int(usage.get("output_tokens", 0) or 0),
            "cache_read_input_tokens": int(usage.get("cache_read_input_tokens", 0) or 0),
            # フラット/ネスト両形式に対応（cache_write が常に0になる不具合を修正）
            "cache_creation_input_tokens": _parse_cache_creation(usage),
        }
        self.records.append(entry)
        # 古いレコードを掃除
        cutoff = time.time() - self._RETENTION_SEC
        self.records = [r for r in self.records if r["ts"] >= cutoff]
        return entry

    def input_tokens_last_60s(self) -> int:
        """直近60秒の課金対象入力トークン合計（通常入力＋キャッシュ書込）。

        Anthropic の input TPM レート制限はキャッシュ読取（cache_read）を除外している
        ため、メーターの分子も cache_read を含めない（通常入力＋キャッシュ作成のみ）。
        cache_read は cache_read_last_60s() で別途参考表示する。
        """
        cutoff = time.time() - 60
        return sum(
            r["input_tokens"] + r["cache_creation_input_tokens"]
            for r in self.records
            if r["ts"] >= cutoff
        )

    def cache_read_last_60s(self) -> int:
        """直近60秒のキャッシュ読取トークン合計（参考表示用・レート分子には含めない）。"""
        cutoff = time.time() - 60
        return sum(
            r["cache_read_input_tokens"]
            for r in self.records
            if r["ts"] >= cutoff
        )


# グローバル使用量トラッカー
usage_tracker = UsageTracker()


def _build_system_blocks(prompt: str) -> list[dict]:
    """system プロンプトをプロンプトキャッシング対応のブロック配列へ変換。

    v0.1.1: 先頭に「現在日時」ブロック（キャッシュなし）を置き、本体プロンプトの
    ブロックに cache_control を付与する。日付は毎日変わるため本体とは別ブロックにし、
    大きな本体プロンプトのキャッシュを日付変更で無効化させない。
    また起動時ではなくリクエストごとに現在時刻を再計算するため、サーバーを
    起動しっぱなしで日付をまたいでも正しい「今日」が伝わる。
    """
    now = datetime.now().astimezone()
    today_line = (
        f"現在の日時は {now.strftime('%Y年%m月%d日')}"
        f"（{'月火水木金土日'[now.weekday()]}曜日）{now.strftime('%H:%M')} です。"
        "「今月」「今日」「先月」などの相対的な期間は、この日時を基準に解釈してください。"
    )
    return [
        {"type": "text", "text": today_line},
        {"type": "text", "text": prompt, "cache_control": {"type": "ephemeral"}},
    ]


def _tools_with_cache(tools: list[dict]) -> list[dict]:
    """ツール定義配列の最後のブロックに cache_control を付与（元配列は破壊しない）。

    ツール定義群はリクエストごとに使い回されるため、コピーしてから付与する。
    """
    if not tools:
        return tools
    result = [dict(t) for t in tools]
    result[-1] = {**result[-1], "cache_control": {"type": "ephemeral"}}
    return result


def _filter_tool_defs(all_tools: list[dict], category: str) -> list[dict]:
    """カテゴリの TOOL_MAP に含まれるツール定義のみを抽出する（Step 3）。

    TOOL_MAP に未知のツール名があっても、実際に MCP から取得できたツールのみを返す
    （綴りミスや将来のツール増減に対して安全）。
    """
    allowed = set(TOOL_MAP.get(category, []))
    return [t for t in all_tools if t.get("name") in allowed]


def _trim_messages(messages: list[dict], max_messages: int = MAX_API_MESSAGES) -> list[dict]:
    """APIに送る会話履歴を直近 max_messages 件に制限する（内部保持の全履歴は変更しない）。

    tool_use / tool_result のペアが泣き別れにならないよう境界を調整する。
    先頭が「tool_result を含む user メッセージ」または「user 以外のロール」の場合、
    有効なターン開始（tool_result を含まない user メッセージ）まで境界を前に戻す。
    """
    if len(messages) <= max_messages:
        return messages

    def _has_tool_result(m: dict) -> bool:
        content = m.get("content")
        return isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
        )

    start = len(messages) - max_messages
    # 有効なターン開始位置まで境界を前方（過去方向）に戻す
    while start > 0 and (
        messages[start].get("role") != "user" or _has_tool_result(messages[start])
    ):
        start -= 1
    return messages[start:]


def _parse_retry_after(resp: Any, attempt: int) -> float:
    """429レスポンスの待機秒数を決定する。retry-after ヘッダを優先し、無ければ指数バックオフ。"""
    header = None
    try:
        header = resp.headers.get("retry-after")
    except Exception:
        header = None
    if header:
        try:
            # 秒数指定のみサポート（HTTP-date形式は指数バックオフにフォールバック）
            return max(0.0, float(int(header)))
        except (ValueError, TypeError):
            pass
    # 指数バックオフ: 2, 4, 8 ... 秒（上限30秒）
    return float(min(2 ** (attempt + 1), 30))


async def _post_with_retry(
    client: Any,
    payload: dict,
    api_key: str,
    agent_name: str,
) -> AsyncGenerator[dict, None]:
    """Anthropic Messages API を 429 自動リトライ付きでPOSTする。

    リトライ待機中は {"type": "rate_limit_wait", "retry_after": N} を yield し、
    最終的にレスポンス JSON を {"__result__": data} として yield する（内部用キー）。
    """
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        resp = await client.post(ANTHROPIC_API_URL, headers=headers, json=payload)
        if resp.status_code == 429 and attempt < MAX_RATE_LIMIT_RETRIES:
            retry_after = _parse_retry_after(resp, attempt)
            audit_logger.add(
                "レート制限待機",
                agent_name,
                f"429検出。{retry_after:.0f}秒待機（{attempt + 1}/{MAX_RATE_LIMIT_RETRIES}）",
            )
            yield {"type": "rate_limit_wait", "retry_after": retry_after}
            await asyncio.sleep(retry_after)
            continue
        yield {"__result__": resp.json()}
        return


def _usage_update_event(usage: dict | None, agent_name: str) -> dict:
    """usage を記録し、監査ログに残したうえで usage_update イベントを生成する。"""
    entry = usage_tracker.record(usage)
    input_60s = usage_tracker.input_tokens_last_60s()
    cache_read_60s = usage_tracker.cache_read_last_60s()
    # 監査ログには従来どおり全フィールドを記録する
    audit_logger.add(
        "トークン使用量",
        agent_name,
        f"in={entry['input_tokens']} out={entry['output_tokens']} "
        f"cache_read={entry['cache_read_input_tokens']} "
        f"cache_write={entry['cache_creation_input_tokens']} / 60s入力={input_60s}",
    )
    return {
        "type": "usage_update",
        "usage": entry,
        "input_60s": input_60s,
        # cache_read はレート分子から除外し、参考表示用に別フィールドで配信
        "cache_read_60s": cache_read_60s,
        "limit": RATE_LIMIT_INPUT_TPM,
    }


# === Phase 2/4: MCP接続モード（Step 3: 単一アシスタント＋Haiku意図分類） ===

# メインエージェントの表示名（監査ログ用）。UIには ASSISTANT_INFO を配信する。
_ASSISTANT_NAME = ASSISTANT_INFO["name"]


async def _run_mcp_loop(
    client: Any,
    mcp_client: "MFCloudMCPClient",
    system_blocks: list[dict],
    base_messages: list[dict],
    tools: list[dict],
    api_key: str,
    pseudo_enabled: bool,
    approval_broker: "ApprovalBroker | None" = None,
    office_guard: "OfficeGuard | None" = None,
) -> AsyncGenerator[dict, None]:
    """1回分のエージェントループを実行し、イベントを yield する。

    内部制御用イベント（呼び出し側が消費して外部へは流さない）:
      - ``{"type": "__expand_requested__", "reason": ...}``:
        擬似ツール request_additional_tools が呼ばれた（＝全ツールで再試行が必要）。即終了。
      - ``{"type": "__done__", "full_text": ..., "tools_used": [...], "error": bool}``:
        通常完了（またはエラー完了）。呼び出し側が最終テキストを取り出す。

    書き込み系ツール（WRITE_TOOLS）は実行前に事業者ガード＋承認ブロックを通す。
    未承認・却下・タイムアウト・事業者不一致の書き込みは物理的に実行されない。
    """
    messages = list(base_messages)
    tools_used: list[dict] = []

    for _loop_count in range(10):  # 無限ループ防止
        payload = {
            "model": MODEL_MAIN,
            "max_tokens": 4096,
            "system": system_blocks,
            # 直近メッセージのみ送信（トリム。tool_use/tool_resultのペアは維持）
            "messages": _trim_messages(messages),
            "tools": tools,
        }
        data = None
        async for ev in _post_with_retry(client, payload, api_key, _ASSISTANT_NAME):
            if "__result__" in ev:
                data = ev["__result__"]
            else:
                yield ev  # rate_limit_wait を中継

        # 使用量トラッキング＋メーター配信（毎レスポンス後）
        yield _usage_update_event(data.get("usage") if data else None, _ASSISTANT_NAME)

        if not data or "error" in data:
            msg = (
                f"API エラー: {data['error'].get('message', str(data['error']))}"
                if data and "error" in data else "API応答が取得できませんでした。"
            )
            yield {"type": "error", "message": msg}
            yield {"type": "__done__", "full_text": "", "tools_used": tools_used, "error": True}
            return

        # レスポンスを処理
        tool_use_blocks: list[dict] = []
        text_parts: list[str] = []
        for block in data.get("content", []):
            if block["type"] == "text":
                text_parts.append(block["text"])
                yield {"type": "text_delta", "text": block["text"]}
            elif block["type"] == "tool_use":
                tool_use_blocks.append(block)

        # 擬似ツール呼び出しを検知したら即座に再試行を要求（実行はしない）
        if pseudo_enabled:
            for tb in tool_use_blocks:
                if tb.get("name") == REQUEST_MORE_TOOLS:
                    reason = (tb.get("input") or {}).get("reason", "")
                    yield {"type": "__expand_requested__", "reason": reason}
                    return

        stop_reason = data.get("stop_reason", "")

        # tool_use がなければ完了
        if not tool_use_blocks or stop_reason == "end_turn":
            yield {
                "type": "__done__",
                "full_text": "".join(text_parts),
                "tools_used": tools_used,
                "error": False,
            }
            return

        # tool_use があれば実行して結果を返す
        messages.append({"role": "assistant", "content": data["content"]})
        tool_results: list[dict] = []
        for tb in tool_use_blocks:
            name = tb["name"]
            tinput = tb.get("input", {})
            tool_use_id = tb["id"]
            tools_used.append({"name": name, "input": tinput})
            yield {"type": "tool_use", "tool": {"name": name}}
            # 監査ログ: 書き込み系（WRITE_TOOLS）は入力を全文記録する（tax_id 不反映等の
            # 事後調査のため。入力に税区分ID・科目ID・金額のみを含み、トークン等の秘密は
            # この経路に流れない）。読み取り系はツール名のみ記録しトークンを節約する。
            if name in WRITE_TOOLS:
                audit_logger.add(
                    "MCP ツール実行",
                    _ASSISTANT_NAME,
                    f"ツール: {name} / 入力(全文): {json.dumps(tinput, ensure_ascii=False)}",
                )
            else:
                audit_logger.add("MCP ツール実行", _ASSISTANT_NAME, f"ツール: {name}")

            # --- 書き込み系ツールは承認ブロック機構を通す（Step 4-1/4-2/4-4）---
            if name in WRITE_TOOLS:
                blocked_result = None
                async for control in _intercept_write(
                    name, tinput, tool_use_id, mcp_client, approval_broker, office_guard
                ):
                    ctype = control.get("type")
                    if ctype == "__approved__":
                        blocked_result = None  # 承認 → 下の実行へ
                    elif ctype == "__blocked__":
                        blocked_result = control["tool_result"]
                    else:
                        yield control  # approval_request / approval_resolved / error を中継
                if blocked_result is not None:
                    tool_results.append(blocked_result)
                    continue  # 実行しない

            # --- 実行（読み取り or 承認済み書き込み）---
            try:
                result = await mcp_client.call_tool(name, tinput)
                result_text = _format_mcp_result(result)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": result_text,
                })
                # 書き込み系は応答を全文記録する（税区分が意図せず null に落ちていないか等の
                # 事後確認のため）。読み取り系は従来どおり先頭100文字に切り詰めてトークンを節約。
                result_detail = result_text if name in WRITE_TOOLS else f"{result_text[:100]}"
                audit_logger.add("ツール結果", _ASSISTANT_NAME, f"{name}: {result_detail}")
            except Exception as e:
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": f"エラー: {str(e)}",
                    "is_error": True,
                })
                audit_logger.add("ツールエラー", _ASSISTANT_NAME, f"{name}: {str(e)[:100]}")

        messages.append({"role": "user", "content": tool_results})

    # ループ上限に達した場合も完了扱い（部分テキストは無い想定）
    yield {"type": "__done__", "full_text": "", "tools_used": tools_used, "error": False}


# ======================================================================
# 修正3: 仕訳承認ダイアログ用の名称解決（account_id→科目名 / tax_id→税区分名）
# ----------------------------------------------------------------------
# postJournals などの入力は branches[].debitor / creditor に account_id・tax_id を
# 持つ（値はID）。承認ダイアログで「名称(ID)」表示できるよう、読み取り専用ツール
# getAccounts / getTaxes を呼んで ID→名称マップを作り approval_request に同梱する。
# これらは WRITE_TOOLS に該当しない読み取りツールなので承認は不要（無限ループしない）。
# マスタは事業者内で不変のため mcp_client インスタンスにキャッシュして呼び出しを1回に抑える。
# ======================================================================

# 名称解決の対象となる仕訳系書き込みツール（branches 構造を持つもの）
_JOURNAL_WRITE_TOOLS: set[str] = {
    "mfc_ca_postJournals",
    "mfc_ca_putJournals",
    "mfc_ca_postTransactionJournalize",
}
_ACCOUNTS_TOOL = "mfc_ca_getAccounts"
_TAXES_TOOL = "mfc_ca_getTaxes"


def _iter_master_records(data: Any) -> list[dict]:
    """マスタ取得レスポンス(JSON)からレコード辞書の配列を緩く取り出す。

    MFクラウドのレスポンス形状の揺れ（素の配列 / {"data":[...]} / {"accounts":[...]} 等）に
    対応する。判別できなければ単一辞書を1レコードとして返す。
    """
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        for key in ("data", "accounts", "items", "taxes", "results", "records"):
            v = data.get(key)
            if isinstance(v, list):
                return [r for r in v if isinstance(r, dict)]
        # 任意の list 値を探索（辞書の配列を優先）
        for v in data.values():
            if isinstance(v, list) and any(isinstance(r, dict) for r in v):
                return [r for r in v if isinstance(r, dict)]
        return [data]
    return []


def _build_id_name_map(
    text: str, id_keys: tuple[str, ...], name_keys: tuple[str, ...]
) -> dict[str, str]:
    """マスタ取得結果テキストから {ID(str): 名称} のマップを構築する（best-effort）。"""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return {}
    mapping: dict[str, str] = {}
    for rec in _iter_master_records(data):
        rid = None
        for k in id_keys:
            v = rec.get(k)
            if v is not None and str(v).strip():
                rid = str(v).strip()
                break
        if rid is None:
            continue
        rname = None
        for k in name_keys:
            v = rec.get(k)
            if isinstance(v, str) and v.strip():
                rname = v.strip()
                break
        if rname:
            mapping[rid] = rname
    return mapping


async def _get_master_name_map(
    mcp_client: Any,
    tool_name: str,
    cache_attr: str,
    id_keys: tuple[str, ...],
    name_keys: tuple[str, ...],
) -> dict[str, str]:
    """読み取りツール(tool_name)を呼んで ID→名称マップを返す（インスタンスキャッシュ付き）。

    取得・パース失敗時は空マップを返す（キャッシュしないので次回リトライされる）。
    """
    cached = getattr(mcp_client, cache_attr, None)
    if cached is not None:
        return cached
    try:
        result = await mcp_client.call_tool(tool_name, {})
        text = _format_mcp_result(result)
        mapping = _build_id_name_map(text, id_keys, name_keys)
    except Exception as e:
        logger.debug("名称解決の%s取得に失敗（%s）", tool_name, type(e).__name__)
        return {}
    if mapping:
        setattr(mcp_client, cache_attr, mapping)
    return mapping


def _collect_journal_ids(tinput: dict) -> tuple[set[str], set[str]]:
    """仕訳入力の branches[].debitor/creditor から account_id / tax_id を収集する。"""
    account_ids: set[str] = set()
    tax_ids: set[str] = set()
    if not isinstance(tinput, dict):
        return account_ids, tax_ids
    # branches は input.journal.branches または input.branches のいずれか
    journal = tinput.get("journal")
    container = journal if isinstance(journal, dict) else tinput
    branches = container.get("branches") if isinstance(container, dict) else None
    if not isinstance(branches, list):
        return account_ids, tax_ids
    for b in branches:
        if not isinstance(b, dict):
            continue
        for side in ("debitor", "creditor"):
            s = b.get(side)
            if not isinstance(s, dict):
                continue
            aid = s.get("account_id")
            if aid is not None and str(aid).strip():
                account_ids.add(str(aid).strip())
            tid = s.get("tax_id")
            if tid is not None and str(tid).strip():
                tax_ids.add(str(tid).strip())
    return account_ids, tax_ids


async def _build_journal_name_map(mcp_client: Any, tinput: dict) -> dict:
    """仕訳入力に含まれる account_id / tax_id を名称解決し name_map を返す。

    戻り値: {"accounts": {id: 名称}, "taxes": {id: 名称}}（該当が無ければ空）。
    読み取りツール（getAccounts / getTaxes）のみ使用し、承認は挟まない。
    """
    account_ids, tax_ids = _collect_journal_ids(tinput)
    if not account_ids and not tax_ids:
        return {}
    name_map: dict[str, dict] = {}
    if account_ids:
        amap = await _get_master_name_map(
            mcp_client, _ACCOUNTS_TOOL, "_account_name_cache",
            ("id", "account_id", "account_item_id", "code"),
            ("name", "account_name", "display_name", "name_ja"),
        )
        sub = {aid: amap[aid] for aid in account_ids if aid in amap}
        if sub:
            name_map["accounts"] = sub
    if tax_ids:
        tmap = await _get_master_name_map(
            mcp_client, _TAXES_TOOL, "_tax_name_cache",
            ("id", "tax_id", "tax_code", "excise_id", "code"),
            ("name", "name_ja", "tax_name", "display_name", "short_name"),
        )
        sub = {tid: tmap[tid] for tid in tax_ids if tid in tmap}
        if sub:
            name_map["taxes"] = sub
    return name_map


async def _intercept_write(
    name: str,
    tinput: dict,
    tool_use_id: str,
    mcp_client: Any,
    approval_broker: "ApprovalBroker | None",
    office_guard: "OfficeGuard | None",
) -> AsyncGenerator[dict, None]:
    """書き込み系ツールの実行可否を決める（事業者ガード → 承認ブロック）。

    yield する制御イベント:
      - ``{"type": "__approved__"}``: 実行を許可（呼び出し側が call_tool する）。
      - ``{"type": "__blocked__", "tool_result": {...}}``: 実行せず、この tool_result を返す。
    それ以外（approval_request / approval_resolved / error）はUIへ中継してよいイベント。
    """
    cur_name: str | None = office_guard.bound_office_name if office_guard else None
    request_id: str | None = None

    # 1) 事業者ガード再確認（Step 4-4）
    if office_guard is not None:
        matched, _cur_id, cur_name2 = await office_guard.verify()
        cur_name = cur_name2 or cur_name
        if not matched:
            msg = (
                "接続中の事業者が登録時（バインド済み）の事業者と一致しないため、"
                "書き込みをブロックしました。事業者バインディングを確認してください。"
            )
            audit_logger.add("書き込みブロック(事業者不一致)", _ASSISTANT_NAME, f"{name}")
            yield {"type": "error", "message": msg}
            yield {
                "type": "__blocked__",
                "tool_result": {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": msg,
                    "is_error": True,
                },
            }
            return

    # 2) 承認要求（Step 4-1/4-2）
    if approval_broker is None:
        # 承認チャネルが無い → 安全側で実行を拒否（未承認の書き込みは通さない）
        msg = "承認チャネルが利用できないため、書き込みを実行できません。"
        audit_logger.add("書き込み却下(承認チャネル無)", _ASSISTANT_NAME, f"{name}")
        yield {"type": "error", "message": msg}
        yield {
            "type": "__blocked__",
            "tool_result": {
                "type": "tool_result",
                "tool_use_id": tool_use_id,
                "content": "ユーザーが却下しました。理由を確認するか別の方法を提案してください。",
                "is_error": False,
            },
        }
        return

    # 修正3: 仕訳系書き込みは account_id/tax_id を名称解決して同梱する（best-effort）。
    # 読み取りツール(getAccounts/getTaxes)のみ使用。失敗しても承認自体は継続する。
    name_map: dict = {}
    if name in _JOURNAL_WRITE_TOOLS and mcp_client is not None:
        try:
            name_map = await _build_journal_name_map(mcp_client, tinput)
        except Exception as e:  # pragma: no cover - 名称解決の失敗で承認を止めない
            logger.debug("名称解決に失敗（%s）", type(e).__name__)
            name_map = {}

    request_id, fut = approval_broker.create()
    yield {
        "type": "approval_request",
        "request_id": request_id,
        "tool": name,
        "input": tinput,
        "office_name": cur_name or "",
        # 修正3: フロントは name_map があれば「名称(ID)」表示、無ければIDにフォールバック
        "name_map": name_map,
    }
    audit_logger.add("承認要求", _ASSISTANT_NAME, f"{name} 事業者={cur_name or '不明'} req={request_id[:8]}")

    decision = "rejected"
    try:
        approved = await asyncio.wait_for(fut, timeout=APPROVAL_TIMEOUT_SEC)
        decision = "approved" if approved else "rejected"
    except asyncio.TimeoutError:
        decision = "timeout"
    finally:
        approval_broker.discard(request_id)

    if decision == "approved":
        audit_logger.add("書き込み承認", _ASSISTANT_NAME, f"{name} を承認・実行 req={request_id[:8]}")
        yield {"type": "approval_resolved", "request_id": request_id,
               "approved": True, "reason": "approved"}
        yield {"type": "__approved__"}
        return

    if decision == "timeout":
        audit_logger.add("承認タイムアウト", _ASSISTANT_NAME,
                         f"{name} 5分無応答→却下 req={request_id[:8]}")
        content = ("承認がタイムアウトしました（5分）。書き込みは実行していません。"
                   "理由を確認するか別の方法を提案してください。")
    else:  # rejected
        audit_logger.add("書き込み却下", _ASSISTANT_NAME, f"{name} をユーザーが却下 req={request_id[:8]}")
        content = "ユーザーが却下しました。理由を確認するか別の方法を提案してください。"

    yield {"type": "approval_resolved", "request_id": request_id,
           "approved": False, "reason": decision}
    yield {
        "type": "__blocked__",
        "tool_result": {
            "type": "tool_result",
            "tool_use_id": tool_use_id,
            "content": content,
            "is_error": False,
        },
    }


async def process_message_with_mcp(
    user_message: str,
    conversation_history: list[dict],
    mcp_client: "MFCloudMCPClient",
    approval_broker: "ApprovalBroker | None" = None,
    office_guard: "OfficeGuard | None" = None,
) -> AsyncGenerator[dict, None]:
    """MCPツールを使ったエージェントループ（Step 3 刷新版＋Step 4 承認/ガード）。

    フロー: ユーザー入力 → router.classify_intent（Haiku意図分類）→ TOOL_MAP でツール
    定義をフィルタ → メインエージェントループ。書き込み系ツールは承認ブロック機構と
    事業者ガードを通す。分類済みの場合はフィルタ済みセットに擬似ツール
    request_additional_tools を付与し、メインが「ツール不足」と判断したら全ツールセットで
    1回だけ再試行する（分類ミスで機能不全にならないためのフォールバック）。
    """
    import httpx

    api_key = ANTHROPIC_API_KEY
    if not api_key:
        yield {"type": "error", "message": "ANTHROPIC_API_KEY が設定されていません。.env ファイルを確認してください。"}
        return

    # 1. 意図分類（Haiku）。失敗・不正・例外時は None → 全ツールで実行（フォールバック）。
    category = await classify_intent(user_message, conversation_history)
    yield {
        "type": "category_detected",
        "category": category or "general",
        "classified": category is not None,
        "assistant": ASSISTANT_INFO,
    }

    raw_tools = mcp_client.get_tool_definitions()
    all_tools = _tools_with_cache(raw_tools)

    # 2. ツール絞り込み
    if category is None:
        # 分類なし → 全ツールセットで実行（拡張の余地なし＝擬似ツールは付けない）
        run_tools = all_tools
        pseudo_enabled = False
        audit_logger.add(
            "ツール絞り込み", _ASSISTANT_NAME,
            f"分類なし→全{len(all_tools)}ツールで実行: {user_message[:50]}",
        )
    else:
        filtered = _filter_tool_defs(raw_tools, category)
        # 擬似ツールを常に付与（末尾にキャッシュ制御が乗る）
        run_tools = _tools_with_cache(filtered + [_PSEUDO_TOOL_DEF])
        pseudo_enabled = True
        audit_logger.add(
            "ツール絞り込み", _ASSISTANT_NAME,
            f"category={category}→{len(filtered)}ツール(+擬似1) / 全{len(all_tools)}中",
        )

    system_blocks = _build_system_blocks(ORCHESTRATOR_SYSTEM_PROMPT_MCP)
    base_messages = conversation_history + [{"role": "user", "content": user_message}]

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            expand_requested = False
            expand_reason = ""
            done: dict | None = None

            # 3. 1回目の実行（フィルタ済みセット）
            async for ev in _run_mcp_loop(
                client, mcp_client, system_blocks, base_messages,
                run_tools, api_key, pseudo_enabled,
                approval_broker, office_guard,
            ):
                t = ev.get("type")
                if t == "__expand_requested__":
                    expand_requested = True
                    expand_reason = ev.get("reason", "")
                    break
                elif t == "__done__":
                    done = ev
                else:
                    yield ev

            # 4. ツール不足フォールバック: 全ツールで1回だけ再試行（擬似ツールなし）
            if expand_requested:
                audit_logger.add(
                    "ツール拡張再試行", _ASSISTANT_NAME,
                    f"擬似ツール呼出→全{len(all_tools)}ツールで再実行: {expand_reason[:80]}",
                )
                yield {"type": "tools_expanded", "reason": expand_reason}
                done = None
                async for ev in _run_mcp_loop(
                    client, mcp_client, system_blocks, base_messages,
                    all_tools, api_key, False,
                    approval_broker, office_guard,
                ):
                    t = ev.get("type")
                    if isinstance(t, str) and t.startswith("__"):
                        if t == "__done__":
                            done = ev
                        continue
                    yield ev

        # エラー完了なら（error イベントは既に配信済み）text_done は出さない
        if done and done.get("error"):
            audit_logger.add("応答中断", _ASSISTANT_NAME, "APIエラーにより完了せず")
            return

        full_text = done.get("full_text", "") if done else ""
        tools_used = done.get("tools_used", []) if done else []

        audit_logger.add("応答完了", _ASSISTANT_NAME, f"{full_text[:80]}...")
        yield {
            "type": "text_done",
            "full_text": full_text,
            "tools_used": tools_used,
            "agent": ASSISTANT_INFO,
        }

    except Exception as e:
        error_msg = f"接続エラー: {str(e)}"
        audit_logger.add("エラー", _ASSISTANT_NAME, error_msg)
        yield {"type": "error", "message": error_msg}


def _format_mcp_result(result: Any) -> str:
    """MCP call_tool の結果をテキスト文字列に変換"""
    if isinstance(result, str):
        return result
    # CallToolResult の場合
    if hasattr(result, "content"):
        parts = []
        for item in result.content:
            if hasattr(item, "text"):
                parts.append(item.text)
            else:
                parts.append(str(item))
        return "\n".join(parts) if parts else str(result)
    return str(result)
