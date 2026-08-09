# YaroTech AI Cowork

バックオフィス業務を自然言語で任せられる、自作のAIエージェントアプリ（α版）。
**Claude Agent SDK** + **FastAPI** + **React (Vite)** + **マネーフォワード クラウド会計 MCP** で構築しています。

「仕訳を確認して」「今月の試算表を出して」のような日本語の指示を受け取り、
裏側で軽量モデル（Haiku）が意図を分類し、必要なMCPツールだけを呼び出して会計データを操作します。
書き込み操作（仕訳の作成・更新）は**必ず人間の承認を挟む**設計です。

> ⚠️ **α版です。** 実際の会計データを操作します。まずは検証用の事業者で試してください。

---

## アーキテクチャ

```
┌──────────────────┐   WebSocket    ┌────────────────────┐
│  React Frontend  │ ◄────────────► │  FastAPI Backend   │
│   (Vite :5173)   │   REST API     │   (uvicorn :8000)  │
└──────────────────┘                └─────────┬──────────┘
                                              │
                                     Claude Agent SDK
                                              │
                                  ┌───────────┴────────────┐
                                  │      Claude API        │
                                  └───────────┬────────────┘
                                              │ MCP (OAuth / PKCE)
                                  ┌───────────┴────────────┐
                                  │ MFクラウド会計 MCP     │
                                  │ (mfc_ca v3 / beta)     │
                                  └────────────────────────┘
```

## 主な機能

- 🤖 **意図分類ルーター** — 発話を軽量モデルで分類し、必要なMCPツールだけを渡す（トークン節約）
- 📊 **MFクラウド会計連携** — 仕訳・勘定科目・試算表・推移表・取引先・税区分をMCP経由で操作
- ✅ **Draft & Approve** — 書き込み系ツールはシステム側で機械的にインターセプトし、UIで承認するまで実行されない
- 🛡 **事業者ガード** — トークンにバインドされた事業者と実接続先の一致を起動時に検証し、不一致なら書き込みをブロック
- 📝 **監査ログ** — 全ツール実行をJSONLに永続化し、WebSocketでリアルタイム配信
- 🔄 **ストリーミング応答** — WebSocket経由でリアルタイム表示
- 🏢 **マルチアカウント** — 事業者プロファイル単位でトークンを分離（1PC＝1事業者の原則）

---

## 前提環境

