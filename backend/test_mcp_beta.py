"""MCP接続テスト（beta / OAuth）: 初回認可 → 接続 → ツール一覧表示

用途:
- X1等の実機検証。beta URL への OAuth 接続とトークン永続化を確認する。
- 初回実行時: 保存済みトークンが無ければブラウザで認可（MFログイン→事業者選択→許可）。
- 2回目以降: 認可なしで接続できること（トークン永続化）を確認する。

使い方（Windows）:
    python backend/test_mcp_beta.py                     # profile=personal（既定）
    python backend/test_mcp_beta.py --profile corporate  # 法人アカウントで認可する場合
    python backend/test_mcp_beta.py --dump-schema mfc_ca_postJournals mfc_ca_getJournals
                                                     # 指定ツールの inputSchema をJSON表示
    python backend/test_mcp_beta.py --dump-schema    # 名前省略で全ツールの inputSchema を表示

本番事業者への書き込みは一切行わない（list_tools / inputSchema 表示まで）。
"""
import argparse
import asyncio
import json
import sys
import traceback

# Windowsコンソールの文字化け対策
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import oauth
from config import MFC_CA_MCP_URL
from mcp_client import MFCloudMCPClient


async def run(profile: str, dump_schema: list[str] | None = None) -> int:
    print("=" * 70)
    print("MFクラウド会計 beta OAuth 接続テスト")
    print(f"  URL     : {MFC_CA_MCP_URL or '(未設定)'}")
    print(f"  profile : {profile}")
    print("=" * 70)

    if not MFC_CA_MCP_URL:
        print("MFC_CA_MCP_URL が未設定です。")
        print("backend/.env.example に記載のURLを backend/.env へコピーしてください。")
        print("（backend/.env が無い場合は .env.example をコピーして作成します）")
        return 1

    already_authorized = oauth.has_valid_tokens(profile)
    if already_authorized:
        print("保存済みトークンを検出しました。認可なしで接続を試みます。")
    else:
        print("保存済みトークンがありません。ブラウザで初回認可を行います。")
        print("（MFにログイン → 接続する事業者を選択 → 許可 してください）")

    # --- 接続経路の判別準備 -------------------------------------------------
    # (1) 接続前の issued_at を記録（接続後に変化していれば set_tokens が呼ばれた＝
    #     リフレッシュor再認可でトークンが更新された）。
    # (2) redirect_handler の発火を監視（発火＝ブラウザ再認可フローに入った）。
    #     oauth.create_oauth_provider は interactive時にモジュール属性
    #     _default_redirect_handler を参照するため、ここを差し替えれば発火を検知できる。
    issued_at_before = oauth.token_issued_at(profile)
    reauth_triggered = {"value": False}
    _orig_redirect = oauth._default_redirect_handler

    async def _tracking_redirect(url: str) -> None:
        reauth_triggered["value"] = True
        await _orig_redirect(url)

    oauth._default_redirect_handler = _tracking_redirect  # type: ignore[assignment]

    # allow_interactive_auth=True: トークンが無ければブラウザで初回認可
    client = MFCloudMCPClient(
        server_url=MFC_CA_MCP_URL,
        auth_token=None,  # OAuthを使用（静的Bearerは使わない）
        office_profile=profile,
        allow_interactive_auth=True,
    )

    try:
        tools = await client.connect()
        print("\n接続成功。initialize / list_tools OK")
        print(f"取得ツール数: {len(tools)}")
        print("-" * 70)
        # 全ツール名＋説明1行目を番号付きで表示（Step 3/6 の TOOL_MAP 設計に使用）
        for i, t in enumerate(tools, 1):
            desc = (t.description or "").strip().splitlines()
            first_line = desc[0] if desc else ""
            print(f"{i:2d}. {t.name}")
            if first_line:
                print(f"     {first_line}")
        print("-" * 70)

        # --- --dump-schema: 指定ツール（無指定なら全ツール）の inputSchema をJSON整形表示 ---
        # tax_id 等の実スキーマを実機で数分確認するための読み取り専用オプション。
        # 接続と list_tools の既存フローに追乗せするだけで、書き込みは一切行わない。
        if dump_schema is not None:
            by_name = {t.name: t for t in tools}
            if dump_schema:  # ツール名の指定あり
                targets = []
                for want in dump_schema:
                    tool = by_name.get(want)
                    if tool is not None:
                        targets.append(tool)
                    else:
                        print(f"[dump-schema] 未知のツール名: {want}"
                              "（このサーバーに存在しません。上のツール一覧で名称を確認してください）")
                if not targets:
                    print("[dump-schema] 指定ツールが1件も見つかりませんでした。ツール名を確認してください。")
            else:  # フラグのみ（名前省略）→ 全ツール
                targets = list(tools)

            if targets:
                print("=" * 70)
                print(f"[dump-schema] inputSchema を表示します（{len(targets)} ツール）")
                print("=" * 70)
                for t in targets:
                    schema = getattr(t, "inputSchema", None) or {}
                    print(f"\n### {t.name}")
                    print(json.dumps(schema, ensure_ascii=False, indent=2))
                print("=" * 70)

        # --- 接続経路を判別して表示 -----------------------------------------
        # issued_at が変化したか＝トークンが更新された（リフレッシュ/再認可）か。
        issued_at_after = oauth.token_issued_at(profile)
        token_updated = (
            issued_at_before is not None
            and issued_at_after is not None
            and issued_at_after != issued_at_before
        )

        print("-" * 70)
        if not already_authorized:
            # 初回認可（ブラウザ起動は想定内。フォールバックではない）
            print("[経路] 初回認可で接続（トークンを保存しました）。")
            print("       次回以降は無人接続できます。もう一度実行して検証B/Cを確認してください。")
        elif reauth_triggered["value"]:
            # 保存済みトークンがあったのにブラウザ再認可に落ちた＝無音リフレッシュ失敗
            print("[経路] 再認可フォールバックで接続（要調査）。")
            print("       保存済みトークンでの無音リフレッシュに失敗し、ブラウザ再認可で復旧しました。")
            print("       oauth_metadata の永続化・復元、token_endpoint を確認してください。")
        elif token_updated:
            # ブラウザを開かずにトークンが更新された＝無音リフレッシュ成功
            print("[経路] 無音リフレッシュ成功（保存済みリフレッシュトークンで自動更新）。")
            print("       ブラウザを開かずにアクセストークンをローテーションして接続しました。")
        else:
            # トークン更新なし＝有効期限内のアクセストークンをそのまま使用
            print("[経路] 保存済みアクセストークンで接続（有効期限内・リフレッシュ不要）。")
        print("-" * 70)
        print("\nテスト成功。")
        return 0
    except Exception as e:
        print(f"\n接続に失敗しました: {type(e).__name__}: {e}")
        traceback.print_exc()
        return 1
    finally:
        # 差し替えた redirect_handler を元に戻す
        oauth._default_redirect_handler = _orig_redirect  # type: ignore[assignment]
        await client.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(description="MFクラウド会計 beta OAuth 接続テスト")
    parser.add_argument(
        "--profile",
        default="personal",
        help=(
            "OAuthトークンプロファイル（既定: personal）。"
            "トークンは tokens/{profile}.json に保存され、"
            "backend/.env の OFFICE_PROFILE と一致させる必要がある。"
        ),
    )
    parser.add_argument(
        "--dump-schema",
        nargs="*",
        metavar="TOOL",
        default=None,
        help=(
            "指定ツールの inputSchema をJSON整形表示する（読み取り専用・書き込みしない）。"
            "例: --dump-schema mfc_ca_postJournals mfc_ca_getJournals。"
            "フラグのみ（名前省略）で全ツールを表示。tax_id 等の実スキーマ確認用。"
        ),
    )
    args = parser.parse_args()
    exit_code = asyncio.run(run(args.profile, args.dump_schema))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
