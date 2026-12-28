"""对话 SSE 全流程：路由、SOP 执行、确认闸门、取消、兜底、会话、评测与概览。"""

import re


def _tools(done):
    return [c["name"] for c in done["tool_calls"]]


def test_order_logistics_flow(client, chat):
    events, done = chat("查一下我的订单 DD20261201001 到哪了")
    names = [n for n, _ in events]
    assert names[0] == "session"
    assert "run" in names and names[-1] == "done"

    assert done["skill_id"] == "order_logistics"
    assert _tools(done) == ["query_order", "query_logistics"]
    assert "DD20261201001" in done["answer"]
    assert "SF1234567890123" in done["answer"]
    assert done["pending_confirmation"] is False
    assert done["checks"]["passed"] is True
    statuses = {c["id"]: c["status"] for c in done["checks"]["checks"]}
    assert statuses["required_steps"] == "pass"
    # order_logistics 的必需工具只有 query_order（待发货订单会按条件跳过物流查询），因此不强制顺序检查
    assert statuses.get("tool_order", "pass") == "pass"
    assert set(statuses.values()) <= {"pass", "skip"}
    assert all(c["ok"] for c in done["tool_calls"])

    # run 事件流：事件序号递增，包含 route / step_start / tool_call / tool_result / answer
    run_events = [d for n, d in events if n == "run"]
    seqs = [e["seq"] for e in run_events]
    assert seqs == sorted(seqs)
    types = [e["type"] for e in run_events]
    for t in ("route", "step_start", "tool_call", "tool_result", "answer"):
        assert t in types

    # Trace 落库完整
    trace = client.get(f"/api/traces/{done['trace_id']}").json()
    assert trace["skill_id"] == "order_logistics"
    assert trace["skill_name"] == "订单物流查询"
    assert trace["mode"] == "sop"
    assert trace["checks"]["passed"] is True
    assert len(trace["tool_calls"]) == 2
    assert trace["tool_calls"][0]["name"] == "query_order"
    assert trace["tool_calls"][1]["args"] == {"order_id": "DD20261201001"}
    assert trace["tool_calls"][1]["result"]["tracking_no"] == "SF1234567890123"
    assert trace["latency_ms"] >= 0
    assert trace["ttft_ms"] is not None
    assert trace["route_reason"]
    ev_types = [e["type"] for e in trace["events"]]
    assert "route" in ev_types and "tool_call" in ev_types and "tool_result" in ev_types and "answer" in ev_types


def test_refund_policy_multi_topic(client, chat):
    _, done = chat("退款政策是什么？运费谁承担？")
    assert done["skill_id"] == "refund_policy"
    assert _tools(done) == ["query_policy"]
    assert "退款" in done["answer"]
    assert "运费" in done["answer"]
    assert "买家承担" in done["answer"]
    assert "商家承担" in done["answer"]
    assert done["checks"]["passed"] is True


def test_pending_confirmation_then_confirm(client, chat):
    _, first = chat("订单 DD20261201003 我想申请退款")
    assert first["skill_id"] == "after_sale_apply"
    assert first["pending_confirmation"] is True
    assert first["checks"]["passed"] is None
    assert first["checks"]["checks"][0]["id"] == "pending_confirmation"
    assert first["checks"]["checks"][0]["status"] == "skip"
    # 停在写操作前：只执行了前两步
    assert _tools(first) == ["query_order", "check_after_sale_eligibility"]
    assert "确认" in first["answer"]

    sid = first["session_id"]
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["pending"] is not None
    assert session["pending"]["skill_id"] == "after_sale_apply"

    _, second = chat("确认", sid)
    assert second["session_id"] == sid
    assert second["pending_confirmation"] is False
    assert second["skill_id"] == "after_sale_apply"
    # 确认回合的 Tool 调用链 = 上一轮挂起的 2 次 + 本轮的 apply_refund
    assert _tools(second) == ["query_order", "check_after_sale_eligibility", "apply_refund"]
    assert re.search(r"RF\d{12}", second["answer"])
    assert second["checks"]["passed"] is True
    statuses = {c["id"]: c["status"] for c in second["checks"]["checks"]}
    assert statuses["required_steps"] == "pass"
    assert statuses["tool_order"] == "pass"
    assert statuses["tool_budget"] == "pass"
    assert statuses["grounded_answer"] == "pass"
    assert statuses["output_complete"] == "pass"

    # Trace 也保留了完整调用链
    trace = client.get(f"/api/traces/{second['trace_id']}").json()
    assert [c["name"] for c in trace["tool_calls"]] == _tools(second)
    assert trace["pending_confirmation"] is False

    # 会话 pending 已清空，消息追加完整
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["pending"] is None
    assert [m["role"] for m in session["messages"]] == ["user", "assistant", "user", "assistant"]
    last = session["messages"][-1]
    assert last["trace"]["checks"]["passed"] is True
    assert last["trace"]["trace_id"] == second["trace_id"]


