"""YaroTech AI Cowork - 意図分類ルーター（Phase 4 Step 3）

ユーザー入力を軽量モデル（MODEL_ROUTER / Haiku）でタスクカテゴリに分類し、
カテゴリごとの TOOL_MAP で送信するツール定義を絞り込むための土台を提供する。

設計の要点:
- 分類はあくまで「レート制限対策の最適化」であり、失敗しても機能不全に陥らせない。
  パース失敗・不正カテゴリ・API例外は "general" ではなく **None** を返し、
  呼び出し側（agents.py）が全ツールセットで実行する（分類ミスで機能不全にならないこと最優先）。
- ルーター呼び出しの usage は監査ログにのみ記録し、メインの30kトークンメーター
  （agents.UsageTracker）には算入しない。ルーターは別モデル（Haiku）であり
  input TPM のレート制限枠がメインモデル（Sonnet）と別管理のため。
"""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from config import ANTHROPIC_API_KEY, MODEL_ROUTER, ENABLE_STATEMENT_CATEGORY

logger = logging.getLogger(__name__)

# Anthropic Messages API エンドポイント
ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"

# ツール名プレフィックス（MFクラウド会計 MCP）
_P = "mfc_ca_"

# 全カテゴリ共通ツール（事業者情報・英日辞書）
_COMMON = [_P + "currentOffice", _P + "en_ja_dictionary"]

# --- カテゴリ別ツールマップ（MCPサーバーが提供する実ツール21件と綴りを一致させている）---
# 各リストは「共通2 + カテゴリ固有」で構成する。
TOOL_MAP: dict[str, list[str]] = {
    # 仕訳の作成・確認・修正（9 + 共通2）
    "journal": _COMMON + [
        _P + "getJournals",
        _P + "getJournalById",
        _P + "postJournals",
        _P + "putJournals",
        _P + "getAccounts",
        _P + "getSubAccounts",
        _P + "getTaxes",
        _P + "getDepartments",
        _P + "getTradePartners",
    ],
    # 試算表・推移表・分析（6 + 共通2）※getJournalsは分析系の明細集計用に追加
    "report": _COMMON + [
        _P + "getReportsTrialBalanceProfitLoss",
        _P + "getReportsTrialBalanceBalanceSheet",
        _P + "getReportsTransitionProfitLoss",
        _P + "getReportsTransitionBalanceSheet",
        _P + "getTermSettings",
        _P + "getJournals",
    ],
    # 勘定科目・取引先・税区分などマスタ参照（7 + 共通2）
    "master": _COMMON + [
        _P + "getAccounts",
        _P + "getSubAccounts",
        _P + "getTaxes",
        _P + "getDepartments",
        _P + "getTradePartners",
        _P + "postTradePartners",
        _P + "getTermSettings",
    ],
    # 未仕訳明細の処理（9 + 共通2）
    # ※定義はするが Step 6 まで無効。ENABLE_STATEMENT_CATEGORY=False の間は
    #   enabled_categories() から除外され、ルーターの分類候補にも含めない。
    "statement": _COMMON + [
        _P + "getTransactions",
        _P + "getConnectedAccounts",
        _P + "postTransactionJournalize",
        _P + "postTransactions",
        _P + "getAccounts",
        _P + "getSubAccounts",
        _P + "getTaxes",
        _P + "getDepartments",
        _P + "getTradePartners",
    ],
    # その他・使い方相談（共通2のみ）
    "general": list(_COMMON),
}

# 書き込み系ツール（POST/PUT）。Step 4 の承認ブロック機構（Draft & Approve）で使用する。
# ※ここでは定義のみ。Step 3 ではまだ承認インターセプトは行わない。
WRITE_TOOLS: set[str] = {
    _P + "postJournals",
    _P + "putJournals",
    _P + "postTradePartners",
    _P + "postTransactions",
    _P + "postTransactionJournalize",
}

# 全ツール名（typo検出・テスト用の参照リスト）
ALL_TOOL_NAMES: set[str] = {name for names in TOOL_MAP.values() for name in names}


def enabled_categories() -> list[str]:
    """現在有効な分類候補カテゴリを返す。

    statement は ENABLE_STATEMENT_CATEGORY=False の間は候補に含めない（Step 6 で有効化）。
    """
    cats = ["journal", "report", "master", "general"]
    if ENABLE_STATEMENT_CATEGORY:
        cats.append("statement")
    return cats


def _router_system_prompt(categories: list[str]) -> str:
    """ルーター用の超軽量システムプロンプト（2〜3行）。"""
    return (
        "あなたは会計バックオフィスAIの意図分類器です。"
        "ユーザー入力を次のカテゴリのいずれか1つに分類してください: "
        + " / ".join(categories) + "。\n"
        'JSONのみを {"category":"<カテゴリ名>"} の形式で返し、説明や他の語を一切出力しないこと。'
    )


