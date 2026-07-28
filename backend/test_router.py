"""YaroTech AI Cowork - 意図分類ルーター 軽量テスト（Phase 4 Step 3）

代表的な発話に対して router.classify_intent を呼び、分類結果を表示するスクリプト。
**実APIコール（MODEL_ROUTER / Haiku）が発生し、APIの利用料金がかかる点に注意。**

前提:
  - backend/.env に ANTHROPIC_API_KEY が設定されていること
  - MODEL_ROUTER が有効なモデルID（既定: claude-haiku-4-5-20251001）であること
  - 会計期間の統合はここでは不要（MCP接続なしで、分類のみを確認する）

使い方（backend ディレクトリで）:
    python test_router.py

出力: 各発話に対する (期待カテゴリ, 実分類, OK/NG) の一覧と正答率。
None は「分類できず→全ツールで実行」を意味する（フォールバック。機能不全ではない）。
"""
from __future__ import annotations

import asyncio

from router import classify_intent, enabled_categories

# 代表発話 10パターン。
# journal 3件（作成・確認・修正）/ report 3件（試算表・推移表・明細分析）/
# master 2件（勘定科目・取引先参照）/ general 1件（使い方相談）/
# フォールバック誘発 1件（statement無効中のため分類不能=None、または全ツール再試行を期待）。
# (発話, 期待カテゴリ) のタプル。期待カテゴリはあくまで目安（Noneは「分類不能→フォールバック」を意味し正常動作）。
SAMPLE_UTTERANCES: list[tuple[str, str | None]] = [
    # --- journal: 仕訳の作成・確認・修正 ---
    ("消耗品費5,000円を現金で支払った仕訳を作成して", "journal"),
    ("3月の仕訳一覧を見せて", "journal"),
    ("さっき登録した仕訳の金額が間違っているので修正したい", "journal"),
    # --- report: 試算表・推移表・明細分析 ---
    ("今期の貸借対照表（試算表）を見せて", "report"),
    ("4月から6月の売上推移を教えて", "report"),
    ("先月の経費の内訳を分析して", "report"),
    # --- master: 勘定科目・取引先参照 ---
    ("勘定科目の一覧を取得して", "master"),
    ("取引先の一覧を確認したい", "master"),
    # --- general: 使い方相談 ---
    ("MFクラウド会計の基本的な使い方を教えてほしい", "general"),
    # --- フォールバック誘発: statement無効中のため分類不能(None)または全ツール再試行を期待 ---
    ("未仕訳明細を処理して", None),
]


async def main() -> None:
    print("=" * 64)
    print("意図分類ルーター テスト（Step 3）")
    print(f"  有効カテゴリ: {', '.join(enabled_categories())}")
    print("=" * 64)

    ok = 0
    total = 0
    for utterance, expected in SAMPLE_UTTERANCES:
        category = await classify_intent(utterance)
        total += 1
        mark = "OK " if category == expected else "-- "
        if category == expected:
            ok += 1
        shown = category if category is not None else "None(→全ツール)"
        print(f"[{mark}] 発話: {utterance}")
        print(f"       期待={expected} / 実分類={shown}")

    print("-" * 64)
    print(f"参考一致数: {ok}/{total}（期待は目安。None はフォールバックで正常）")


if __name__ == "__main__":
    asyncio.run(main())