def test_cancel_pending_flow(client, chat):
    _, first = chat("订单 DD20261201003 我想申请退款")
    assert first["pending_confirmation"] is True
    sid = first["session_id"]

    _, second = chat("取消", sid)
    assert second["skill_id"] == "after_sale_apply"
    assert second["pending_confirmation"] is False
    assert "取消" in second["answer"]
    assert _tools(second) == []
    assert second["checks"]["passed"] is True
    assert second["checks"]["checks"][0]["id"] == "cancel_confirmation"
    assert second["checks"]["checks"][0]["status"] == "pass"

    session = client.get(f"/api/sessions/{sid}").json()
    assert session["pending"] is None


def test_ineligible_custom_item(client, chat):
    _, done = chat("订单 DD20261201004 我想申请退款")
    assert done["skill_id"] == "after_sale_apply"
    assert done["pending_confirmation"] is False
    assert _tools(done) == ["query_order", "check_after_sale_eligibility"]
    assert "定制" in done["answer"]
    assert "确认" not in done["answer"]
    assert done["checks"]["passed"] is True


def test_ineligible_overdue(client, chat):
    _, done = chat("订单 DD20261201005 我想申请退款")
    assert done["pending_confirmation"] is False
    assert "apply_refund" not in _tools(done)
    assert "超过 7 天" in done["answer"]
    assert done["checks"]["passed"] is True


def test_handoff_and_clarify(client, chat):
    _, handoff = chat("转人工客服")
    assert handoff["skill_id"] == "handoff_human"
    assert re.search(r"H\d{4}-\d{3}", handoff["answer"])
    assert _tools(handoff) == ["handoff_to_human"]
    assert handoff["checks"]["passed"] is True

    _, clarify = chat("你好")
    assert clarify["skill_id"] is None
    assert clarify["checks"]["passed"] is None
    assert clarify["checks"]["checks"] == []
    assert "TAgent 客服助手" in clarify["answer"]
    assert _tools(clarify) == []


def test_missing_order_id_asks_then_resumes(client, chat):
    """多轮槽位追问：先问订单号，用户只回订单号也能接着上一轮继续查。"""
    _, first = chat("查一下订单物流")
    assert first["skill_id"] == "order_logistics"
    assert first["awaiting_slot"] is True
    assert first["pending_confirmation"] is False
    assert _tools(first) == []
    assert "订单号" in first["answer"]
    assert first["checks"]["passed"] is None
    assert first["checks"]["checks"][0]["id"] == "slot_filling"
    assert first["checks"]["checks"][0]["status"] == "skip"
    sid = first["session_id"]
    assert client.get(f"/api/sessions/{sid}").json()["awaiting"]["skill_id"] == "order_logistics"

    _, second = chat("DD20261201001", sid)
    assert second["skill_id"] == "order_logistics"
    assert second["awaiting_slot"] is False
    assert _tools(second) == ["query_order", "query_logistics"]
    assert "DD20261201001" in second["answer"] and "SF1234567890123" in second["answer"]
    assert second["checks"]["passed"] is True
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["awaiting"] is None
    assert [m["role"] for m in session["messages"]] == ["user", "assistant", "user", "assistant"]


def test_resume_slot_with_weak_trigger_word(client, chat):
    """追问后用户回复“订单 DD...”：虽然“订单”是物流技能的弱触发词，仍应承接上一轮的售后技能并走确认闸门。"""
    _, first = chat("我要退款")
    assert first["skill_id"] == "after_sale_apply"
    assert first["awaiting_slot"] is True
    sid = first["session_id"]

    _, second = chat("订单 DD20261201003", sid)
    assert second["skill_id"] == "after_sale_apply"
    assert second["pending_confirmation"] is True
    assert _tools(second) == ["query_order", "check_after_sale_eligibility"]
    assert "DD20261201003" in second["answer"] and "确认" in second["answer"]

    _, third = chat("确认", sid)
    assert third["checks"]["passed"] is True
    assert re.search(r"RF\d{12}", third["answer"])
    assert _tools(third) == ["query_order", "check_after_sale_eligibility", "apply_refund"]


