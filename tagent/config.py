"""全局配置：路径、数据目录、LLM 接入设置。"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """读取项目根目录的 .env（不覆盖已存在的环境变量）。"""
    env_file = Path(os.environ.get("TAGENT_ENV_FILE", ROOT / ".env"))
    if not env_file.exists():
        return
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


_load_dotenv()

DATA_DIR = Path(os.environ.get("TAGENT_DATA_DIR") or (ROOT / "var")).resolve()
SKILLS_FILE = DATA_DIR / "skills.json"
MCP_FILE = DATA_DIR / "mcp.json"
SESSIONS_DIR = DATA_DIR / "sessions"
TRACES_DIR = DATA_DIR / "traces"
MOCK_DB_FILE = DATA_DIR / "mock_db.json"

WEB_DIR = Path(__file__).resolve().parent / "web"


def llm_settings() -> dict:
    """OpenAI 兼容接口的模型配置。缺省时用内置 SOP 演示模式。"""
    api_key = os.environ.get("TAGENT_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
    base_url = os.environ.get("TAGENT_LLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or ""
    model = os.environ.get("TAGENT_LLM_MODEL") or "gpt-4o-mini"
    return {
        "enabled": bool(api_key),
        "api_key": api_key,
        "base_url": base_url or None,
        "model": model,
    }


def current_mode() -> str:
    """sop = 内置规则 SOP 演示模式；llm = 接入大模型的在线模式。"""
    return "llm" if llm_settings()["enabled"] else "sop"