| 項目 | 要件 | 備考 |
|---|---|---|
| OS | Windows 10 / 11 | `.bat` 同梱。macOS/Linux でも手動起動なら動作します |
| Python | **3.11 以上** | `python --version` で確認。PATH に通しておくこと |
| Node.js | **LTS（18 以上）** | `node --version` で確認 |
| Anthropic APIキー | 必須 | [console.anthropic.com](https://console.anthropic.com/) で取得（**従量課金**） |
| MFクラウド会計 | MCP beta の利用が有効なアカウント | 初回にブラウザでOAuth認可が必要 |

ARM64 PC（Snapdragon X Elite 等）では、Python / Node.js とも **Windows ARM64 ビルド**を入れてください。
一部パッケージにARM64ホイールが無い場合は `pip install` が失敗します（[トラブルシューティング](#トラブルシューティング)参照）。

---

## セットアップ

### 手順1. 取得

```bash
git clone <このリポジトリのURL>
cd yarotech-ai-cowork
```

### 手順2. 依存関係のインストール

`setup.bat` をダブルクリック（または端末から実行）すると、以下を自動でやります。

- Python / Node.js の存在確認
- `backend/venv` の作成
- `pip install -r backend/requirements.txt`
- `frontend` の `npm install`
- `backend/.env` が無ければ `.env.example` からコピー

```bash
.\setup.bat
```

> 端末から実行するときは **`.\setup.bat`** のようにパスを明示してください。
> 環境によっては（`NoDefaultCurrentDirectoryInExePath` が設定されている場合など）
> `setup.bat` とだけ打つと「見つかりません」になります。ダブルクリック実行なら問題ありません。
>
> `setup.bat` は何度実行しても安全です（venv・node_modules・`.env` が既にあればスキップします）。

<details>
<summary>手動でセットアップする場合（macOS/Linux 含む）</summary>

```bash
# バックエンド
cd backend
python -m venv venv
venv\Scripts\activate        # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
copy .env.example .env       # macOS/Linux: cp .env.example .env

# フロントエンド
cd ../frontend
npm install
```
</details>

### 手順3. `.env` を設定する

`backend/.env` を開いて編集します（`setup.bat` 実行済みならファイルは作成されています）。
**最低限、次の3つを設定すれば起動できます。**

| 変数 | 必須 | 説明 |
|---|---|---|
| `ANTHROPIC_API_KEY` | ✅ | Anthropic APIキー（`sk-ant-...`） |
| `MFC_CA_MCP_URL` | ✅ | MFクラウド会計 MCP の beta エンドポイント。**`.env.example` に記載の値をそのままコピー**してください（環境依存の設定値なのでコード側に既定値を持たせていません） |
| `OFFICE_PROFILE` | ✅ | 事業者プロファイル名。OAuthトークンが `backend/tokens/{OFFICE_PROFILE}.json` に保存されます。既定は `personal` |

その他の設定（モデル指定・LAN公開・アクセストークン・エクスポート退避先など）は
**`backend/.env.example` に全項目コメント付きで記載**してあります。そちらを参照してください。

> 🔐 `.env` と `backend/tokens/` は `.gitignore` 済みです。**実際のキーやトークンをコミットしないでください。**

### 手順4. MFクラウド会計の初回OAuth認可

```bash
cd backend
venv\Scripts\python test_mcp_beta.py --profile personal
```

ブラウザが開くので、MFにログイン → **接続する事業者を選択** → 許可。
成功するとトークンが `backend/tokens/personal.json` に保存され、取得できたツール一覧が表示されます。
2回目以降は認可なしで接続できます（リフレッシュトークンで自動再認証）。

> `--profile` に渡した名前と `.env` の `OFFICE_PROFILE` は**必ず一致させてください**。
> 不一致だとトークンが見つからず MCP 接続に失敗します（起動時に対処方法が表示されます）。

### 手順5. 起動

```bash
.\start.bat
```

バックエンドが別ウィンドウ（タイトル `AI-Cowork-Backend`）で起動し、続いてフロントエンドが立ち上がります。
ブラウザで **http://localhost:5173** を開いてください。
停止するには `AI-Cowork-Backend` ウィンドウを閉じます。

> ⚠️ **`start.bat` は必ずリポジトリのルート（`start.bat` があるフォルダ）で実行**してください。
> 別の場所から呼び出すと backend / frontend フォルダが見つからず起動に失敗します。
>
> また、C: 以外のドライブ（例: `D:\`）に置いている場合、コマンドプロンプトでの移動は
> `cd /d D:\任意のパス\yarotech-ai-cowork` のように **`/d` オプションが必要**です
> （`cd` だけではドライブをまたげません）。

<details>
<summary>手動で起動する場合</summary>

```bash
# ターミナル1: バックエンド
cd backend
venv\Scripts\activate
chcp 65001          # Windows: 起動メッセージの日本語が文字化けする場合のみ
python main.py

# ターミナル2: フロントエンド
cd frontend
npm run dev
```
</details>

### 起動を確認する

バックエンドのコンソールに次のように出れば接続成功です。

```
============================================================
YaroTech AI Cowork サーバー起動
   モード: mcp
   MCP: mfc_ca (21 ツール利用可能)
   事業者: （接続先の事業者名）
   フロントエンド: http://localhost:5173
============================================================
```

`モード` の意味:

| モード | 状態 |
|---|---|
| `mcp` | 正常。MCP接続済み・事業者バインド一致 |
| `office_mismatch` | トークンにバインドされた事業者と実接続先が不一致。**書き込みはブロックされます** |
| `disconnected` | MCP未接続（未認可・URL未設定・ネットワークエラー等） |

設定が足りない状態で起動すると、**何を設定すればよいかが具体的に表示されます**。

```
============================================================
⚠️  セットアップが未完了です（下記を設定してから再起動してください）
============================================================
  1. ANTHROPIC_API_KEY が未設定です。backend/.env に設定してください（...）。
  2. MFC_CA_MCP_URL が未設定です。backend/.env.example に記載のURLを ...
  3. MFクラウド会計が未認可です（tokens/personal.json が見つかりません）。...
============================================================
```

---

## マルチアカウント（複数事業者）の扱い

**1PC＝1事業者**を原則にしています。誤って別の事業者へ書き込む事故を防ぐためです。

- OAuthトークンは `backend/tokens/{プロファイル名}.json` にプロファイル単位で分離
- 起動時に `currentOffice` を呼び、トークンにバインドされた事業者と一致するか検証
- UIヘッダーの**配色がプロファイル別に変わる**（`personal` 紺 / `corporate` 琥珀 / その他 紫）

### 事業者を切り替える

1. 切り替えたい事業者で認可する
   ```bash
   venv\Scripts\python test_mcp_beta.py --profile corporate
   ```
2. `backend/.env` の `OFFICE_PROFILE` を `corporate` に変更
3. バックエンドを再起動

### `.env` の関連設定

```ini
OFFICE_PROFILE=personal              # 今このPCで使うプロファイル（接続先はこれ1つ）
OFFICE_PROFILES=personal,corporate   # 扱うプロファイルの一覧（認可状況の確認用・任意）
OFFICE_DISPLAY=                      # UIヘッダーのラベル（空なら自動生成）
# OFFICE_DISPLAY_CORPORATE=🏢 法人（サブPC）   # プロファイル別のラベル上書き
```

`GET /api/health` が `office_profiles` として各プロファイルの認可状況（`authorized`）を返すので、
どのアカウントを認可済みかを確認できます。

> UI上のドロップダウンでの動的なアカウント切り替えは未実装です（`.env` + 再起動で切り替えます）。

---

## 注意事項

- **実データを操作します。** α版のため、まずは検証用の事業者で試してください。
- **Claude Code を終了してから `start.bat` を実行してください。** Agent SDK が Claude Code のプロセスと競合します。
- **APIキーは従量課金です。** 会話のたびにトークンを消費します。UIにレート制限メーターを表示しています。
- **仕訳を削除するAPIはありません。** 誤登録した場合は逆仕訳を登録して相殺します。
- `backend/tokens/`・`backend/logs/`・`backend/data/`・`backend/exports/` には
  トークン・監査ログ・会話履歴・会計データの実データが入ります。**コミット・共有しないでください**（`.gitignore` 済み）。
- LAN内の他端末（スマホ等）から開く場合は、`.env` の `CORS_ALLOW_ORIGINS` に端末のオリジンを追加し、
  併せて `APP_ACCESS_TOKEN` を設定して最低限の保護をかけてください。

---

## トラブルシューティング

| 症状 | 対処 |
|---|---|
| 起動時に「セットアップが未完了です」と出る | 表示された項目を `backend/.env` に設定して再起動 |
| 端末で `setup.bat` / `start.bat` が「見つかりません」 | `.\setup.bat` のようにパスを明示するか、ダブルクリックで実行 |
| コンソールの日本語が文字化けする | `chcp 65001` を実行してから起動（`start.bat` は自動で設定します） |
| `モード: disconnected` になる | `OFFICE_PROFILE` と `tokens/*.json` の名前が一致しているか確認。未認可なら手順4を実行 |
| `モード: office_mismatch` になる | トークンのバインド先と接続先の事業者が違います。`OFFICE_PROFILE` を見直すか、該当トークンを削除して再認可 |
| `python` が見つからない | Python 3.11+ をインストールし、**新しいウィンドウを開いて**再実行（PATH反映のため） |
| `pip install` が失敗する（ARM64 PC） | Python の Windows ARM64 ビルドを使う。それでも失敗する場合は x64 版 Python で venv を作り直す |
| `npm install` が失敗する | Node.js LTS を入れ直し、`frontend/node_modules` を削除して再実行 |
| ポート 8000 / 5173 が使用中 | 既存プロセスを終了するか、`.env` の `API_PORT` と `frontend/vite.config.js` の `port` を変更 |
| OAuth認可のブラウザが開かない／戻ってこない | コールバックは `localhost:8765` で待受します。他プロセスが8765を使っていないか確認 |
| エクスポートのNAS退避が動かない | `.env` の `NAS_EXPORT_PATH` が未設定です（既定値なし）。UNCパスまたはローカルパスを設定 |

---

## ディレクトリ構成

```
yarotech-ai-cowork/
├── README.md
├── LICENSE
├── setup.bat                  # 初回セットアップ（依存インストール）
├── start.bat                  # バックエンド＋フロントエンド一括起動
├── backend/
│   ├── main.py                # FastAPI・WebSocket・ライフサイクル
│   ├── agents.py              # エージェントループ・承認ブローカー・事業者ガード
│   ├── router.py              # 意図分類ルーター（軽量モデル）
│   ├── mcp_client.py          # MFクラウド会計 MCPクライアント
│   ├── oauth.py               # OAuth（PKCE）・トークン永続化
│   ├── history.py             # 会話履歴（SQLite）・エクスポート
│   ├── audit_persist.py       # 監査ログのJSONL永続化
│   ├── config.py              # 設定（すべて .env 由来）
│   ├── export_to_nas.py/.bat  # exports/・logs/ の退避（手動実行）
│   ├── test_mcp.py            # MCP疎通テスト
│   ├── test_mcp_beta.py       # OAuth初回認可＋ツール一覧
│   ├── test_router.py         # 意図分類の軽量テスト
│   ├── requirements.txt
│   ├── .env.example           # 全設定項目のサンプル（コメント付き）
│   ├── tokens/                # OAuthトークン（gitignore）
│   ├── logs/                  # 監査ログ（gitignore）
│   ├── data/                  # 会話履歴DB（gitignore）
│   └── exports/               # エクスポート出力（gitignore）
└── frontend/
    ├── index.html
    ├── package.json
    ├── vite.config.js
    └── src/
        ├── App.jsx            # メインUI・ヘッダー（事業者表示）
        ├── api.js             # WebSocket + REST
        ├── main.jsx
        └── components/
            ├── ChatArea.jsx
            ├── ApprovalDialog.jsx   # Draft & Approve UI
            ├── SidePanel.jsx        # 監査ログ・履歴
            └── StatusBar.jsx
```

## MFクラウド会計 MCP ツール一覧

| ツール名 | 機能 |
|---|---|
| `mfc_ca_currentOffice` | 事業者情報・会計期間取得 |
| `mfc_ca_getAccounts` / `getSubAccounts` | 勘定科目・補助科目一覧 |
| `mfc_ca_getJournals` / `getJournalById` | 仕訳一覧・仕訳詳細 |
| `mfc_ca_postJournals` / `putJournals` | 仕訳作成・更新（**要承認**） |
| `mfc_ca_getReportsTrialBalanceBalanceSheet` / `...ProfitLoss` | 試算表（BS / PL） |
| `mfc_ca_getReportsTransitionBalanceSheet` / `...ProfitLoss` | 推移表（BS / PL） |
| `mfc_ca_getTradePartners` / `postTradePartners` | 取引先一覧・作成 |
| `mfc_ca_getTaxes` | 税区分一覧 |
| `mfc_ca_getTransactions` / `postTransactions` | 明細取得・作成 |
| `mfc_ca_postTransactionJournalize` | 明細の仕訳化 |
| `mfc_ca_getConnectedAccounts` | 連携サービス確認 |
| `mfc_ca_getTermSettings` / `getDepartments` | 会計年度設定・部門 |

---

## ライセンス

MIT License — 詳細は [LICENSE](LICENSE) を参照してください。

このプロジェクトはマネーフォワード社の公式製品ではありません。
同社の「AI Cowork」というコンセプトに触発された個人開発の実装です。
