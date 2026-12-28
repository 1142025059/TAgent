"""FastAPI 接口层：用户对话 SSE + Skills / MCP / 工具 / 运行记录 / 概览。"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse

from tagent import config, mcp_manager, runtime, store, tools
from tagent.grading import build_overview, trace_summary
from tagent.models import (
    ChatRequest,
    McpServerCreate,
    McpServerUpdate,
    SessionCreate,
    SkillCreate,
    SkillUpdate,
)
from tagent.util import now_iso

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")


# ---------------------------------------------------------------------------
# 校验 / 辅助
# ---------------------------------------------------------------------------

def _make_unique_id(name: str, exists) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:28]
    if len(base) < 2 or not _ID_RE.match(base):
        base = "item"
    candidate = base
    n = 2
    while exists(candidate):
        candidate = f"{base[:28]}-{n}"
        n += 1
    return candidate


def _validate_skill(data: dict) -> None:
    allowed = data.get("allowed_tools") or []
    unknown = [t for t in allowed if t not in tools.BUILTIN_TOOLS]
    if unknown:
        raise HTTPException(status_code=422, detail=f"allowed_tools 包含未知工具：{'、'.join(unknown)}")
    for i, step in enumerate(data.get("steps") or []):
        tool_id = step.get("tool")
        if tool_id and tool_id not in tools.BUILTIN_TOOLS:
            raise HTTPException(status_code=422, detail=f"步骤 {i + 1} 引用了未知工具：{tool_id}")
        when = step.get("when")
        if when:
            try:
                compile(when, "<when>", "eval")
            except SyntaxError as exc:
                raise HTTPException(status_code=422, detail=f"步骤 {i + 1} 的条件表达式语法错误：{exc.msg}") from exc


def _validate_mcp(data: dict) -> None:
    transport = data.get("transport") or "stdio"
    if transport == "stdio":
        if not (data.get("command") or "").strip():
            raise HTTPException(status_code=422, detail="stdio 类型需要填写启动命令")
    elif not (data.get("url") or "").strip():
        raise HTTPException(status_code=422, detail="HTTP / SSE 类型需要填写服务 URL")


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# ---------------------------------------------------------------------------
# 应用
# ---------------------------------------------------------------------------

def create_app() -> FastAPI:
    app = FastAPI(
        title="TAgent",
        description="客服形态的 Agent 工作台：LangGraph SOP 编排 + Trace 评测 + Skills / MCP 管理",
        version="0.1.0",
    )
    store.ensure_storage()

    # ---- 页面 ----
    @app.get("/", include_in_schema=False)
    async def index() -> RedirectResponse:
        return RedirectResponse(url="/chat")

    @app.get("/chat", include_in_schema=False)
    async def chat_page() -> FileResponse:
        return FileResponse(config.WEB_DIR / "chat.html", media_type="text/html; charset=utf-8")

    @app.get("/admin", include_in_schema=False)
    async def admin_page() -> FileResponse:
        return FileResponse(config.WEB_DIR / "admin.html", media_type="text/html; charset=utf-8")

    # ---- 健康检查 / 概览 ----
    @app.get("/api/health")
    async def health() -> dict:
        llm = config.llm_settings()
        return {
            "ok": True,
            "mode": config.current_mode(),
            "model": llm["model"] if llm["enabled"] else None,
            "time": now_iso(),
            "version": "0.1.0",
        }

    @app.get("/api/overview")
    async def overview() -> dict:
        return build_overview()

    # ---- 会话 ----
    @app.get("/api/sessions")
    async def list_sessions() -> dict:
        return {"items": store.list_sessions()}

    @app.post("/api/sessions", status_code=201)
    async def create_session(payload: SessionCreate | None = None) -> dict:
        return store.create_session(payload.title if payload else None)

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str) -> dict:
        session = store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        return session

    @app.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str) -> dict:
        if not store.delete_session(session_id):
            raise HTTPException(status_code=404, detail="会话不存在")
        return {"ok": True}

    # ---- 对话（SSE 流） ----
    @app.post("/api/chat")
    async def chat(payload: ChatRequest):
        session = store.get_session(payload.session_id) if payload.session_id else None
        if session is None:
            session = store.create_session()

        async def gen():
            try:
                async for event, data in runtime.stream_turn(session, payload.message):
                    yield _sse(event, data)
            except Exception as exc:  # noqa: BLE001 - 流式接口兜底
                yield _sse("error", {"message": f"服务异常：{exc}"})

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ---- Skills ----
    @app.get("/api/skills")
    async def list_skills() -> dict:
        return {"items": store.list_skills()}

    @app.post("/api/skills", status_code=201)
    async def create_skill(payload: SkillCreate) -> dict:
        data = payload.model_dump()
        skill_id = data.pop("id", None) or _make_unique_id(data["name"], lambda x: store.get_skill(x) is not None)
        if not _ID_RE.match(skill_id):
            raise HTTPException(status_code=422, detail="技能 ID 只能包含小写字母、数字、- 和 _，长度 2-40")
        if store.get_skill(skill_id) is not None:
            raise HTTPException(status_code=409, detail=f"技能 ID 已存在：{skill_id}")
        _validate_skill(data)
        ts = now_iso()
        skill = {"id": skill_id, **data, "version": 1, "created_at": ts, "updated_at": ts}
        skill["steps"] = store.normalize_skill_steps(skill.get("steps") or [])
        return store.save_skill(skill)

    @app.put("/api/skills/{skill_id}")
    async def update_skill(skill_id: str, payload: SkillUpdate) -> dict:
        existing = store.get_skill(skill_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="技能不存在")
        data = payload.model_dump()
        _validate_skill(data)
        updated = {
            **existing,
            **data,
            "id": skill_id,
            "version": int(existing.get("version") or 1) + 1,
            "created_at": existing.get("created_at") or now_iso(),
            "updated_at": now_iso(),
        }
        updated["steps"] = store.normalize_skill_steps(updated.get("steps") or [])
        return store.save_skill(updated)

    @app.delete("/api/skills/{skill_id}")
    async def delete_skill(skill_id: str) -> dict:
        if not store.delete_skill(skill_id):
            raise HTTPException(status_code=404, detail="技能不存在")
        return {"ok": True}

    # ---- 工具（内置 + MCP 已发现） ----
    @app.get("/api/tools")
    async def list_tools() -> dict:
        mcp_tools: list[dict] = []
        for server in store.list_mcp():
            for t in server.get("tools") or []:
                schema = t.get("input_schema") or {}
                props = schema.get("properties") or {}
                required = set(schema.get("required") or [])
                mcp_tools.append(
                    {
                        "id": f"mcp:{server['id']}:{t.get('name')}",
                        "name": t.get("name"),
                        "description": t.get("description") or "",
                        "source": "mcp",
                        "server_id": server["id"],
                        "server_name": server.get("name"),
                        "enabled": bool(server.get("enabled")),
                        "params": [
                            {
                                "name": k,
                                "type": (v or {}).get("type", "string"),
                                "required": k in required,
                                "description": (v or {}).get("description", ""),
                            }
                            for k, v in props.items()
                        ],
                    }
                )
        return {"builtin": tools.list_builtin_tools(), "mcp": mcp_tools}

    # ---- MCP 服务管理 ----
    @app.get("/api/mcp")
    async def list_mcp() -> dict:
        return {"items": store.list_mcp()}

    @app.post("/api/mcp", status_code=201)
    async def create_mcp(payload: McpServerCreate) -> dict:
        data = payload.model_dump()
        mcp_id = data.pop("id", None) or _make_unique_id(data["name"], lambda x: store.get_mcp(x) is not None)
        if not _ID_RE.match(mcp_id):
            raise HTTPException(status_code=422, detail="MCP ID 只能包含小写字母、数字、- 和 _，长度 2-40")
        if store.get_mcp(mcp_id) is not None:
            raise HTTPException(status_code=409, detail=f"MCP 服务 ID 已存在：{mcp_id}")
        _validate_mcp(data)
        server = {
            "id": mcp_id,
            **data,
            "status": "untested",
            "tools": [],
            "last_checked": None,
            "last_error": None,
        }
        return store.save_mcp(server)

    @app.put("/api/mcp/{mcp_id}")
    async def update_mcp(mcp_id: str, payload: McpServerUpdate) -> dict:
        existing = store.get_mcp(mcp_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="MCP 服务不存在")
        data = payload.model_dump()
        _validate_mcp(data)
        server = {
            **existing,
            **data,
            "id": mcp_id,
            "status": "untested",
            "tools": [],
            "last_checked": None,
            "last_error": None,
        }
        return store.save_mcp(server)

    @app.delete("/api/mcp/{mcp_id}")
    async def delete_mcp(mcp_id: str) -> dict:
        if not store.delete_mcp(mcp_id):
            raise HTTPException(status_code=404, detail="MCP 服务不存在")
        return {"ok": True}

    @app.post("/api/mcp/{mcp_id}/test")
    async def test_mcp(mcp_id: str) -> dict:
        server = store.get_mcp(mcp_id)
        if server is None:
            raise HTTPException(status_code=404, detail="MCP 服务不存在")
        result = await mcp_manager.test_mcp_server(server)
        server["status"] = "connected" if result["ok"] else "error"
        server["tools"] = result["tools"]
        server["last_checked"] = result["checked_at"]
        server["last_error"] = result["error"]
        store.save_mcp(server)
        return {"ok": result["ok"], "error": result["error"], "server": server}

    # ---- 运行记录（Trace）与评测 ----
    @app.get("/api/traces")
    async def list_traces(limit: int = Query(default=100, ge=1, le=500)) -> dict:
        items = [trace_summary(t) for t in store.list_traces(limit=limit)]
        return {"items": items}

    @app.get("/api/traces/{trace_id}")
    async def get_trace(trace_id: str) -> dict:
        trace = store.get_trace(trace_id)
        if trace is None:
            raise HTTPException(status_code=404, detail="运行记录不存在")
        return trace

    return app


app = create_app()