"""MCP 服务连接测试：stdio / streamable-http / SSE，探测 list_tools。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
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


def _probe_in_thread_sync(cfg: dict) -> dict:
    """服务进程内探测（仅单测 / 无运行中事件循环场景使用）。"""
    try:
        tools = asyncio.run(asyncio.wait_for(_list_tools(cfg), timeout=35))
        return {"ok": True, "tools": tools, "error": None}
    except BaseException as exc:  # noqa: BLE001 - 任何失败都要转成可展示的错误
        return {"ok": False, "tools": [], "error": _format_error(exc)}


def _probe_sync(cfg: dict) -> dict:
    """在独立子进程中探测 MCP 服务，隔离事件循环与子进程异常。

    不能把 ``asyncio.run`` 放到工作线程里直接跑：在 Windows 上，服务主事件循环
    运行期间于工作线程新建并关闭 ProactorEventLoop 会干扰同进程其它 I/O 完成端口，
    导致整个服务进程崩溃（WinError 995 / InvalidStateError）。独立子进程隔离后，
    超时、崩溃、依赖缺失都只影响探测进程本身，主服务始终可用。
    """
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": str(config.ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
    }
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "tagent.mcp_manager", json.dumps(cfg, ensure_ascii=False)],
            cwd=str(config.ROOT),
            env=env,
            capture_output=True,
            timeout=45,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "tools": [], "error": "探测超时（超过 45 秒），请检查 MCP 服务是否可正常启动"}
    except OSError as exc:
        return {"ok": False, "tools": [], "error": f"无法启动探测进程：{exc}"}
    out = proc.stdout.decode("utf-8", errors="replace")
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and "ok" in data:
                return {"ok": bool(data["ok"]), "tools": data.get("tools") or [], "error": data.get("error")}
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    return {"ok": False, "tools": [], "error": err[-300:] or f"探测子进程异常退出（code={proc.returncode}）"}


async def test_mcp_server(cfg: dict) -> dict:
    """探测 MCP 服务（独立子进程隔离），返回 {ok, tools, error, checked_at}。"""
    result = await asyncio.to_thread(_probe_sync, cfg)
    result["checked_at"] = now_iso()
    return result


def _cli() -> None:
    raw = sys.argv[1] if len(sys.argv) > 1 else "{}"
    try:
        cfg = json.loads(raw)
    except ValueError as exc:
        payload = {"ok": False, "tools": [], "error": f"探测参数不是合法 JSON：{exc}"}
    else:
        payload = _probe_in_thread_sync(cfg)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()


if __name__ == "__main__":
    _cli()