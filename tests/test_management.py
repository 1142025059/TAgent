"""管理端接口：Skills / MCP / 工具库 / 运行记录。"""

import re


def _skill_payload(**overrides):
    payload = {
        "id": "member_points",
        "name": "会员积分查询",
        "description": "查询会员积分（测试技能）",
        "category": "会员服务",
        "icon": "⭐",
        "enabled": True,
        "triggers": ["积分", "会员等级"],
        "allowed_tools": ["query_order"],
        "instructions": "调用 query_order 查询并回复",
        "steps": [{"title": "", "tool": "query_order", "args": {}, "when": None, "save_as": "order", "confirm": False}],
        "reply_template": "订单 {{ order.id }} 当前状态：{{ order.status }}",
        "grader": {"required_tools": None, "forbidden_tools": [], "max_tool_calls": None, "output_contains": []},
    }
    payload.update(overrides)
    return payload


def _skill_update_payload(skill, **overrides):
    """把已有技能转成 PUT /api/skills/{id} 的载荷。"""
    keys = ("name", "description", "category", "icon", "enabled", "triggers", "allowed_tools", "instructions", "steps", "reply_template", "grader")
    payload = {k: skill[k] for k in keys}
    payload.update(overrides)
    return payload


def test_skill_crud_and_validation(client):
    r = client.post("/api/skills", json=_skill_payload())
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["id"] == "member_points"
    assert created["version"] == 1
    # 步骤会被归一化：空 id 自动生成 s1，空 title 用工具名补全
    assert created["steps"][0]["id"] == "s1"
    assert created["steps"][0]["title"] == "query_order"
    assert created["created_at"] and created["updated_at"]

    # 冲突 / 非法 ID / 未知工具 / 非法条件表达式
    assert client.post("/api/skills", json=_skill_payload()).status_code == 409
    assert client.post("/api/skills", json=_skill_payload(id="Bad ID!")).status_code == 422
    assert client.post("/api/skills", json=_skill_payload(id="x")).status_code == 422
    assert client.post("/api/skills", json=_skill_payload(id="bad-tool", allowed_tools=["nope"])).status_code == 422
    r = client.post("/api/skills", json=_skill_payload(id="bad-when", steps=[{"title": "x", "tool": "query_order", "when": "order.get("}]))
    assert r.status_code == 422
    assert "条件表达式" in r.json()["detail"]
    assert client.post("/api/skills", json=_skill_payload(id="bad-step-tool", steps=[{"title": "x", "tool": "query_logistic"}])).status_code == 422

    # 留空 ID 自动生成
    r = client.post("/api/skills", json=_skill_payload(id=None, name="Auto Skill"))
    assert r.status_code == 201
    auto_id = r.json()["id"]
    assert re.match(r"^[a-z0-9][a-z0-9_-]{1,39}$", auto_id)

    # 更新：version + 1
    upd = _skill_payload()
    upd.pop("id")
    upd["name"] = "会员积分查询 v2"
    upd["enabled"] = False
    r = client.put("/api/skills/member_points", json=upd)
    assert r.status_code == 200
    updated = r.json()
    assert updated["version"] == 2
    assert updated["name"] == "会员积分查询 v2"
    assert updated["enabled"] is False
    assert client.put("/api/skills/no_such_skill", json=upd).status_code == 404

    ids = [s["id"] for s in client.get("/api/skills").json()["items"]]
    assert len(ids) == 6
    assert "member_points" in ids and auto_id in ids

    assert client.delete("/api/skills/member_points").json()["ok"] is True
    assert client.delete("/api/skills/member_points").status_code == 404
    assert "member_points" not in [s["id"] for s in client.get("/api/skills").json()["items"]]


def test_disabled_skill_is_not_routed(client, chat):
    skills = client.get("/api/skills").json()["items"]
    handoff = next(s for s in skills if s["id"] == "handoff_human")

    r = client.put("/api/skills/handoff_human", json=_skill_update_payload(handoff, enabled=False))
    assert r.status_code == 200
    _, done = chat("转人工客服")
    assert done["skill_id"] != "handoff_human"
    assert done["checks"]["passed"] is None

    r = client.put("/api/skills/handoff_human", json=_skill_update_payload(handoff, enabled=True))
    assert r.status_code == 200
    _, done2 = chat("转人工客服")
    assert done2["skill_id"] == "handoff_human"
    assert done2["checks"]["passed"] is True


def test_new_skill_works_end_to_end(client, chat):
    payload = _skill_payload(
        id="order_status_quick",
        name="快捷订单状态",
        triggers=["查状态", "订单状态"],
        steps=[{"title": "查订单", "tool": "query_order", "args": {"order_id": "$order_id"}, "save_as": "order"}],
        reply_template="订单 {{ order.id }} 当前状态：{{ order.status }}，商品：{{ order.item }}",
        grader={"required_tools": ["query_order"], "forbidden_tools": ["apply_refund"], "max_tool_calls": 3, "output_contains": ["当前状态"]},
    )
    assert client.post("/api/skills", json=payload).status_code == 201

    _, done = chat("帮我查状态 DD20261201002")
    assert done["skill_id"] == "order_status_quick"
    assert done["answer"].startswith("订单 DD20261201002 当前状态：待发货")
    assert [c["name"] for c in done["tool_calls"]] == ["query_order"]
    assert done["checks"]["passed"] is True
    ids = [c["id"] for c in done["checks"]["checks"]]
    assert "forbidden_tools" in ids
    assert "output_complete" in ids