def _build_context_text(recent_context: Any) -> str:
    """直近文脈をルーターへ渡す短いテキストに変換する（無ければ空文字）。

    recent_context は会話履歴（メッセージ辞書のリスト）または文字列を受け付ける。
    直近数件のテキストのみを抜き出し、長さを抑える。
    """
    if not recent_context:
        return ""
    if isinstance(recent_context, str):
        return recent_context[-500:]
    if isinstance(recent_context, list):
        parts: list[str] = []
        # 直近4メッセージのみ参照
        for m in recent_context[-4:]:
            if not isinstance(m, dict):
                continue
            role = m.get("role", "")
            content = m.get("content", "")
            if isinstance(content, str) and content.strip():
                parts.append(f"{role}: {content.strip()}")
        return "\n".join(parts)[-500:]
    return ""


def _parse_category(text: str, categories: list[str]) -> str | None:
    """モデル出力から有効なカテゴリ名を抽出する。抽出できなければ None。"""
    text = (text or "").strip()
    if not text:
        return None
    # 1) JSON形式を優先的にパース（{"category":"journal"} など）
    try:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            obj = json.loads(text[start:end + 1])
            cat = str(obj.get("category", "")).strip().lower()
            if cat in categories:
                return cat
    except (ValueError, TypeError):
        pass
    # 2) フォールバック: 素のカテゴリ名が含まれていれば採用
    lowered = text.lower()
    for cat in categories:
        if cat in lowered:
            return cat
    return None


def _record_router_usage(usage: dict | None, category: str | None) -> None:
    """ルーター呼び出しの usage を監査ログに記録する。

    ※メインの30kトークンメーター（agents.UsageTracker）には**算入しない**。
      ルーターは別モデル（Haiku）で input TPM 枠が別管理のため。
      循環インポート回避のため audit_logger は遅延インポートする。
    """
    try:
        from agents import audit_logger  # 遅延インポート（呼び出し時にはagentsは読込済み）
        usage = usage or {}
        detail = (
            f"category={category if category else '不明→全ツール'} "
            f"router_usage(in={usage.get('input_tokens', 0)},"
            f"out={usage.get('output_tokens', 0)}) "
            f"※メインメーター非算入(別モデルレート)"
        )
        audit_logger.add("意図分類(ルーター)", "ルーター", detail)
    except Exception as e:  # 監査ログ失敗で分類自体を落とさない
        logger.debug("ルーターusage記録に失敗: %s", e)


async def classify_intent(user_message: str, recent_context: Any = None) -> str | None:
    """ユーザー入力をタスクカテゴリに分類する。

    Args:
        user_message: ユーザーの発話
        recent_context: 直近の会話履歴（メッセージ辞書のリスト）または文字列。任意。

    Returns:
        有効カテゴリ名（"journal"/"report"/"master"/"general" ほか）。
        パース失敗・不正カテゴリ・API例外・APIキー未設定の場合は **None**
        （呼び出し側が全ツールセットで実行する）。
    """
    api_key = ANTHROPIC_API_KEY
    if not api_key:
        logger.warning("ANTHROPIC_API_KEY 未設定のため意図分類をスキップ（全ツールで実行）")
        return None

    categories = enabled_categories()
    context_text = _build_context_text(recent_context)
    user_content = (
        (f"直近の文脈:\n{context_text}\n\n" if context_text else "")
        + f"ユーザー入力:\n{user_message}"
    )

    payload = {
        "model": MODEL_ROUTER,
        "max_tokens": 50,
        "temperature": 0,
        "system": _router_system_prompt(categories),
        "messages": [{"role": "user", "content": user_content}],
    }
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(ANTHROPIC_API_URL, headers=headers, json=payload)
            data = resp.json()
    except Exception as e:
        # API例外時は None を返し、呼び出し側が全ツールセットで実行する
        logger.warning("ルーター呼び出しに失敗（全ツールで実行）: %s", e)
        return None

    if not isinstance(data, dict) or "error" in data or "content" not in data:
        _record_router_usage(
            data.get("usage") if isinstance(data, dict) else None, None
        )
        logger.warning("ルーター応答が不正（全ツールで実行）: %s", str(data)[:200])
        return None

    text = ""
    for block in data.get("content", []):
        if isinstance(block, dict) and block.get("type") == "text":
            text += block.get("text", "")

    category = _parse_category(text, categories)
    _record_router_usage(data.get("usage"), category)
    return category
