"""通用小工具。"""

from __future__ import annotations

from datetime import datetime


def now_iso() -> str:
    """带本地时区偏移的 ISO 时间字符串。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_id(prefix: str, length: int = 10) -> str:
    import uuid

    return f"{prefix}_{uuid.uuid4().hex[:length]}"