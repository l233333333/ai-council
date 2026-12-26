"""MCP 服务器自测：列出工具 + 对微型样本目录跑一次 evidence_scan。

用法：
    uv run python scripts/test_mcp.py
"""
import asyncio
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fastmcp import Client  # noqa: E402

from backend.mcp_server import mcp  # noqa: E402


async def main() -> None:
    sample = pathlib.Path("data/samples/hello")
    sample.mkdir(parents=True, exist_ok=True)
    (sample / "hello.py").write_text(
        '"""示例模块。"""\n\n\ndef add(a: int, b: int) -> int:\n'
        "    return a + b\n",
        encoding="utf-8",
    )

    async with Client(mcp) as client:
        tools = await client.list_tools()
        print("MCP 工具列表:", [t.name for t in tools])

        result = await client.call_tool(
            "evidence_scan", {"target": str(sample.resolve())}
        )
        payload = result.structured_content or {}
        if not payload and result.content:
            payload = json.loads(result.content[0].text)
        for item in payload.get("items", []):
            print(f"  {item['tool']:<14} {item['status']:<8} "
                  f"{(item.get('summary') or item.get('error') or '')[:80]}")


if __name__ == "__main__":
    asyncio.run(main())
