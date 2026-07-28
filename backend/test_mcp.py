"""MCP接続テスト v3: Streamable HTTP トランスポートで接続"""
import asyncio
import traceback
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

MFC_CA_URL = "https://alpha.mcp.developers.biz.moneyforward.com/mcp/ca/v3"

async def test_connection():
    print(f"Connecting to: {MFC_CA_URL}")
    print(f"Transport: Streamable HTTP (POST)")
    print("=" * 50)

    try:
        async with streamablehttp_client(MFC_CA_URL) as (read, write, _):
            print("Streamable HTTP connection OK")
            async with ClientSession(read, write) as session:
                await session.initialize()
                print("Session initialized OK")
                result = await session.list_tools()
                print(f"Tools found: {len(result.tools)}")
                for t in result.tools:
                    print(f"  - {t.name}")
    except ExceptionGroup as eg:
        print(f"ExceptionGroup with {len(eg.exceptions)} sub-exception(s):")
        for i, exc in enumerate(eg.exceptions):
            print(f"\n--- Sub-exception {i+1} ---")
            print(f"Type: {type(exc).__name__}")
            print(f"Message: {exc}")
            traceback.print_exception(type(exc), exc, exc.__traceback__)
    except Exception as e:
        print(f"ERROR: {type(e).__name__}: {e}")
        traceback.print_exc()

if __name__ == "__main__":
    asyncio.run(test_connection())
