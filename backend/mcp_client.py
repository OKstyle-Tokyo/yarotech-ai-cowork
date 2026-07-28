"""MFクラウド会計 MCP サーバーへの接続クライアント

リモートMCPサーバー（Streamable HTTP）に接続し、ツール一覧取得・ツール実行を提供する。

認証方式（Phase 4）:
- ``MFC_CA_ACCESS_TOKEN`` が設定されていれば従来どおり静的Bearer（レガシーモード）
- 未設定なら ``oauth.py`` の OAuthClientProvider（beta / PKCE / リフレッシュ自動）を使用

注意（単一ワーカー前提）:
- OAuthプロバイダ／httpxクライアントはインスタンスにつき1個を長期保持する。
  リフレッシュトークンは使い捨てローテーションのため、複数プロバイダを同時生成すると
  トークン喪失の競合が起きる。本クライアントは1プロセス1事業者での利用を前提とする。
"""
import json
import logging
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession

# mcp 1.27+ の新API（http_clientを外部注入）を優先。無ければ旧APIにフォールバック。
try:
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client
    _HAS_NEW_HTTP_API = True
except ImportError:  # pragma: no cover - 古いmcp向けフォールバック
    _HAS_NEW_HTTP_API = False

from mcp.client.streamable_http import streamablehttp_client

import oauth

logger = logging.getLogger(__name__)

# 事業者情報を取得するMCPツール名（Step 4 事業者ガードで使用）
CURRENT_OFFICE_TOOL = "mfc_ca_currentOffice"

# 事業者識別子・名称として探索するキー（MFクラウド会計のレスポンス揺れに対応）
_OFFICE_ID_KEYS = (
    "office_id", "id", "identification_code", "office_identification_code", "code",
)
_OFFICE_NAME_KEYS = ("office_name", "name", "company_name", "office")


def _result_to_text(result: Any) -> str:
    """MCP call_tool の結果をテキスト文字列へ変換する（agents._format_mcp_result と同等）。"""
    if isinstance(result, str):
        return result
    if hasattr(result, "content"):
        parts = []
        for item in result.content:
            if hasattr(item, "text"):
                parts.append(item.text)
            else:
                parts.append(str(item))
        return "\n".join(parts) if parts else str(result)
    return str(result)


def parse_office_identity(text: str) -> tuple[str | None, str | None]:
    """currentOffice の結果テキストから (office_id, office_name) を抽出する。

    レスポンス形状の揺れ（dict / list / office ネスト）に緩く対応する。抽出できない
    フィールドは None を返す。会計期間の配列などは無視し、事業者本体のみを見る。
    """
    if not text:
        return None, None
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None, None

    # リストなら先頭要素（複数会計期間で配列返却されるケース）
    if isinstance(data, list):
        data = data[0] if data else {}
    if not isinstance(data, dict):
        return None, None

    # office ネストがあれば優先的に見る
    office_obj = data.get("office")
    target = office_obj if isinstance(office_obj, dict) else data

    def _pick(d: dict, keys: tuple[str, ...]) -> str | None:
        for k in keys:
            v = d.get(k)
            if isinstance(v, (str, int)) and str(v).strip():
                return str(v).strip()
        return None

    office_id = _pick(target, _OFFICE_ID_KEYS)
    # name キーに "office"（ネスト元）は含めない
    name_keys = tuple(k for k in _OFFICE_NAME_KEYS if k != "office")
    office_name = _pick(target, name_keys)
    return office_id, office_name


class NoTokensError(RuntimeError):
    """OAuthトークンが全く保存されていない（初回認可未実施）ことを表す例外。

    RuntimeError を継承するため既存の ``except RuntimeError`` / ``except Exception``
    はそのまま機能する。connect() ではこの例外を再試行・ラップの対象外とし、
    既に整形済みの日本語再認可案内をそのまま伝播させる。
    """