def test_mcp_crud_and_validation(client):
    items = client.get("/api/mcp").json()["items"]
    assert [m["id"] for m in items] == ["demo-crm", "kb-example"]
    demo = items[0]
    assert demo["transport"] == "stdio" and demo["status"] == "untested" and demo["enabled"] is True
    assert items[1]["transport"] == "streamable_http" and items[1]["enabled"] is False

    new_mcp = {
        "id": "local-demo",
        "name": "本地演示 MCP",
        "description": "测试",
        "transport": "stdio",
        "command": "python",
        "args": ["-m", "tagent.demo_mcp_server"],
        "env": {"FOO": "bar"},
        "url": "",
        "headers": {},
        "enabled": True,
    }
    r = client.post("/api/mcp", json=new_mcp)
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "untested" and r.json()["tools"] == [] and r.json()["last_checked"] is None
    assert client.post("/api/mcp", json=new_mcp).status_code == 409
    assert client.post("/api/mcp", json={**new_mcp, "id": "Bad MCP"}).status_code == 422
    assert client.post("/api/mcp", json={**new_mcp, "id": "no-cmd", "command": "  "}).status_code == 422
    assert client.post("/api/mcp", json={**new_mcp, "id": "no-url", "transport": "sse", "url": ""}).status_code == 422

    # 留空 ID 自动生成
    auto = {**new_mcp, "id": None, "name": "Auto MCP", "transport": "sse", "url": "http://127.0.0.1:9100/sse"}
    r = client.post("/api/mcp", json=auto)
    assert r.status_code == 201 and r.json()["id"]
    auto_id = r.json()["id"]

    # 更新后状态重置为未测试
    upd = {**new_mcp, "description": "更新后的描述"}
    upd.pop("id")
    r = client.put("/api/mcp/local-demo", json=upd)
    assert r.status_code == 200
    assert r.json()["description"] == "更新后的描述"
    assert r.json()["status"] == "untested"
    assert client.put("/api/mcp/no-such-mcp", json=upd).status_code == 404

    assert client.delete("/api/mcp/local-demo").json()["ok"] is True
    assert client.delete("/api/mcp/local-demo").status_code == 404
    assert client.delete(f"/api/mcp/{auto_id}").json()["ok"] is True
    assert [m["id"] for m in client.get("/api/mcp").json()["items"]] == ["demo-crm", "kb-example"]


def test_mcp_test_connection_success(client):
    r = client.post("/api/mcp/demo-crm/test")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True, body.get("error")
    assert body["error"] is None
    assert sorted(t["name"] for t in body["server"]["tools"]) == ["list_member_coupons", "query_member_points"]
    assert body["server"]["status"] == "connected"
    assert body["server"]["last_checked"] and body["server"]["last_error"] is None

    # 持久化 + 工具库汇总
    stored = next(m for m in client.get("/api/mcp").json()["items"] if m["id"] == "demo-crm")
    assert stored["status"] == "connected" and len(stored["tools"]) == 2

    tools_payload = client.get("/api/tools").json()
    mcp_ids = [t["id"] for t in tools_payload["mcp"]]
    assert "mcp:demo-crm:query_member_points" in mcp_ids
    assert "mcp:demo-crm:list_member_coupons" in mcp_ids
    t = next(t for t in tools_payload["mcp"] if t["id"] == "mcp:demo-crm:query_member_points")
    assert t["server_id"] == "demo-crm"
    assert t["server_name"] == "会员中心 MCP（演示）"
    assert t["enabled"] is True
    assert any(p["name"] == "phone" and p["required"] for p in t["params"])

    o = client.get("/api/overview").json()
    assert o["counts"]["mcp_connected"] == 1
    assert o["counts"]["tools_mcp"] == 2

    assert client.post("/api/mcp/no-such-mcp/test").status_code == 404


def test_mcp_test_connection_failure(client):
    payload = {
        "id": "broken-mcp",
        "name": "坏掉的 MCP",
        "transport": "stdio",
        "command": "python",
        "args": ["-c", "import sys; sys.exit(1)"],
        "enabled": True,
    }
    assert client.post("/api/mcp", json=payload).status_code == 201
    r = client.post("/api/mcp/broken-mcp/test")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["error"]
    assert body["server"]["status"] == "error"
    assert body["server"]["tools"] == []
    assert body["server"]["last_error"]
    assert body["server"]["last_checked"]

    stored = next(m for m in client.get("/api/mcp").json()["items"] if m["id"] == "broken-mcp")
    assert stored["status"] == "error" and stored["last_error"]


def test_mcp_probe_isolated_from_running_event_loop():
    """真实运行中的事件循环里探测 MCP：必须在独立子进程完成，不能污染调用方事件循环。"""
    import asyncio

    from tagent import mcp_manager

    cfg = {"transport": "stdio", "command": "python", "args": ["-m", "tagent.demo_mcp_server"], "env": {}}

    async def scenario():
        res = await mcp_manager.test_mcp_server(cfg)
        # 探测完成后，当前事件循环仍能正常调度后续协程
        await asyncio.sleep(0)
        return res

    res = asyncio.run(scenario())
    assert res["ok"] is True, res.get("error")
    assert sorted(t["name"] for t in res["tools"]) == ["list_member_coupons", "query_member_points"]
    assert res["checked_at"]