def test_negated_intent_not_routed(client, chat):
    """否定句不应命中被否定的技能。"""
    _, done = chat("不用转人工，我就问问退款政策")
    assert done["skill_id"] == "refund_policy"
    assert done["checks"]["passed"] is True

    _, done2 = chat("先别转人工")
    assert done2["skill_id"] is None
    assert done2["checks"]["passed"] is None
    assert _tools(done2) == []


def test_social_thanks_reply(client, chat):
    _, done = chat("谢谢你")
    assert done["skill_id"] is None
    assert done["checks"]["passed"] is None
    assert "不客气" in done["answer"]
    assert _tools(done) == []


def test_bare_phone_tail_defaults_to_order_logistics(client, chat):
    """用户只发来手机号后四位，也应按订单查询处理并给出结果。"""
    _, done = chat("后四位4433")
    assert done["skill_id"] == "order_logistics"
    assert _tools(done) == ["query_order", "query_logistics"]
    assert "DD20261201003" in done["answer"] and "已签收" in done["answer"]
    assert done["checks"]["passed"] is True


def test_awaiting_cleared_when_user_switches_intent(client, chat):
    """追问后用户没补订单号、而是换了个明确的新诉求：应切换到新技能并清掉 awaiting。"""
    _, first = chat("查一下订单物流")
    assert first["awaiting_slot"] is True
    sid = first["session_id"]
    _, second = chat("转人工客服", sid)
    assert second["skill_id"] == "handoff_human"
    assert second["awaiting_slot"] is False
    assert second["checks"]["passed"] is True
    assert client.get(f"/api/sessions/{sid}").json()["awaiting"] is None


def test_sessions_lifecycle(client, chat):
    _, done = chat("查一下我的订单 DD20261201001 到哪了")
    sid = done["session_id"]

    items = client.get("/api/sessions").json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == sid
    assert items[0]["title"].startswith("查一下我的订单")
    assert items[0]["message_count"] == 2

    session = client.get(f"/api/sessions/{sid}").json()
    assert [m["role"] for m in session["messages"]] == ["user", "assistant"]
    assert session["messages"][1]["trace"]["trace_id"] == done["trace_id"]
    assert session["messages"][1]["trace"]["checks"]["passed"] is True

    assert client.get("/api/sessions/s_not_exist").status_code == 404
    assert client.delete("/api/sessions/s_not_exist").status_code == 404
    assert client.delete(f"/api/sessions/{sid}").json()["ok"] is True
    assert client.get(f"/api/sessions/{sid}").status_code == 404
    assert client.get("/api/sessions").json()["items"] == []


def test_unknown_session_id_falls_back_to_new_session(client, chat):
    _, done = chat("转人工客服", "s_missing_session")
    assert done["session_id"] != "s_missing_session"
    items = client.get("/api/sessions").json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == done["session_id"]


def test_empty_message_rejected(client):
    r = client.post("/api/chat", json={"message": "   "})
    assert r.status_code == 422


def test_overview_after_runs(client, chat):
    chat("查一下我的订单 DD20261201001 到哪了")
    chat("转人工客服")
    chat("订单 DD20261201003 我想申请退款")  # 停在确认闸门，不计入已评测

    o = client.get("/api/overview").json()
    assert o["counts"]["traces"] == 3
    assert o["counts"]["sessions"] == 3
    assert o["metrics"]["graded"] == 2
    assert o["metrics"]["passed"] == 2
    assert o["metrics"]["pass_rate"] == 1.0
    assert o["metrics"]["avg_tool_calls"] > 0

    dims = {d["name"]: d for d in o["dimensions"]}
    assert dims["任务完成"]["passed"] == 2 and dims["任务完成"]["total"] == 2
    assert dims["路径规划"]["pass_rate"] == 1.0
    assert dims["工具与事实一致性"]["pass_rate"] == 1.0
    assert dims["输出质量"]["pass_rate"] == 1.0

    usage = {u["skill_id"]: u["runs"] for u in o["skill_usage"]}
    assert usage == {"order_logistics": 1, "handoff_human": 1, "after_sale_apply": 1}
    assert len(o["recent_traces"]) == 3

    traces = client.get("/api/traces").json()["items"]
    assert len(traces) == 3
    assert {"id", "user_message", "skill_id", "skill_name", "tool_calls", "latency_ms", "checks", "pending_confirmation"} <= set(traces[0].keys())
    pending_summary = [t for t in traces if t["pending_confirmation"]]
    assert len(pending_summary) == 1
    assert pending_summary[0]["checks"]["passed"] is None
    assert client.get("/api/traces?limit=1").json()["items"].__len__() == 1