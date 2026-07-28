"""MFクラウド会計 beta MCP サーバー向け OAuth（PKCE + リフレッシュトークン永続化）

mcp SDK 標準のクライアントOAuth（`mcp.client.auth.OAuthClientProvider`）を利用する。

主な提供物:
- ``FileTokenStorage``: トークン・クライアント情報をファイルに永続化する ``TokenStorage`` 実装
- ``create_oauth_provider``: プライミング済みの ``OAuthClientProvider`` を生成
- ``has_valid_tokens`` / ``load_office_info``: 補助関数

セキュリティ方針:
- アクセストークン・リフレッシュトークン・認可コードの値をログ・例外メッセージへ一切出力しない
- リフレッシュトークンは使い捨てローテーションのため、保存は tmp→os.replace のアトミック方式で行う

前提: 単一ワーカー（1プロセス1プロファイル）で利用すること。複数プロバイダを同時生成すると
リフレッシュトークンのローテーション競合でトークンを喪失する恐れがある。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, urlparse

from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)

logger = logging.getLogger(__name__)

# __file__ ベースで tokens ディレクトリを決定（FILEPATH_GUIDELINES準拠）
SCRIPT_DIR = Path(__file__).resolve().parent
TOKENS_DIR = SCRIPT_DIR / "tokens"

# 認可コールバック用の固定エンドポイント
# uvicorn(8000)と衝突させないため 8765 を使用。将来のUI再認可でも同ポートを使う。
CALLBACK_HOST = "localhost"
CALLBACK_PORT = 8765
CALLBACK_PATH = "/oauth/callback"
REDIRECT_URI = f"http://{CALLBACK_HOST}:{CALLBACK_PORT}{CALLBACK_PATH}"

# アクセストークンを何秒前倒しでリフレッシュするか（先回りリフレッシュ）
_EXPIRY_SKEW_SECONDS = 300

CLIENT_NAME = "YaroTech AI Cowork"


class FileTokenStorage(TokenStorage):
    """トークン・クライアント情報をJSONファイルに永続化する TokenStorage 実装。

    保存先: ``backend/tokens/{profile}.json``（ディレクトリは自動作成）
    ファイル構造::

        {
            "tokens": {...},                       # OAuthToken の内容
            "client_info": {...},                  # OAuthClientInformationFull の内容
            "issued_at": <epoch>,                  # set_tokens 時刻（有効期限計算の基準）
            "oauth_metadata": {...},               # 探索済みOASM（token_endpoint等・リフレッシュで使用）
            "protected_resource_metadata": {...},  # 探索済みPRM（resourceパラメータの整合用）
            "office_id": null,                     # Step 4 で使用するプレースホルダ
            "office_name": null                    # Step 4 で使用するプレースホルダ
        }

    ``oauth_metadata`` を永続化する理由（既知バグ回避）:
        mcp SDK のリフレッシュ実装（``OAuthClientProvider._refresh_token``）は
        ``context.oauth_metadata.token_endpoint`` が無いと ``server_url`` 基底 + "/token"
        へフォールバックする。MF beta では実トークンエンドポイントがこの既定パスと異なる
        ため 404 となり無音リフレッシュが失敗する。初回認可時に探索されたメタデータを
        保存し、再起動後の ``_prime_provider`` で ``context.oauth_metadata`` として復元
        することで、リフレッシュでも認可コード交換と同一のエンドポイントを使う。

    書き込みは tmpファイル→os.replace のアトミック方式（Windows対応）。
    リフレッシュトークンは使い捨てローテーションのため、保存失敗＝トークン喪失に直結する。
    """

    def __init__(self, profile: str):
        self.profile = profile
        self.path = TOKENS_DIR / f"{profile}.json"
        # OAuthProvider のコンテキスト（bind_context で紐付け）。
        # set_tokens 時に探索済みサーバーメタデータを一緒に永続化するために参照する。
        self._context: Any | None = None

    def bind_context(self, context: Any) -> None:
        """OAuthClientProvider の ``context`` を紐付ける。

        認可・リフレッシュ成功時（``set_tokens``）に、SDKが探索した
        ``oauth_metadata`` / ``protected_resource_metadata`` をトークンファイルへ
        一緒に保存できるようにする。SDK は TokenStorage 経由でメタデータを保存しない
        ため、ここで明示的にコンテキストを参照して永続化する。
        """
        self._context = context

    # ------------------------------------------------------------------
    # 内部ヘルパー
    # ------------------------------------------------------------------
    def _read_raw(self) -> dict[str, Any] | None:
        """ファイルからraw dictを読み込む（同期）。存在しなければ None。"""
        if not self.path.exists():
            return None
        try:
            with self.path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            # 破損ファイル等。トークン値は出さずに種類のみログ。
            logger.warning("トークンファイルの読込に失敗しました（%s）", type(e).__name__)
            return None

    def _write_raw(self, data: dict[str, Any]) -> None:
        """dictをアトミックに書き込む（tmp→os.replace）。"""
        TOKENS_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            with tmp_path.open("w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)  # アトミック置換（Windows対応）
        except OSError:
            # 失敗時はtmpを掃除。トークン値はログに出さない。
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            logger.error("トークンファイルの保存に失敗しました（トークン喪失の恐れ）")
            raise

    def _merge_write(self, **updates: Any) -> None:
        """既存データに部分更新をマージして保存する。"""
        data = self._read_raw() or {
            "tokens": None,
            "client_info": None,
            "issued_at": None,
            "oauth_metadata": None,
            "protected_resource_metadata": None,
            "office_id": None,
            "office_name": None,
        }
        data.update(updates)
        self._write_raw(data)

    def _metadata_updates(self) -> dict[str, Any]:
        """紐付いたコンテキストから探索済みサーバーメタデータをJSON化して返す。

        コンテキスト未紐付け、またはメタデータ未探索なら空dict（＝既存値を保持）。
        トークン値は含まれない（メタデータはエンドポイントURL等の公開情報のみ）。
        """
        ctx = self._context
        result: dict[str, Any] = {}
        if ctx is None:
            return result
        oauth_meta = getattr(ctx, "oauth_metadata", None)
        if oauth_meta is not None:
            try:
                result["oauth_metadata"] = oauth_meta.model_dump(mode="json", exclude_none=True)
            except Exception as e:
                logger.warning("OAuthサーバーメタデータの永続化に失敗（%s）", type(e).__name__)
        prm = getattr(ctx, "protected_resource_metadata", None)
        if prm is not None:
            try:
                result["protected_resource_metadata"] = prm.model_dump(
                    mode="json", exclude_none=True
                )
            except Exception as e:
                logger.warning("保護リソースメタデータの永続化に失敗（%s）", type(e).__name__)
        return result

    # ------------------------------------------------------------------
    # TokenStorage プロトコル実装
    # ------------------------------------------------------------------
    async def get_tokens(self) -> OAuthToken | None:
        data = self._read_raw()
        if not data or not data.get("tokens"):
            return None
        try:
            return OAuthToken.model_validate(data["tokens"])
        except Exception as e:  # pydantic ValidationError 等
            logger.warning("保存済みトークンの復元に失敗しました（%s）", type(e).__name__)
            return None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        # 使い捨てローテーション対応: 新トークン保存完了後に旧トークンは自然に上書きされる。
        # issued_at は必ず更新（有効期限計算の基準）。
        # 認可コード交換・リフレッシュ成功時の両方で呼ばれる。この時点で context には
        # 探索済みの oauth_metadata が入っているため、一緒に永続化して次回リフレッシュで
        # 同一 token_endpoint を使えるようにする（404フォールバック回避）。
        updates: dict[str, Any] = {
            "tokens": tokens.model_dump(mode="json", exclude_none=True),
            "issued_at": time.time(),
        }
        updates.update(self._metadata_updates())
        self._merge_write(**updates)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        data = self._read_raw()
        if not data or not data.get("client_info"):
            return None
        try:
            return OAuthClientInformationFull.model_validate(data["client_info"])
        except Exception as e:
            logger.warning("保存済みクライアント情報の復元に失敗しました（%s）", type(e).__name__)
            return None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._merge_write(
            client_info=client_info.model_dump(mode="json", exclude_none=True),
        )

    # ------------------------------------------------------------------
    # Step 4 用: 事業者情報（プレースホルダ）
    # ------------------------------------------------------------------
    def set_office_info(self, office_id: str | None, office_name: str | None) -> None:
        """認可先の事業者情報を記録する（Step 4 の事業者ガードで使用予定）。"""
        self._merge_write(office_id=office_id, office_name=office_name)

    def get_office_info(self) -> tuple[str | None, str | None]:
        data = self._read_raw() or {}
        return data.get("office_id"), data.get("office_name")


# ----------------------------------------------------------------------
# デフォルトの対話的ハンドラ（初回認可用）
# ----------------------------------------------------------------------
async def _default_redirect_handler(authorization_url: str) -> None:
    """認可URLをコンソールに表示し、ブラウザを起動する。"""
    print("\n" + "=" * 70)
    print("MFクラウド会計の認可が必要です。")
    print("ブラウザが自動で開かない場合は、以下のURLを手動で開いてください:")
    print(authorization_url)
    print("=" * 70 + "\n")
    try:
        webbrowser.open(authorization_url)
    except Exception:
        # ブラウザ起動失敗は致命的ではない（手動で開けばよい）
        pass


def _run_callback_server() -> tuple[str | None, str | None]:
    """localhost:8765 に一時HTTPサーバーを立て、認可コード/stateを1回受信する（同期・ブロッキング）。"""
    result: dict[str, str | None] = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server規約)
            parsed = urlparse(self.path)
            if parsed.path != CALLBACK_PATH:
                # favicon等はスルー
                self.send_response(404)
                self.end_headers()
                return
            qs = parse_qs(parsed.query)
            result["code"] = qs.get("code", [None])[0]
            result["state"] = qs.get("state", [None])[0]
            result["done"] = "1"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                "<html><head><meta charset='utf-8'></head><body>"
                "<h2>認可が完了しました。</h2>"
                "<p>このタブは閉じてOKです。</p>"
                "</body></html>".encode("utf-8")
            )

        def log_message(self, *args: Any) -> None:  # ログ抑制（コード値の漏洩防止）
            return

    server = HTTPServer((CALLBACK_HOST, CALLBACK_PORT), _Handler)
    try:
        # 認可コールバックを受け取るまで（favicon等は無視して）処理を続ける
        while "done" not in result:
            server.handle_request()
    finally:
        server.server_close()
    return result.get("code"), result.get("state")


async def _default_callback_handler() -> tuple[str, str | None]:
    """認可コールバックを受信して (code, state) を返す。stateは必ず返す（SDKが検証）。"""
    code, state = await asyncio.to_thread(_run_callback_server)
    if not code:
        raise RuntimeError("認可コードを受信できませんでした。認可をやり直してください。")
    return code, state


# ----------------------------------------------------------------------
# プロバイダ生成
# ----------------------------------------------------------------------
def _build_client_metadata() -> OAuthClientMetadata:
    return OAuthClientMetadata(
        client_name=CLIENT_NAME,
        redirect_uris=[REDIRECT_URI],  # pydanticがAnyUrlへ変換
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",  # PKCEパブリッククライアント
    )


def create_oauth_provider(
    profile: str,
    redirect_handler: Callable[[str], Awaitable[None]] | None = None,
    callback_handler: Callable[[], Awaitable[tuple[str, str | None]]] | None = None,
    *,
    server_url: str | None = None,
    interactive: bool = False,
) -> OAuthClientProvider:
    """プライミング済みの OAuthClientProvider を生成する。

    Args:
        profile: トークンファイル名（``tokens/{profile}.json``）。
        redirect_handler: 認可URL提示ハンドラ。None かつ interactive=True の場合は
            デフォルト（コンソール表示＋ブラウザ起動）を使用。
        callback_handler: 認可コールバック受信ハンドラ。None かつ interactive=True の場合は
            デフォルト（localhost:8765 一時HTTPサーバー）を使用。
        server_url: 接続先MCPサーバーURL（OAuthメタデータ探索の基点）。
            None の場合は config.MFC_CA_MCP_URL を使用。
        interactive: 初回認可（ブラウザ起動）を許可するか。
            False（既定・無人稼働）の場合、ハンドラ未指定なら None のままにし、
            トークン切れ等でブラウザが勝手に開くことを防ぐ（保存済みトークンでの
            リフレッシュのみ行い、不可なら明確なエラーを発生させる）。

    Returns:
        プライミング済み OAuthClientProvider（単一インスタンスで長期保持すること）。
    """
    if server_url is None:
        # 遅延importで循環参照を回避
        from config import MFC_CA_MCP_URL
        server_url = MFC_CA_MCP_URL

    storage = FileTokenStorage(profile)

    if interactive:
        redirect_handler = redirect_handler or _default_redirect_handler
        callback_handler = callback_handler or _default_callback_handler

    provider = OAuthClientProvider(
        server_url=server_url,
        client_metadata=_build_client_metadata(),
        storage=storage,
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
    )

    # storage に provider.context を紐付け、set_tokens 時にサーバーメタデータを
    # 永続化させる（初回認可・リフレッシュの双方で有効。無人・オフライン起動でも整合）。
    storage.bind_context(provider.context)

    _prime_provider(provider, storage)
    return provider


def _prime_provider(provider: OAuthClientProvider, storage: FileTokenStorage) -> None:
    """既知バグ(#1318)回避: 生成直後に保存済みトークンで context をプライミングする。

    SDKは初回リクエスト時に storage からトークンを読み込むが、その際 token_expiry_time が
    未設定のままだと期限切れトークンを有効と誤判定し、リフレッシュではなく再認可フローに
    落ちる。ここで token_expiry_time を先回り設定し、期限切れ時に確実にリフレッシュさせる。

    使用するcontext属性（mcp 1.28 で存在確認済み）:
    - ``provider.context.current_tokens`` / ``provider.context.client_info``
    - ``provider.context.oauth_metadata`` / ``provider.context.protected_resource_metadata``
    - ``provider.context.token_expiry_time``
    - ``provider._initialized``
    """
    stored = storage._read_raw()
    if not stored or not stored.get("tokens"):
        return

    try:
        tokens = OAuthToken.model_validate(stored["tokens"])
    except Exception as e:
        logger.warning("プライミング用トークンの復元に失敗（%s）", type(e).__name__)
        return

    provider.context.current_tokens = tokens

    if stored.get("client_info"):
        try:
            provider.context.client_info = OAuthClientInformationFull.model_validate(
                stored["client_info"]
            )
        except Exception as e:
            logger.warning("プライミング用クライアント情報の復元に失敗（%s）", type(e).__name__)

    # 保存済みのOAuthサーバーメタデータ（OASM）を復元する。
    # これが無いと _prime_provider で _initialized=True にした無音起動経路では
    # context.oauth_metadata が None のままとなり、SDKのリフレッシュが
    # server_url基底 + "/token" にフォールバックして MF beta で404になる。
    # 認可コード交換時と同一の token_endpoint をリフレッシュでも使うために復元する。
    if stored.get("oauth_metadata"):
        try:
            provider.context.oauth_metadata = OAuthMetadata.model_validate(
                stored["oauth_metadata"]
            )
        except Exception as e:
            logger.warning("保存済みOAuthメタデータの復元に失敗（%s）", type(e).__name__)

    # 保護リソースメタデータ（PRM）も復元する。リフレッシュ要求の resource パラメータ
    # （RFC 8707）を認可コード交換時と一致させ、サーバー側の拒否を防ぐ。
    if stored.get("protected_resource_metadata"):
        try:
            provider.context.protected_resource_metadata = (
                ProtectedResourceMetadata.model_validate(
                    stored["protected_resource_metadata"]
                )
            )
        except Exception as e:
            logger.warning("保存済み保護リソースメタデータの復元に失敗（%s）", type(e).__name__)

    issued_at = stored.get("issued_at")
    expires_in = tokens.expires_in
    if issued_at and expires_in:
        # 5分前倒し（先回りリフレッシュ）。期限切れなら is_token_valid() が False を返し、
        # can_refresh_token() が True ならSDKが自動でリフレッシュする。
        provider.context.token_expiry_time = float(issued_at) + float(expires_in) - _EXPIRY_SKEW_SECONDS
    else:
        # issued_at / expires_in のいずれかが欠落している場合は「即時期限切れ」扱いにする。
        # token_expiry_time を None のままにすると SDK の is_token_valid() が「常に有効」と
        # 誤判定し（バグ#1318 の本質）、期限切れトークンで送信→401→無人稼働では英語の
        # 生例外で失敗する。ここで過去時刻を入れておけば、refresh_token があれば次回
        # リクエストで SDK が安全にリフレッシュを試み、無ければ明確に失敗させられる。
        provider.context.token_expiry_time = time.time() - 1

    # storage からの再読込をスキップし、上でプライミングした状態を使わせる
    provider._initialized = True


# ----------------------------------------------------------------------
# 補助関数
# ----------------------------------------------------------------------
def has_valid_tokens(profile: str) -> bool:
    """保存済みトークンで（リフレッシュ含め）接続可能かを判定する。

    アクセストークンが存在し、かつ「未期限切れ」または「リフレッシュトークンを保持」
    していれば True。無人稼働の可否判定に使う。トークン値は一切参照・出力しない。
    """
    storage = FileTokenStorage(profile)
    data = storage._read_raw()
    if not data or not data.get("tokens"):
        return False
    tokens_raw = data["tokens"]
    if not tokens_raw.get("access_token"):
        return False

    # リフレッシュトークンがあれば期限切れでも再取得可能
    if tokens_raw.get("refresh_token"):
        return True

    # リフレッシュトークンが無い場合はアクセストークンの有効期限で判定
    issued_at = data.get("issued_at")
    expires_in = tokens_raw.get("expires_in")
    if issued_at and expires_in:
        return time.time() < (float(issued_at) + float(expires_in) - _EXPIRY_SKEW_SECONDS)
    # 期限情報（issued_at / expires_in）が欠落している場合は _prime_provider と同方針で
    # 「即時期限切れ」扱いに統一する。リフレッシュトークンも無い（上でreturn済み）ため
    # 復旧不能 → 無効と判定する。
    return False


def load_office_info(profile: str) -> tuple[str | None, str | None]:
    """保存済みの事業者情報（office_id, office_name）を返す（Step 4用）。"""
    return FileTokenStorage(profile).get_office_info()


def token_issued_at(profile: str) -> float | None:
    """保存済みトークンの ``issued_at``（epoch秒）を返す。無ければ None。

    接続前後で値が変化したか（＝set_tokensが呼ばれ、リフレッシュ/再認可で
    トークンが更新されたか）を判定し、接続経路を区別するために使う。トークン値は
    一切参照・出力しない。
    """
    data = FileTokenStorage(profile)._read_raw() or {}
    val = data.get("issued_at")
    try:
        return float(val) if val is not None else None
    except (TypeError, ValueError):
        return None
