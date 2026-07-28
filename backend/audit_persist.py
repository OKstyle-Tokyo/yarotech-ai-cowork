"""YaroTech AI Cowork - 監査ログの永続化（Phase 4 Step 4-5）

メモリ上の ``AuditLogger`` と並行動作し、全イベントを
``backend/logs/audit_YYYYMM.jsonl`` へ1行1イベントで追記する（証跡として残す）。

設計方針:
- 追記は "best-effort"。永続化に失敗してもアプリ本体（応答生成・承認フロー）を
  止めない（例外は握りつぶしてログ種別のみ残す）。
- 月別ファイル（``audit_YYYYMM.jsonl``）に分割し、``/api/audit-log?month=YYYYMM``
  から過去分を読み出せるようにする。
- トークン値・キー値・認可コードは呼び出し側で除外済みの前提（本モジュールは
  受け取った dict をそのまま書くため、機密を渡さないこと）。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

from config import LOGS_DIR

logger = logging.getLogger(__name__)


def _month_from_entry(entry: dict) -> str:
    """エントリの date（YYYY-MM-DD）から月キー YYYYMM を導出する。無ければ現在月。"""
    date_str = str(entry.get("date", "")).strip()
    # "2026-07-18" → "202607"
    parts = date_str.split("-")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return f"{parts[0]}{parts[1].zfill(2)}"
    return datetime.now().strftime("%Y%m")


def _month_file(month: str) -> Path:
    """月キー（YYYYMM）に対応するJSONLファイルパスを返す。"""
    return LOGS_DIR / f"audit_{month}.jsonl"


def append_event(entry: dict) -> None:
    """監査イベント1件を月別JSONLへ追記する（best-effort・例外は握りつぶす）。

    書き込みは追記モード（"a"）。ISO時刻（``ts_iso``）を補完して記録する。
    """
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        record = dict(entry)
        record.setdefault("ts_iso", datetime.now().isoformat(timespec="seconds"))
        month = _month_from_entry(record)
        path = _month_file(month)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:  # 永続化失敗でアプリを止めない
        logger.warning("監査ログJSONL追記に失敗しました（%s）", type(e).__name__)


def read_month(month: str, limit: int | None = None) -> list[dict]:
    """指定月（YYYYMM）のJSONLを読み出す。新しい順（末尾＝最新を先頭）で返す。

    Args:
        month: "YYYYMM" 形式の月キー。
        limit: 返却する最大件数（None なら全件）。

    Returns:
        イベント辞書のリスト（新しい順）。ファイルが無ければ空リスト。
    """
    month = (month or "").strip()
    if not (len(month) == 6 and month.isdigit()):
        return []
    path = _month_file(month)
    if not path.exists():
        return []
    entries: list[dict] = []
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # 破損行はスキップ
    except OSError as e:
        logger.warning("監査ログJSONL読込に失敗しました（%s）", type(e).__name__)
        return []
    entries.reverse()  # 追記順（古→新）を新しい順へ
    if limit is not None and limit >= 0:
        return entries[:limit]
    return entries
