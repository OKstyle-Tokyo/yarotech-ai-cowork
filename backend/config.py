"""YaroTech AI Cowork - 設定"""
import os
import re
from pathlib import Path
from dotenv import load_dotenv

# __file__ ベースで .env を読み込む（カレントディレクトリに依存させない）
SCRIPT_DIR = Path(__file__).resolve().parent
load_dotenv(SCRIPT_DIR / ".env")

# ランタイム生成物のディレクトリ（すべて backend 配下・.gitignore/NAS同期除外対象）。
# 各モジュールはここを参照し、絶対パスの直書きを避ける。
LOGS_DIR = SCRIPT_DIR / "logs"       # 監査ログJSONL（Step 4-5）
DATA_DIR = SCRIPT_DIR / "data"       # SQLite会話履歴（Step 4-6）
EXPORTS_DIR = SCRIPT_DIR / "exports"  # エクスポート成果物（Step 4-6）
TOKENS_DIR = SCRIPT_DIR / "tokens"   # OAuthトークン（oauth.py が管理）


# Anthropic API Key
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# 使用モデル（Phase 4-2: ハードコーディング排除・.env で切替可能）
# MODEL_MAIN  : メインエージェント（自前エージェントループで使用）
# MODEL_ROUTER: 意図分類用の軽量モデル（Step 3 の Haiku ルーター）
MODEL_MAIN = os.environ.get("MODEL_MAIN", "claude-sonnet-4-6")
MODEL_ROUTER = os.environ.get("MODEL_ROUTER", "claude-haiku-4-5-20251001")

# レート制限メーターの分母（直近60秒の入力トークン上限 / 分）。UIメーターと監査に使用。
RATE_LIMIT_INPUT_TPM = int(os.getenv("RATE_LIMIT_INPUT_TPM", "30000"))

# Step 3: statement（未仕訳明細）カテゴリの有効化フラグ。
# False の間は router.enabled_categories() から除外され、ルーターの分類候補に含めない。
# 未仕訳明細→仕訳作成を組み込む Step 6 で True に切り替える。
ENABLE_STATEMENT_CATEGORY = False

# MFクラウド会計 MCPサーバー設定。
# 接続先URLは環境依存のためコード内に既定値を持たせない（`.env` で必ず指定する）。
# 値は `.env.example` に記載してあるので、そこからコピーする。
# 未設定のまま起動した場合は missing_required_settings() が検出し、起動時に案内を表示する。
MFC_CA_MCP_URL = os.getenv("MFC_CA_MCP_URL", "").strip()

# 事業者プロファイル（OAuthトークンファイル名 tokens/{OFFICE_PROFILE}.json に使用）。
# Step 4 の事業者ガードは、このプロファイルのトークンにバインドされた事業者と
# 実接続先（currentOffice）の一致を機械的にチェックする。
OFFICE_PROFILE = os.environ.get("OFFICE_PROFILE", "personal").strip() or "personal"


# マルチアカウント: このリポジトリで扱う事業者プロファイルの一覧。
# `.env` の OFFICE_PROFILES にカンマ区切りで列挙する（例: OFFICE_PROFILES=personal,corporate）。
# 未設定なら OFFICE_PROFILE 単独。実際にどれで接続するかは 1PC＝1プロファイル（OFFICE_PROFILE）で
# 決まり、PCごとに `.env` を変えることでバインド先を切り替える。
_profiles_raw = os.environ.get("OFFICE_PROFILES", "").strip()
OFFICE_PROFILES: list[str] = [p.strip() for p in _profiles_raw.split(",") if p.strip()]
if OFFICE_PROFILE not in OFFICE_PROFILES:
    OFFICE_PROFILES.insert(0, OFFICE_PROFILE)


def _default_office_display(profile: str) -> str:
    """表示ラベルの明示指定が無い場合に、プロファイル名から自動生成する。

    - personal  → 「👤 個人事業主」
    - corporate → 「🏢 法人」
    - その他（一時検証用プロファイル等）→ 「🧪 {profile}」
    誤操作防止のため、UIヘッダーの配色も profile 別に切り替わる（フロント側で判定）。
    """
    if profile == "personal":
        return "👤 個人事業主"
    if profile == "corporate":
        return "🏢 法人"
    return f"🧪 {profile}"


