"""YaroTech AI Cowork - 会話履歴の永続化＋エクスポート（Phase 4 Step 4-6）

SQLite（``backend/data/history.db``）にセッションとメッセージを保存する。

テーブル:
    sessions(id TEXT PK, started_at TEXT, office_profile TEXT, title TEXT, exported_at TEXT)
    messages(id INTEGER PK, session_id TEXT, role TEXT, content TEXT, created_at TEXT)

提供機能:
- セッション作成・メッセージ追記・セッション一覧
- Markdown＋JSON へのエクスポート（期間指定オプション）→ ``backend/exports/``
- 保持期間による自動削除（**既定で無効**・エクスポート済みセッションのみ対象）

設計方針:
- SQLite接続は操作ごとに開閉する（単一ワーカー・低頻度・スレッド競合回避）。
- 履歴保存の失敗はアプリ本体を止めない（呼び出し側で握りつぶす想定だが、
  本モジュールも極力例外を投げないようにする）。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)


class HistoryStore:
    """SQLiteベースの会話履歴ストア。

    ``db_path`` を差し替えることでテスト（/tmp）にも使える。既定は config.DATA_DIR。
    """

    def __init__(self, db_path: Path | str | None = None, exports_dir: Path | str | None = None):
        if db_path is None or exports_dir is None:
            from config import DATA_DIR, EXPORTS_DIR
            if db_path is None:
                db_path = DATA_DIR / "history.db"
            if exports_dir is None:
                exports_dir = EXPORTS_DIR
        self.db_path = Path(db_path)
        self.exports_dir = Path(exports_dir)
        self._init_db()

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sessions (
                        id TEXT PRIMARY KEY,
                        started_at TEXT NOT NULL,
                        office_profile TEXT,
                        title TEXT,
                        exported_at TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL,
                        role TEXT NOT NULL,
                        content TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        FOREIGN KEY(session_id) REFERENCES sessions(id)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_messages_session "
                    "ON messages(session_id)"
                )
        except sqlite3.Error as e:
            logger.error("履歴DBの初期化に失敗しました（%s）", type(e).__name__)

    # ------------------------------------------------------------------
    # セッション / メッセージ
    # ------------------------------------------------------------------
    def create_session(self, office_profile: str | None = None, title: str | None = None) -> str:
        """新規セッションを作成し、session_id を返す。"""
        session_id = uuid.uuid4().hex
        now = datetime.now().isoformat(timespec="seconds")
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO sessions (id, started_at, office_profile, title, exported_at) "
                    "VALUES (?, ?, ?, ?, NULL)",
                    (session_id, now, office_profile, title),
                )
        except sqlite3.Error as e:
            logger.warning("セッション作成に失敗（%s）", type(e).__name__)
        return session_id

    def add_message(self, session_id: str, role: str, content: str) -> None:
        """メッセージを追記する。title 未設定なら最初の user 発話から自動設定。"""
        now = datetime.now().isoformat(timespec="seconds")
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO messages (session_id, role, content, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (session_id, role, content, now),
                )
                # タイトル未設定かつ user 発話なら、先頭40文字をタイトルに採用
                if role == "user":
                    row = conn.execute(
                        "SELECT title FROM sessions WHERE id = ?", (session_id,)
                    ).fetchone()
                    if row is not None and not (row["title"] or "").strip():
                        title = content.strip().replace("\n", " ")[:40]
                        conn.execute(
                            "UPDATE sessions SET title = ? WHERE id = ?",
                            (title, session_id),
                        )
        except sqlite3.Error as e:
            logger.warning("メッセージ保存に失敗（%s）", type(e).__name__)

    def list_sessions(self, limit: int = 100) -> list[dict]:
        """セッション一覧を新しい順で返す（メッセージ件数付き）。"""
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT s.id, s.started_at, s.office_profile, s.title, s.exported_at,
                           (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id)
                               AS message_count
                    FROM sessions s
                    ORDER BY s.started_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error as e:
            logger.warning("セッション一覧取得に失敗（%s）", type(e).__name__)
            return []

    def get_messages(self, session_id: str) -> list[dict]:
        """指定セッションのメッセージを時系列（古い順）で返す。"""
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT role, content, created_at FROM messages "
                    "WHERE session_id = ? ORDER BY id ASC",
                    (session_id,),
                ).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error as e:
            logger.warning("メッセージ取得に失敗（%s）", type(e).__name__)
            return []

    # ------------------------------------------------------------------
    # エクスポート
    # ------------------------------------------------------------------
    def _sessions_in_period(
        self, conn: sqlite3.Connection, start: str | None, end: str | None
    ) -> list[sqlite3.Row]:
        """started_at が [start, end] 内のセッションを返す（日付境界は緩く比較）。

        start/end は "YYYY-MM-DD"。end はその日の終端まで含める。
        """
        query = "SELECT * FROM sessions"
        conds: list[str] = []
        params: list[str] = []
        if start:
            conds.append("started_at >= ?")
            params.append(start)
        if end:
            # end 日を含めるため翌日境界未満で比較
            conds.append("started_at < ?")
            params.append(end + "T99")  # ISO文字列比較で end 当日の全時刻を含める
        if conds:
            query += " WHERE " + " AND ".join(conds)
        query += " ORDER BY started_at ASC"
        return conn.execute(query, params).fetchall()

    def export(
        self,
        start: str | None = None,
        end: str | None = None,
        mark_exported: bool = True,
    ) -> dict:
        """履歴を Markdown＋JSON でエクスポートする。

        Args:
            start: 期間開始日 "YYYY-MM-DD"（任意）。
            end: 期間終了日 "YYYY-MM-DD"（任意・当日を含む）。
            mark_exported: True なら対象セッションに exported_at を記録する。

        Returns:
            {"files": [md_name, json_name], "session_count", "message_count",
             "exported_at"} 。対象0件でもファイルは生成する。
        """
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        now_dt = datetime.now()
        stamp = now_dt.strftime("%Y%m%d_%H%M%S")
        exported_at = now_dt.isoformat(timespec="seconds")
        md_name = f"history_export_{stamp}.md"
        json_name = f"history_export_{stamp}.json"

        sessions_data: list[dict] = []
        total_messages = 0
        session_ids: list[str] = []

        try:
            with self._connect() as conn:
                sess_rows = self._sessions_in_period(conn, start, end)
                for s in sess_rows:
                    msgs = conn.execute(
                        "SELECT role, content, created_at FROM messages "
                        "WHERE session_id = ? ORDER BY id ASC",
                        (s["id"],),
                    ).fetchall()
                    total_messages += len(msgs)
                    session_ids.append(s["id"])
                    sessions_data.append(
                        {
                            "id": s["id"],
                            "started_at": s["started_at"],
                            "office_profile": s["office_profile"],
                            "title": s["title"],
                            "exported_at": exported_at,
                            "messages": [dict(m) for m in msgs],
                        }
                    )
        except sqlite3.Error as e:
            logger.error("エクスポート対象の読込に失敗（%s）", type(e).__name__)

        # JSON 書き出し
        json_path = self.exports_dir / json_name
        with json_path.open("w", encoding="utf-8") as f:
            json.dump(
                {
                    "exported_at": exported_at,
                    "period": {"start": start, "end": end},
                    "session_count": len(sessions_data),
                    "message_count": total_messages,
                    "sessions": sessions_data,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

        # Markdown 書き出し
        md_path = self.exports_dir / md_name
        with md_path.open("w", encoding="utf-8") as f:
            f.write(f"# YaroTech AI Cowork 会話履歴エクスポート\n\n")
            f.write(f"- エクスポート日時: {exported_at}\n")
            if start or end:
                f.write(f"- 期間: {start or '(指定なし)'} 〜 {end or '(指定なし)'}\n")
            f.write(f"- セッション数: {len(sessions_data)}\n")
            f.write(f"- メッセージ数: {total_messages}\n\n")
            for s in sessions_data:
                title = s["title"] or "(無題)"
                f.write(f"## {title}\n\n")
                f.write(f"- セッションID: `{s['id']}`\n")
                f.write(f"- 開始: {s['started_at']}\n")
                f.write(f"- 事業者プロファイル: {s['office_profile'] or '-'}\n\n")
                for m in s["messages"]:
                    speaker = "🧑 ユーザー" if m["role"] == "user" else "🤖 アシスタント"
                    f.write(f"**{speaker}** ({m['created_at']})\n\n")
                    f.write(f"{m['content']}\n\n")
                f.write("---\n\n")

        # exported_at を記録
        if mark_exported and session_ids:
            try:
                with self._connect() as conn:
                    conn.executemany(
                        "UPDATE sessions SET exported_at = ? WHERE id = ?",
                        [(exported_at, sid) for sid in session_ids],
                    )
            except sqlite3.Error as e:
                logger.warning("exported_at の記録に失敗（%s）", type(e).__name__)

        return {
            "files": [md_name, json_name],
            "session_count": len(sessions_data),
            "message_count": total_messages,
            "exported_at": exported_at,
        }

    # ------------------------------------------------------------------
    # 保持期間による自動削除（既定で無効・エクスポート済みのみ対象）
    # ------------------------------------------------------------------
    def apply_retention(self, retention_days: int | None) -> int:
        """保持期間を超えた**エクスポート済み**セッションを削除する。

        安全設計:
        - retention_days が None または 0 以下なら**何もしない**（既定で無効）。
        - 削除対象は ``exported_at IS NOT NULL`` のセッションのみ（未エクスポートは残す）。
        - started_at が (now - retention_days) より古いものだけ削除する。

        Returns:
            削除したセッション数。
        """
        if not retention_days or retention_days <= 0:
            return 0
        cutoff = (datetime.now() - timedelta(days=retention_days)).isoformat(timespec="seconds")
        deleted = 0
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT id FROM sessions "
                    "WHERE exported_at IS NOT NULL AND started_at < ?",
                    (cutoff,),
                ).fetchall()
                ids = [r["id"] for r in rows]
                for sid in ids:
                    conn.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
                    conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
                deleted = len(ids)
        except sqlite3.Error as e:
            logger.warning("保持期間削除に失敗（%s）", type(e).__name__)
            return 0
        if deleted:
            logger.info("保持期間超過のエクスポート済みセッションを削除: %d件", deleted)
        return deleted
