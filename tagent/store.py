"""JSON 文件持久化：skills / mcp / sessions / traces。"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from tagent import config
from tagent.seed import seed_mcp_servers, seed_skills
from tagent.util import new_id, now_iso

_lock = threading.RLock()
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


# ---------------------------------------------------------------------------
# 基础读写
# ---------------------------------------------------------------------------

def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def ensure_storage() -> None:
    """首次启动时创建目录并写入种子数据。"""
    with _lock:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        config.SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        config.TRACES_DIR.mkdir(parents=True, exist_ok=True)
        if not config.SKILLS_FILE.exists():
            skills = seed_skills()
            ts = now_iso()
            for s in skills:
                s["created_at"] = s["created_at"] or ts
                s["updated_at"] = s["updated_at"] or ts
            _write_json(config.SKILLS_FILE, skills)
        if not config.MCP_FILE.exists():
            _write_json(config.MCP_FILE, seed_mcp_servers())


# ---------------------------------------------------------------------------
# 技能 Skills
# ---------------------------------------------------------------------------

def normalize_skill_steps(steps: list[dict]) -> list[dict]:
    out = []
    for i, step in enumerate(steps):
        s = dict(step)
        s["id"] = (s.get("id") or "").strip() or f"s{i + 1}"
        if not (s.get("title") or "").strip():
            s["title"] = s.get("tool") or ("回复" if not s.get("tool") else s["id"])
        s.setdefault("args", {})
        s.setdefault("when", None)
        s.setdefault("save_as", None)
        s.setdefault("confirm", False)
        out.append(s)
    return out


def list_skills() -> list[dict]:
    ensure_storage()
    with _lock:
        data = _read_json(config.SKILLS_FILE, [])
        return data if isinstance(data, list) else []


def get_skill(skill_id: str) -> dict | None:
    for s in list_skills():
        if s.get("id") == skill_id:
            return s
    return None


def save_skill(skill: dict) -> dict:
    with _lock:
        skills = list_skills()
        skill = dict(skill)
        skill["steps"] = normalize_skill_steps(skill.get("steps") or [])
        for i, s in enumerate(skills):
            if s.get("id") == skill["id"]:
                skills[i] = skill
                break
        else:
            skills.append(skill)
        _write_json(config.SKILLS_FILE, skills)
        return skill


def delete_skill(skill_id: str) -> bool:
    with _lock:
        skills = list_skills()
        remaining = [s for s in skills if s.get("id") != skill_id]
        if len(remaining) == len(skills):
            return False
        _write_json(config.SKILLS_FILE, remaining)
        return True


# ---------------------------------------------------------------------------
# MCP 服务
# ---------------------------------------------------------------------------

def list_mcp() -> list[dict]:
    ensure_storage()
    with _lock:
        data = _read_json(config.MCP_FILE, [])
        return data if isinstance(data, list) else []


def get_mcp(mcp_id: str) -> dict | None:
    for m in list_mcp():
        if m.get("id") == mcp_id:
            return m
    return None


def save_mcp(server: dict) -> dict:
    with _lock:
        servers = list_mcp()
        for i, m in enumerate(servers):
            if m.get("id") == server["id"]:
                servers[i] = server
                break
        else:
            servers.append(server)
        _write_json(config.MCP_FILE, servers)
        return server


def delete_mcp(mcp_id: str) -> bool:
    with _lock:
        servers = list_mcp()
        remaining = [m for m in servers if m.get("id") != mcp_id]
        if len(remaining) == len(servers):
            return False
        _write_json(config.MCP_FILE, remaining)
        return True


# ---------------------------------------------------------------------------
# 会话 Sessions
# ---------------------------------------------------------------------------

def _session_file(session_id: str) -> Path | None:
    if not _SAFE_ID.match(session_id or ""):
        return None
    return config.SESSIONS_DIR / f"{session_id}.json"


def create_session(title: str | None = None) -> dict:
    ensure_storage()
    ts = now_iso()
    session = {
        "id": new_id("s"),
        "title": (title or "新对话").strip() or "新对话",
        "created_at": ts,
        "updated_at": ts,
        "messages": [],
        "pending": None,
        "awaiting": None,
    }
    save_session(session)
    return session


def get_session(session_id: str) -> dict | None:
    path = _session_file(session_id)
    if path is None or not path.exists():
        return None
    data = _read_json(path, None)
    return data if isinstance(data, dict) else None


def save_session(session: dict) -> dict:
    path = _session_file(session.get("id", ""))
    if path is None:
        raise ValueError("非法会话 ID")
    session["updated_at"] = now_iso()
    with _lock:
        _write_json(path, session)
    return session


def delete_session(session_id: str) -> bool:
    path = _session_file(session_id)
    if path is None or not path.exists():
        return False
    try:
        path.unlink()
        return True
    except OSError:
        return False


def list_sessions() -> list[dict]:
    ensure_storage()
    out: list[dict] = []
    for path in config.SESSIONS_DIR.glob("*.json"):
        data = _read_json(path, None)
        if not isinstance(data, dict):
            continue
        messages = data.get("messages") or []
        last = messages[-1] if messages else None
        out.append(
            {
                "id": data.get("id"),
                "title": data.get("title") or "新对话",
                "created_at": data.get("created_at"),
                "updated_at": data.get("updated_at"),
                "message_count": len(messages),
                "last_message": (last.get("content") or "")[:60] if isinstance(last, dict) else "",
                "last_role": last.get("role") if isinstance(last, dict) else None,
                "has_pending": bool(data.get("pending")),
            }
        )
    out.sort(key=lambda s: s.get("updated_at") or "", reverse=True)
    return out


def append_message(session: dict, role: str, content: str, **extra: Any) -> dict:
    message = {"id": new_id("m"), "role": role, "content": content, "created_at": now_iso()}
    message.update({k: v for k, v in extra.items() if v is not None})
    session.setdefault("messages", []).append(message)
    if role == "user" and (session.get("title") in (None, "", "新对话")):
        session["title"] = content.strip().replace("\n", " ")[:22] or "新对话"
    save_session(session)
    return message


# ---------------------------------------------------------------------------
# 运行记录 Traces
# ---------------------------------------------------------------------------

def _trace_file(trace_id: str) -> Path | None:
    if not _SAFE_ID.match(trace_id or ""):
        return None
    return config.TRACES_DIR / f"{trace_id}.json"


def save_trace(trace: dict) -> None:
    path = _trace_file(trace.get("id", ""))
    if path is None:
        return
    with _lock:
        _write_json(path, trace)


def get_trace(trace_id: str) -> dict | None:
    path = _trace_file(trace_id)
    if path is None or not path.exists():
        return None
    data = _read_json(path, None)
    return data if isinstance(data, dict) else None


def list_traces(limit: int = 200) -> list[dict]:
    ensure_storage()
    traces: list[dict] = []
    for path in config.TRACES_DIR.glob("*.json"):
        data = _read_json(path, None)
        if isinstance(data, dict):
            traces.append(data)
    traces.sort(key=lambda t: t.get("created_at") or "", reverse=True)
    return traces[:limit]