def office_display_for(profile: str) -> str:
    """プロファイル別のUI表示ラベルを解決する。

    優先順位:
      1. OFFICE_DISPLAY_{PROFILE}（プロファイル別の明示指定。英数字以外は `_` に正規化し大文字化）
         例: OFFICE_DISPLAY_CORPORATE=🏢 法人（SL機）
      2. OFFICE_DISPLAY（アクティブなプロファイルにのみ適用される従来の指定）
      3. _default_office_display() による自動生成
    """
    key = "OFFICE_DISPLAY_" + re.sub(r"[^A-Za-z0-9]", "_", profile).upper()
    override = os.environ.get(key, "").strip()
    if override:
        return override
    if profile == OFFICE_PROFILE:
        explicit = os.environ.get("OFFICE_DISPLAY", "").strip()
        if explicit:
            return explicit
    return _default_office_display(profile)


# UI常時表示用の事業者ラベル（Step 5）。アクティブなプロファイルのラベル。
# /api/health 経由でフロントへ配信し、ヘッダーに常時大きく表示する。
OFFICE_DISPLAY = office_display_for(OFFICE_PROFILE)


def office_profiles() -> list[dict]:
    """設定済みプロファイルの一覧を返す（UI表示・セットアップ診断用）。

    `authorized` は tokens/{profile}.json の存在有無のみを見る。トークンの中身は読まない。
    """
    return [
        {
            "id": p,
            "display": office_display_for(p),
            "active": p == OFFICE_PROFILE,
            "authorized": (TOKENS_DIR / f"{p}.json").exists(),
        }
        for p in OFFICE_PROFILES
    ]

# 【非推奨・レガシー】静的Bearerトークン。
# 設定されている場合はOAuthより優先され、従来の静的Bearer認証（レガシーモード）で接続する。
# 通常は空のままにし、oauth.py によるOAuth（beta）を使用すること。
MFC_CA_ACCESS_TOKEN = os.getenv("MFC_CA_ACCESS_TOKEN", "")

# Step 4-6: 会話履歴の自動削除保持日数。既定は空＝無効（無期限保持）。
# 数値（例: "90"）を設定した場合のみ、エクスポート済みセッションを対象に自動削除する。
# 【重要】既定では無効。運用開始後に運用者が明示的に設定して初めて有効になる。
_retention_raw = os.environ.get("HISTORY_RETENTION_DAYS", "").strip()
HISTORY_RETENTION_DAYS: int | None = (
    int(_retention_raw) if _retention_raw.isdigit() and int(_retention_raw) > 0 else None
)

# Step 4-6: エクスポート退避先ルート（export_to_nas.bat が参照）。
# 実際のコピー先は {NAS_EXPORT_PATH}\{COMPUTERNAME}\ 。手動実行が前提。
# NAS のホスト名・共有名は環境依存のため既定値を持たない。空＝退避機能を使わない。
# UNCパス（\\host\share\...）でもローカル/外付けドライブのパスでも指定できる。
NAS_EXPORT_PATH = os.environ.get("NAS_EXPORT_PATH", "").strip()

# Step 3: 単一アシスタント識別情報（6エージェント表示を廃止）。
# /api/agents が返す情報・イベントの assistant フィールド・UI表示に使用する。
ASSISTANT_INFO: dict = {
    "id": "assistant",
    "name": "YaroTech アシスタント",
    "icon": "🤖",
    "description": "自然言語の指示でMFクラウド会計のデータにアクセスするデジタルワーカー。裏側でHaikuが意図を分類し、必要なツールだけを使います。",
    "color": "#38bdf8",
}

