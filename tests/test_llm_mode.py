"""LLM 在线模式（不依赖真实 Key）：用脚本化的假模型验证写操作确认闸门与回退逻辑。"""

import re

from tagent import runtime


class FakeMsg:
    def __init__(self, content="", tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []
        self.usage_metadata = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}


class FakeModel:
    """按脚本依次返回响应或抛异常；脚本用完还在被调用说明流程多调了模型。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def bind_tools(self, defs):
        self.calls.append(("bind_tools", len(defs)))
        return self

    async def ainvoke(self, msgs):
        self.calls.append(("ainvoke", len(msgs)))
        if not self.script:
            raise AssertionError("FakeModel 脚本已用完，出现了预期之外的模型调用")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _enable_llm(monkeypatch, fake):
    monkeypatch.setenv("TAGENT_LLM_API_KEY", "sk-test")
    monkeypatch.setattr(runtime, "_chat_model", lambda: fake)


def _tools(done):
    return [c["name"] for c in done["tool_calls"]]


def test_llm_write_tool_pauses_for_confirmation_then_executes(client, chat, monkeypatch):
    """模型请求调用写操作 apply_refund 时不能直接执行，必须先挂起等待用户确认。"""
    fake = FakeModel(
        [
            FakeMsg(tool_calls=[{"name": "query_order", "args": {"order_id": "DD20261201003"}, "id": "c1"}]),
            FakeMsg(tool_calls=[{"name": "check_after_sale_eligibility", "args": {"order_id": "DD20261201003", "reason": "不想要了"}, "id": "c2"}]),
            FakeMsg(tool_calls=[{"name": "apply_refund", "args": {"order_id": "DD20261201003", "reason": "不想要了"}, "id": "c3"}]),
        ]
    )
    _enable_llm(monkeypatch, fake)

    _, first = chat("订单 DD20261201003 我想申请退款")
    assert first["mode"] == "llm"
    assert first["skill_id"] == "after_sale_apply"
    assert first["pending_confirmation"] is True
    assert first["checks"]["passed"] is None
    # 写操作没有被执行，也没有生成退款单号
    assert _tools(first) == ["query_order", "check_after_sale_eligibility"]
    assert "确认" in first["answer"] and "RF" not in first["answer"]
    sid = first["session_id"]
    pending = client.get(f"/api/sessions/{sid}").json()["pending"]
    assert pending["source"] == "llm"
    assert pending["action"]["tool"] == "apply_refund"

    # 确认回合：不再调用模型，直接执行挂起的 apply_refund 并用模板回复
    _, second = chat("确认", sid)
    assert second["skill_id"] == "after_sale_apply"
    assert second["pending_confirmation"] is False
    assert _tools(second) == ["query_order", "check_after_sale_eligibility", "apply_refund"]
    assert re.search(r"RF\d{12}", second["answer"])
    assert second["checks"]["passed"] is True
    assert client.get(f"/api/sessions/{sid}").json()["pending"] is None


def test_llm_pending_write_can_be_cancelled(client, chat, monkeypatch):
    fake = FakeModel(
        [
            FakeMsg(tool_calls=[{"name": "query_order", "args": {"order_id": "DD20261201003"}, "id": "c1"}]),
            FakeMsg(tool_calls=[{"name": "apply_refund", "args": {"order_id": "DD20261201003"}, "id": "c2"}]),
        ]
    )
    _enable_llm(monkeypatch, fake)

    _, first = chat("订单 DD20261201003 我想申请退款")
    assert first["pending_confirmation"] is True
    sid = first["session_id"]

    _, second = chat("取消", sid)
    assert second["pending_confirmation"] is False
    assert second["checks"]["passed"] is True
    assert second["checks"]["checks"][0]["id"] == "cancel_confirmation"
    assert "apply_refund" not in _tools(second)
    assert client.get(f"/api/sessions/{sid}").json()["pending"] is None


def test_llm_failure_before_any_tool_falls_back_to_sop(client, chat, monkeypatch):
    fake = FakeModel([RuntimeError("upstream timeout")])
    _enable_llm(monkeypatch, fake)

    events, done = chat("查一下我的订单 DD20261201001 到哪了")
    assert done["mode"] == "llm"
    assert done["skill_id"] == "order_logistics"
    # 回退发生时 SSE 流里有 error 提示事件，方便前端与 Trace 看到
    assert any(d.get("type") == "error" for name, d in events if name == "run")
    # 还没执行任何工具就失败：安全回退到 SOP 完整跑一遍
    assert _tools(done) == ["query_order", "query_logistics"]
    assert "SF1234567890123" in done["answer"]
    assert done["checks"]["passed"] is True


def test_llm_failure_after_tools_does_not_rerun_sop(client, chat, monkeypatch):
    """第二轮模型调用失败时，已执行的工具不能因为回退被重跑一遍。"""
    fake = FakeModel(
        [
            FakeMsg(tool_calls=[{"name": "query_order", "args": {"order_id": "DD20261201001"}, "id": "c1"}]),
            RuntimeError("rate limited"),
        ]
    )
    _enable_llm(monkeypatch, fake)

    _, done = chat("查一下我的订单 DD20261201001 到哪了")
    assert done["mode"] == "llm"
    assert _tools(done) == ["query_order"]
    # 用已拿到的订单结果渲染回复，而不是从头重跑 SOP
    assert "静音机械键盘 K87" in done["answer"]
    assert "已发货" in done["answer"]
    assert done["checks"]["passed"] is True


def test_llm_route_fallback_and_tool_loop(client, chat, monkeypatch):
    """规则未命中时由 LLM 选技能；随后 bind_tools 的 ReAct 循环调用工具并生成回复。"""
    fake = FakeModel(
        [
            FakeMsg(content="order_logistics"),
            FakeMsg(tool_calls=[{"name": "query_order", "args": {"phone": "2211"}, "id": "c1"}]),
            FakeMsg(content="您好，尾号 2211 的订单 DD20261201001 目前已发货，正在派送中，预计今日送达。"),
        ]
    )
    _enable_llm(monkeypatch, fake)

    _, done = chat("我买的东西用尾号2211查一下")
    assert done["mode"] == "llm"
    assert done["skill_id"] == "order_logistics"
    assert "LLM 路由" in done["route_reason"]
    assert _tools(done) == ["query_order"]
    assert "已发货" in done["answer"]
    assert done["llm_rounds"] == 3  # 1 次路由 + 2 轮模型
    assert done["tokens"]["total"] == 45
    assert done["checks"]["passed"] is True
    assert ("bind_tools", 2) in fake.calls  # order_logistics 的 allowed_tools 绑定给模型


def test_llm_mode_missing_order_info_asks_first_and_is_not_graded_fail(client, chat, monkeypatch):
    """在线模式下只说「我要退货」但没给订单号：先追问补充信息，不调用模型，也不判评测失败。"""
    fake = FakeModel([])  # 不应调用模型：缺槽位在路由阶段就被拦截
    _enable_llm(monkeypatch, fake)

    _, first = chat("我要退货")
    assert first["mode"] == "llm"
    assert first["skill_id"] == "after_sale_apply"
    assert first["awaiting_slot"] is True
    assert first["pending_confirmation"] is False
    assert _tools(first) == []
    assert "订单号" in first["answer"]
    assert first["checks"]["passed"] is None
    assert first["checks"]["checks"][0]["id"] == "slot_filling"
    assert first["checks"]["checks"][0]["status"] == "skip"
    assert fake.calls == []
    sid = first["session_id"]
    assert client.get(f"/api/sessions/{sid}").json()["awaiting"]["skill_id"] == "after_sale_apply"

    # 补齐订单号后承接上一轮退货诉求，进入在线 ReAct 流程，写操作仍需确认
    fake2 = FakeModel(
        [
            FakeMsg(tool_calls=[{"name": "query_order", "args": {"order_id": "DD20261201003"}, "id": "c1"}]),
            FakeMsg(tool_calls=[{"name": "check_after_sale_eligibility", "args": {"order_id": "DD20261201003", "reason": "退货"}, "id": "c2"}]),
            FakeMsg(tool_calls=[{"name": "apply_refund", "args": {"order_id": "DD20261201003", "reason": "退货"}, "id": "c3"}]),
        ]
    )
    _enable_llm(monkeypatch, fake2)
    _, second = chat("订单 DD20261201003", sid)
    assert second["skill_id"] == "after_sale_apply"
    assert second["awaiting_slot"] is False
    assert second["pending_confirmation"] is True
    assert _tools(second) == ["query_order", "check_after_sale_eligibility"]
    assert client.get(f"/api/sessions/{sid}").json()["awaiting"] is None