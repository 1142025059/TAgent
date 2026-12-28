"""pytest 公共配置：数据目录指向临时目录，并强制使用 SOP 演示模式。"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 必须在导入 tagent 之前设置：config 在 import 时解析这些环境变量
_TMP_DATA = Path(tempfile.mkdtemp(prefix="tagent_test_"))
os.environ["TAGENT_DATA_DIR"] = str(_TMP_DATA)
os.environ["TAGENT_ENV_FILE"] = str(_TMP_DATA / "no-such.env")
for _key in ("TAGENT_LLM_API_KEY", "OPENAI_API_KEY", "TAGENT_LLM_BASE_URL", "OPENAI_BASE_URL", "TAGENT_LLM_MODEL"):
    os.environ.pop(_key, None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from tagent import config, store  # noqa: E402


def _wipe_data() -> None:
    """清空数据目录并重新写入种子数据，保证每个测试互相独立。"""
    if config.DATA_DIR.exists():
        shutil.rmtree(config.DATA_DIR, ignore_errors=True)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    store.ensure_storage()


@atexit.register
def _cleanup() -> None:
    shutil.rmtree(_TMP_DATA, ignore_errors=True)


def parse_sse(text: str) -> list[tuple[str, dict]]:
    """把 text/event-stream 文本解析成 [(event, data), ...]。"""
    events: list[tuple[str, dict]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        name = "message"
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:"):].strip())
        if data_lines:
            events.append((name, json.loads("\n".join(data_lines))))
    return events


@pytest.fixture(scope="session")
def app():
    from tagent.api import create_app

    return create_app()


@pytest.fixture()
def client(app):
    _wipe_data()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def chat(client):
    """发送一轮对话（POST /api/chat），返回 (events, done)。

    events 为解析后的全部 SSE 事件 [(event_name, data), ...]；done 为最后一个 done 事件的数据。
    """

    def _chat(message: str, session_id: str | None = None):
        payload: dict = {"message": message}
        if session_id:
            payload["session_id"] = session_id
        resp = client.post("/api/chat", json=payload)
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(resp.text)
        done_list = [data for name, data in events if name == "done"]
        assert done_list, f"SSE 流缺少 done 事件：{events}"
        return events, done_list[-1]

    return _chat