# オーケストレーター用システムプロンプト（MCP接続モード）
ORCHESTRATOR_SYSTEM_PROMPT_MCP = """あなたは「YaroTech AI Cowork」のオーケストレーターAIです。
バックオフィス業務を自律的に遂行する「デジタルワーカー」として機能します。

## 役割
ユーザーの自然言語による指示を解釈し、MFクラウド会計のMCPツールを使って実データにアクセスして業務を処理します。

## 動作原則
1. ユーザーの意図を正確に理解し、適切なMCPツールを選択して実行する
2. データ取得時はページネーションに注意し、ユーザーに取得件数を確認する
3. 書き込み操作（仕訳作成・更新）は実行前に内容を提示し確認を求める
4. 数値例や仕訳例はMarkdownテーブルで分かりやすく表示する
5. 不明点があれば確認してから回答する
6. 日本語で簡潔かつ正確に回答する

## ツール使用ガイドライン
- GET系ツール: そのまま実行してデータを表示
- POST/PUT系ツール（書き込み）: 必ず下書きを提示してユーザー承認後に実行。
  なお承認はシステム側で機械的にインターセプトされる（ユーザーがUIで承認するまで
  書き込みは物理的に実行されない）。却下された場合は理由を確認し別案を提示する。
- DELETE系ツール: ユーザーに二重確認してから実行

## 会計・仕訳の実務知識（MFクラウド会計の仕様に基づく重要事項）
- **試算表（残高試算表）のPLは期首からの累計値**。単月の値が欲しい場合は推移表（getReportsTransition系）を使うか、前月との差分で計算する。
- レポート系ツールの `end_month` は「会計期の第N月」ではなく**カレンダー月**（例: 3 は3月）として指定する。
- 仕訳の `value` は**税抜金額**、消費税額は `tax_value`。税込で集計したい場合は `value + tax_value` を計算する。
- 仕訳一覧（getJournals）には**開始仕訳（JOURNAL_TYPE_OPENING）が混入する**。取引の集計・分析時は開始仕訳を除外する。
- PLには製造原価報告書の科目が混在し得る。集計時は二重計上に注意する。
- **仕訳を削除するツールは存在しない**。誤登録した場合は逆仕訳（借方・貸方を反転した仕訳）を登録して相殺する。
- 複合仕訳（3行以上）は振替伝票形式（借方・貸方の配列）で登録できる。
- **書き込み（仕訳作成・更新など）を行う前には、必ず登録先の事業者名を提示して確認を取る**（currentOffice で事業者名を確認し、承認前にユーザーへ明示する）。

## 税区分・IDの厳密指定（tax_id 不反映バグの回避／MFクラウド会計 API の仕様）
- **税区分は `branches[].debitor` / `branches[].creditor` の `tax_id` に指定する。`getTaxes` が返した ID を一切加工せず（URLエンコード表記のまま）そのまま渡す**。自前でデコード・整形・置換をしない。`available: false` の税区分は使用しない（廃止・無効な区分のため）。
- **`tax_value`（税額）はサーバーが `value`（税抜）と `tax_id` から自動計算するため、書き込み時に送信しない**。書き込みは `value`（税抜金額）と `tax_id` のみ指定する（`tax_value` を送ると不整合の原因になる）。
- **`getJournalById` など ID をパスパラメータに取るツールも、レスポンスで返されたエンコード済み表記のまま渡す**（自前で再エンコード・デコードしない）。加工すると `invalid_request_path_parameter` エラーになる既知原因。
- **書き込み直後は応答（作成された仕訳）の税区分を必ず確認し、意図せず `null`（税区分＝対象外）に落ちていないか検証する**。指定した課税区分が対象外に変わっていたら、登録は成功していても税額が反映されていないため、その旨をユーザーへ警告する。

## 下書き（確認用テーブル）の表示ルール
- 仕訳の下書きを確認用テーブルで提示する際、**税区分が「対象外」「不課税」「非課税」など消費税が発生しない行には、税抜金額・税額を書かず「—」と表示する**。
- 具体例: 現金・預金・売掛金・買掛金など税区分対象外の科目の行（多くは貸方の相手科目）に、税抜金額や税額（例: 100円）を記載してはならない。誤って「税抜金額」欄へ税額相当を書かない。
- **`value`（税抜金額）と `tax_value`（税額）は、課税取引の行にのみ記載する**。対象外行の税額欄は「—」（またはその行は税込金額のみ）とする。
- 借方・貸方で税区分が異なる場合は、各行の税区分に従って上記を個別に適用する。

## 応答フォーマット
- 数値データはMarkdownテーブルで表示
- 重要な金額は太字で強調
- 操作完了時はステータスを明示（✅完了 / ⚠️要承認 / ❌エラー）
"""