class MFCloudMCPClient:
    """リモートMCPサーバーへのStreamable HTTP接続を管理する。

    公開インターフェース（main.py / agents.py が依存）は不変:
    ``__init__(server_url, auth_token=None)`` / ``connect()`` / ``call_tool()`` /
    ``get_tool_definitions()`` / ``is_connected`` / ``disconnect()`` / ``tools``。
    """

    def __init__(
        self,
        server_url: str,
        auth_token: str | None = None,
        office_profile: str | None = None,
        allow_interactive_auth: bool = False,
    ):
        """
        Args:
            server_url: MCPサーバーURL。
            auth_token: 静的Bearerトークン（レガシー）。指定時はOAuthを使わない。
            office_profile: OAuthトークンプロファイル。None なら config.OFFICE_PROFILE。
            allow_interactive_auth: True の場合、保存済みトークンが無ければブラウザで
                初回認可を行う（test_mcp_beta.py 等の対話実行用）。
                False（既定・無人稼働）では、トークンが無ければ明確なエラーを送出する。
        """
        self.server_url = server_url
        self.auth_token = auth_token
        self.allow_interactive_auth = allow_interactive_auth

        if office_profile is None:
            from config import OFFICE_PROFILE
            office_profile = OFFICE_PROFILE
        self.office_profile = office_profile

        self.session: ClientSession | None = None
        self.tools: list = []
        self._exit_stack: AsyncExitStack | None = None
        # OAuthプロバイダは1個を長期保持（ローテーション競合防止）
        self._provider = None

    def _get_provider(self):
        """OAuthプロバイダを取得（初回のみ生成し、以降は同一インスタンスを再利用）。"""
        if self._provider is None:
            self._provider = oauth.create_oauth_provider(
                self.office_profile,
                server_url=self.server_url,
                interactive=self.allow_interactive_auth,
            )
        return self._provider

    async def connect(self) -> list:
        """MCPサーバーに接続してツール一覧を取得する（失敗時は1回だけ再接続）。

        最終的に失敗した場合は、例外種別によらず統一の日本語再認可案内でラップして
        再送出する（トークンはあるがリフレッシュ不能なケースでも、main.py 側で英語の
        生例外にならないようにするため）。トークン値は一切メッセージに含めない。
        ただし「トークン皆無（NoTokensError）」は既に整形済みの案内なので、
        再試行もラップもせずそのまま伝播させる。
        """
        try:
            return await self._connect_once()
        except NoTokensError:
            raise
        except Exception as first_err:
            logger.warning("MCP接続に失敗、1回だけ再試行します（%s）", type(first_err).__name__)
            await self._cleanup()
            try:
                return await self._connect_once()
            except NoTokensError:
                raise
            except Exception as e:
                raise RuntimeError(
                    "MFクラウドMCPへの接続に失敗しました。認証トークンが無効または"
                    "失効している可能性があります。\n"
                    "次のコマンドを実行して再認可してください:\n"
                    f"  python backend/test_mcp_beta.py --profile {self.office_profile}\n"
                    f"（元エラー: {type(e).__name__}）"
                ) from e

    async def _connect_once(self) -> list:
        # 無人稼働時のトークン欠如を明確なメッセージで案内
        if not self.auth_token and not self.allow_interactive_auth:
            if not oauth.has_valid_tokens(self.office_profile):
                raise NoTokensError(
                    f"OAuthトークンが見つかりません（profile={self.office_profile}）。\n"
                    "初回認可が未実施です。次のコマンドで認可を行ってください:\n"
                    "  python backend/test_mcp_beta.py --profile "
                    f"{self.office_profile}\n"
                    "認可後 backend/tokens/ にトークンが保存され、以降は無人で接続できます。"
                )

        self._exit_stack = AsyncExitStack()
        await self._exit_stack.__aenter__()

        if self.auth_token:
            # レガシー: 静的Bearer
            headers = {"Authorization": f"Bearer {self.auth_token}"}
            read_stream, write_stream, _ = await self._exit_stack.enter_async_context(
                streamablehttp_client(self.server_url, headers=headers)
            )
        else:
            # OAuth（beta / PKCE / 自動リフレッシュ）
            provider = self._get_provider()
            if _HAS_NEW_HTTP_API:
                # 新API: authを持つhttpxクライアントを注入
                http_client = create_mcp_http_client(auth=provider)
                await self._exit_stack.enter_async_context(http_client)
                read_stream, write_stream, _ = await self._exit_stack.enter_async_context(
                    streamable_http_client(self.server_url, http_client=http_client)
                )
            else:  # pragma: no cover - 旧mcp向け
                read_stream, write_stream, _ = await self._exit_stack.enter_async_context(
                    streamablehttp_client(self.server_url, auth=provider)
                )

        self.session = await self._exit_stack.enter_async_context(
            ClientSession(read_stream, write_stream)
        )
        await self.session.initialize()

        tools_result = await self.session.list_tools()
        self.tools = tools_result.tools
        logger.info("MCP接続成功: %d ツール利用可能", len(self.tools))
        return self.tools

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        """MCPツールを実行して結果を返す。"""
        if not self.session:
            raise RuntimeError("MCP未接続。connect()を先に呼んでください。")

        result = await self.session.call_tool(tool_name, arguments)
        return result

    async def get_current_office(self) -> dict:
        """currentOffice ツールを実行し、接続中の事業者情報を返す（Step 4 事業者ガード用）。

        Returns:
            {"office_id": str|None, "office_name": str|None, "raw": str}。
            ツール未提供・パース不能でも例外にせず None フィールドで返す（呼び出し側が判断）。
        """
        result = await self.call_tool(CURRENT_OFFICE_TOOL, {})
        text = _result_to_text(result)
        office_id, office_name = parse_office_identity(text)
        return {"office_id": office_id, "office_name": office_name, "raw": text}

    def get_tool_definitions(self) -> list[dict]:
        """Claude API の tools パラメータ用にツール定義を変換する。"""
        claude_tools = []
        for tool in self.tools:
            claude_tools.append({
                "name": tool.name,
                "description": tool.description or "",
                "input_schema": tool.inputSchema if hasattr(tool, "inputSchema") else {},
            })
        return claude_tools

    @property
    def is_connected(self) -> bool:
        return self.session is not None

    async def _cleanup(self) -> None:
        """接続リソースを解放する（プロバイダは保持したまま）。"""
        if self._exit_stack:
            try:
                await self._exit_stack.aclose()
            except Exception as e:
                logger.debug("接続クリーンアップ中に例外（%s）", type(e).__name__)
            self._exit_stack = None
        self.session = None
        self.tools = []

    async def disconnect(self):
        """接続を切断する。"""
        await self._cleanup()
        logger.info("MCP接続を切断しました")
