"""内置演示 MCP 服务（stdio）：会员积分 / 优惠券查询。

启动：python -m tagent.demo_mcp_server
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("tagent-crm")

_MEMBERS = {
    "2211": {"phone": "138****2211", "name": "林晓", "level": "黄金会员", "points": 3280},
    "4433": {"phone": "137****4433", "name": "周雨桐", "level": "白银会员", "points": 1260},
}


@mcp.tool()
def query_member_points(phone: str) -> dict:
    """查询会员积分与等级（演示数据，支持手机号或手机号后四位）。"""
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    tail = digits[-4:]
    info = _MEMBERS.get(tail)
    if not info:
        return {
            "found": False,
            "phone": phone,
            "level": "普通会员",
            "points": 120,
            "message": "未查询到该会员的更多记录，按普通会员展示",
        }
    return {"found": True, **info}


@mcp.tool()
def list_member_coupons(level: str = "黄金会员") -> dict:
    """查询会员等级可用的优惠券（演示数据）。"""
    coupons = {
        "黄金会员": [
            {"id": "CP-101", "title": "满 200 减 20", "expires_in_days": 15},
            {"id": "CP-102", "title": "满 500 减 40", "expires_in_days": 7},
        ],
        "白银会员": [
            {"id": "CP-201", "title": "满 150 减 10", "expires_in_days": 10},
        ],
    }
    items = coupons.get(level) or [{"id": "CP-001", "title": "满 100 减 5", "expires_in_days": 7}]
    return {"level": level, "coupons": items}


if __name__ == "__main__":
    mcp.run("stdio")