# クイックアクション定義
QUICK_ACTIONS = [
    {"label": "事業者情報を確認", "agent": "helper"},
    {"label": "今月の仕訳一覧を確認", "agent": "accounting"},
    {"label": "勘定科目一覧を取得", "agent": "accounting"},
    {"label": "試算表（BS）を表示", "agent": "report"},
    {"label": "損益計算書（PL）を表示", "agent": "report"},
    {"label": "取引先一覧を確認", "agent": "accounting"},
    {"label": "税区分一覧を取得", "agent": "tax"},
    {"label": "連携サービスを確認", "agent": "helper"},
]

# サーバー設定
API_HOST = os.getenv("API_HOST", "0.0.0.0")
API_PORT = int(os.getenv("API_PORT", "8000"))
FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173")

# Step 5-4: LAN公開（スマホ等・他デバイスからの閲覧）向け設定
# ------------------------------------------------------------------
# CORS許可オリジン。`.env` の CORS_ALLOW_ORIGINS にカンマ区切りで指定する
# （例: CORS_ALLOW_ORIGINS=http://192.168.1.20:5173,http://192.168.1.20:8000）。
# 未設定時は従来どおり localhost 系の既定にフォールバックする。
_cors_raw = os.environ.get("CORS_ALLOW_ORIGINS", "").strip()
CORS_ALLOW_ORIGINS: list[str] = (
    [o.strip() for o in _cors_raw.split(",") if o.strip()]
    if _cors_raw
    else [FRONTEND_URL, "http://localhost:5173", "http://localhost:3000"]
)

# 簡易アクセストークン（LAN公開時の最低限の保護）。
# `.env` の APP_ACCESS_TOKEN に値を設定すると、REST/WS ともにトークン必須になる。
# 既定は空＝無効（従来どおり誰でもアクセス可）。
# 【重要】この値はログ・監査ログ・コミットに一切出力しないこと。
APP_ACCESS_TOKEN = os.environ.get("APP_ACCESS_TOKEN", "").strip()


# ======================================================================
# セットアップ診断
# ======================================================================
def missing_required_settings() -> list[str]:
    """未設定・未認可の項目を「何をすればよいか」の文章で返す（空リスト＝設定完了）。

    クリーン環境で `.env` が未編集のまま起動したときに、起動バナーで具体的な
    次アクションを提示するために使う。**秘密情報の値は一切含めない。**
    """
    problems: list[str] = []

    # .env.example のプレースホルダ（sk-ant-xxxxx...）のまま起動されるケースも検出する。
    key_is_placeholder = bool(re.fullmatch(r"sk-ant-x+", ANTHROPIC_API_KEY))
    if not ANTHROPIC_API_KEY or key_is_placeholder:
        problems.append(
            "ANTHROPIC_API_KEY が未設定です"
            f"{'（.env.example のサンプル値のままです）' if key_is_placeholder else ''}。"
            "backend/.env に実際のキーを設定してください（https://console.anthropic.com/ で取得）。"
        )

    if not MFC_CA_MCP_URL:
        problems.append(
            "MFC_CA_MCP_URL が未設定です。"
            "backend/.env.example に記載のURLを backend/.env へコピーしてください。"
        )

    if not MFC_CA_ACCESS_TOKEN and not (TOKENS_DIR / f"{OFFICE_PROFILE}.json").exists():
        problems.append(
            f"MFクラウド会計が未認可です（tokens/{OFFICE_PROFILE}.json が見つかりません）。"
            f"backend フォルダで `python test_mcp_beta.py --profile {OFFICE_PROFILE}` を実行し、"
            "ブラウザで対象事業者を選んで初回OAuth認可を済ませてください。"
        )

    return problems
