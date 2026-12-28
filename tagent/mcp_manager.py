"""MCP 服务连接测试：stdio / streamable-http / SSE，探测 list_tools。"""

from __future__ import annotations

import asyncio
import os
import sys
from typing import Any

from tagent import config
from tagent.util import now_iso


def _resolve_command(cmd: str) -> str:
    cmd = (cmd or "").strip()
    if cmd in ("", "python", "python3", "python.exe"):
        return sys.executable
    return cmd


def _tool_dict(tool: Any) -> dict:
    schema = getattr(tool, "input_schema", None)
    if schema is None:
        schema = getattr(tool, "inputSchema", None)
    return {
        "name": getattr(tool, "name", ""),
        "description": getattr(tool, "description", "") or "",
        "input_schema": schema or {},
    }


async def _list_tools(cfg: dict) -> list[dict]:
    from mcp import ClientSession

    transport = cfg.get("transport") or "stdio"
    timeout = 20

    if transport == "stdio":
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client

        env = {**os.environ, **{str(k): str(v) for k, v in (cfg.get("env") or {}).items()}}
        params = StdioServerParameters(
            command=_resolve_command(cfg.get("command") or "python"),
            args=list(cfg.get("args") or []),
            env=env,
            cwd=str(config.ROOT),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(), timeout=timeout)
                result = await asyncio.wait_for(session.list_tools(), timeout=timeout)
                return [_tool_dict(t) for t in result.tools]

    url = (cfg.get("url") or "").strip()
    headers = {str(k): str(v) for k, v in (cfg.get("headers") or {}).items()}
    if not url:
        raise ValueError("请填写 MCP 服务地址（URL）")

    if transport == "sse":
        from mcp.client.sse import sse_client

        async with sse_client(url, headers=headers or None) as (read, write):
            async with ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(), timeout=timeout)
                result = await asyncio.wait_for(session.list_tools(), timeout=timeout)
                return [_tool_dict(t) for t in result.tools]

    # streamable_http
    from mcp.client.streamable_http import streamable_http_client

    if headers:
        import httpx2

        async with httpx2.AsyncClient(headers=headers, timeout=timeout) as client:
            async with streamable_http_client(url, http_client=client) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=timeout)
                    result = await asyncio.wait_for(session.list_tools(), timeout=timeout)
                    return [_tool_dict(t) for t in result.tools]

    async with streamable_http_client(url) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=timeout)
            result = await asyncio.wait_for(session.list_tools(), timeout=timeout)
            return [_tool_dict(t) for t in result.tools]


def _format_error(exc: BaseException) -> str:
    text = str(exc).strip() or repr(exc)
    # ExceptionGroup 展开第一条可用信息
    inner = getattr(exc, "exceptions", None)
    if inner:
        try:
            text = _format_error(inner[0])
        except Exception:
            pass
    return text[:500]


def _probe_sync(cfg: dict) -> dict:
    try:
        tools = asyncio.run(asyncio.wait_for(_list_tools(cfg), timeout=35))
        return {"ok": True, "tools": tools, "error": None}
    except BaseException as exc:  # noqa: BLE001 - 任何失败都要转成可展示的错误
        return {"ok": False, "tools": [], "error": _format_error(exc)}


async def test_mcp_server(cfg: dict) -> dict:
    """在独立线程 / 事件循环中探测 MCP 服务，返回 {ok, tools, error, checked_at}。"""
    result = await asyncio.to_thread(_probe_sync, cfg)
    result["checked_at"] = now_iso()
    return result