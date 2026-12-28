"""基础接口：健康检查、页面、概览、工具库。"""


def test_health(client):
    data = client.get("/api/health").json()
    assert data["ok"] is True
    assert data["mode"] == "sop"
    assert data["model"] is None
    assert data["version"]
    assert data["time"]


def test_pages_served(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/chat"

    chat_page = client.get("/chat")
    assert chat_page.status_code == 200
    assert chat_page.headers["content-type"].startswith("text/html")
    assert "TAgent" in chat_page.text
    assert "/api/chat" in chat_page.text
    # 用户对话页是面向客户的界面：不能出现评测结论 / 内部执行过程等后台信息
    for leaked in ("评测通过", "评测未通过", "执行过程", "运行 Trace", "评测检查"):
        assert leaked not in chat_page.text

    admin_page = client.get("/admin")
    assert admin_page.status_code == 200
    assert admin_page.headers["content-type"].startswith("text/html")
    assert "TAgent 控制台" in admin_page.text
    assert "/api/overview" in admin_page.text


def test_overview_initial(client):
    o = client.get("/api/overview").json()
    assert o["mode"]["type"] == "sop"
    assert o["counts"]["skills_total"] == 4
    assert o["counts"]["skills_enabled"] == 4
    assert o["counts"]["mcp_total"] == 2
    assert o["counts"]["tools_builtin"] == 6
    assert o["counts"]["traces"] == 0
    assert o["counts"]["sessions"] == 0
    assert o["metrics"]["pass_rate"] is None
    assert o["metrics"]["graded"] == 0
    assert o["metrics"]["avg_latency_ms"] == 0
    assert o["recent_traces"] == []
    assert o["dimensions"] == []
    assert o["skill_usage"] == []


def test_tools_list(client):
    data = client.get("/api/tools").json()
    ids = [t["id"] for t in data["builtin"]]
    assert ids == [
        "query_order",
        "query_logistics",
        "query_policy",
        "check_after_sale_eligibility",
        "apply_refund",
        "handoff_to_human",
    ]
    refund = next(t for t in data["builtin"] if t["id"] == "apply_refund")
    assert refund["write"] is True
    assert refund["source"] == "builtin"
    assert any(p["name"] == "order_id" and p["required"] for p in refund["params"])
    # 初始只有 2 个 MCP 种子且都未探测过工具
    assert data["mcp"] == []


def test_api_404(client):
    assert client.get("/api/sessions/s_nope").status_code == 404
    assert client.get("/api/traces/t_nope").status_code == 404
    assert client.delete("/api/skills/nope").status_code == 404
    assert client.delete("/api/mcp/nope").status_code == 404