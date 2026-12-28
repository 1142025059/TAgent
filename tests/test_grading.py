"""确定性 Grader 的单元测试（纯函数，不依赖存储与网络）。"""

from tagent.grading import derive_required_tools, grade_trace

SKILL = {
    "steps": [{"tool": "query_order"}, {"tool": "query_logistics"}],
    "grader": {
        "required_tools": ["query_order", "query_logistics"],
        "forbidden_tools": ["apply_refund"],
        "max_tool_calls": 3,
        "output_contains": ["物流"],
    },
}


def _trace(**overrides):
    base = {
        "user_message": "订单 DD20261201001 到哪了",
        "answer": "",
        "tool_calls": [],
        "pending_confirmation": False,
        "cancelled": False,
    }
    base.update(overrides)
    return base


def _call(name, args=None, result=None, ok=True, error=None):
    return {"name": name, "args": args or {}, "ok": ok, "error": error, "result": result or {}}


def _statuses(result):
    return {c["id"]: c["status"] for c in result["checks"]}


def _perfect_calls():
    return [
        _call("query_order", {"order_id": "DD20261201001"}, {"id": "DD20261201001", "status": "已发货"}),
        _call("query_logistics", {"order_id": "DD20261201001"}, {"order_id": "DD20261201001", "status": "已发货", "latest": "派送中"}),
    ]


def test_derive_required_tools():
    assert derive_required_tools({"steps": [{"tool": "a"}, {"tool": None}, {"tool": "b"}], "grader": {}}) == ["a", "b"]
    assert derive_required_tools({"steps": [{"tool": "a"}], "grader": {"required_tools": ["x"]}}) == ["x"]
    # 显式空列表表示“不要求任何步骤”，与 None 区分
    assert derive_required_tools({"steps": [{"tool": "a"}], "grader": {"required_tools": []}}) == []


def test_perfect_trace_passes_all():
    res = grade_trace(
        _trace(answer="您的订单 DD20261201001 已发货，物流正在派送中。", tool_calls=_perfect_calls()),
        SKILL,
    )
    assert res["passed"] is True
    assert res["score"] == 1.0
    st = _statuses(res)
    assert st == {
        "required_steps": "pass",
        "tool_order": "pass",
        "forbidden_tools": "pass",
        "tool_budget": "pass",
        "unknown_tool": "pass",
        "param_consistency": "pass",
        "grounded_answer": "pass",
        "output_complete": "pass",
    }


def test_pending_confirmation_is_skipped():
    res = grade_trace(_trace(pending_confirmation=True), SKILL)
    assert res["passed"] is None and res["score"] is None
    assert len(res["checks"]) == 1
    assert res["checks"][0]["id"] == "pending_confirmation"
    assert res["checks"][0]["status"] == "skip"


def test_cancel_is_pass_and_rejects_write():
    res = grade_trace(_trace(cancelled=True, answer="好的，已取消本次操作。"), SKILL)
    assert res["passed"] is True and res["score"] == 1.0
    st = _statuses(res)
    assert st == {"cancel_confirmation": "pass"}

    # 如果取消后仍然执行了写操作，必须判失败
    res2 = grade_trace(
        _trace(cancelled=True, answer="已取消", tool_calls=[_call("apply_refund", {"order_id": "DD20261201001"})]),
        SKILL,
    )
    assert res2["passed"] is False
    assert _statuses(res2)["cancel_confirmation"] == "fail"


def test_clarify_without_skill_is_not_graded():
    res = grade_trace(_trace(answer="您好"), None)
    assert res["passed"] is None and res["score"] is None and res["checks"] == []


def test_missing_required_steps():
    res = grade_trace(
        _trace(answer="您的订单已发货，物流正常", tool_calls=[_perfect_calls()[0]]),
        SKILL,
    )
    assert res["passed"] is False
    st = _statuses(res)
    assert st["required_steps"] == "fail"
    assert st["tool_order"] == "fail"
    detail = next(c["detail"] for c in res["checks"] if c["id"] == "required_steps")
    assert "query_logistics" in detail
    assert 0 < res["score"] < 1


def test_tool_order_violation():
    calls = list(reversed(_perfect_calls()))
    res = grade_trace(_trace(answer="您的订单已发货，物流正在派送中。", tool_calls=calls), SKILL)
    st = _statuses(res)
    assert st["required_steps"] == "pass"
    assert st["tool_order"] == "fail"
    assert res["passed"] is False


def test_forbidden_tool_called():
    calls = _perfect_calls() + [_call("apply_refund", {"order_id": "DD20261201001"}, {"refund_id": "RF202612280001"}, ok=False)]
    res = grade_trace(_trace(answer="您的订单已发货，物流正在派送中。", tool_calls=calls), SKILL)
    st = _statuses(res)
    assert st["forbidden_tools"] == "fail"
    assert st["tool_budget"] == "pass"  # 3 <= 3
    assert res["passed"] is False


def test_tool_budget_exceeded():
    calls = _perfect_calls() + [
        _call("query_order", {"order_id": "DD20261201001"}, {"status": "已发货"}),
        _call("query_order", {"order_id": "DD20261201001"}, {"status": "已发货"}),
    ]
    res = grade_trace(_trace(answer="您的订单已发货，物流正在派送中。", tool_calls=calls), SKILL)
    st = _statuses(res)
    assert st["tool_budget"] == "fail"
    assert st["required_steps"] == "pass"


def test_unknown_tool():
    calls = _perfect_calls() + [_call("delete_order", {"order_id": "DD20261201001"}, {"error": "unknown_tool"}, ok=False, error="unknown_tool")]
    res = grade_trace(_trace(answer="您的订单已发货，物流正在派送中。", tool_calls=calls), SKILL)
    st = _statuses(res)
    assert st["unknown_tool"] == "fail"
    assert res["passed"] is False


def test_param_consistency_violation():
    calls = [
        _call("query_order", {"order_id": "DD20261201001"}, {"id": "DD20261201001", "status": "已发货"}),
        _call("query_logistics", {"order_id": "DD20261209999"}, {"order_id": "DD20261209999", "status": "已发货", "latest": "派送中"}),
    ]
    res = grade_trace(_trace(answer="您的订单已发货，物流正在派送中。", tool_calls=calls), SKILL)
    st = _statuses(res)
    assert st["param_consistency"] == "fail"
    detail = next(c["detail"] for c in res["checks"] if c["id"] == "param_consistency")
    assert "DD20261209999" in detail
    assert res["passed"] is False


def test_param_consistency_allows_ids_from_entities_on_confirm_turn():
    # 确认回合的 user_message 只有“确认”，上一轮识别出的订单号（entities）是合法来源
    calls = _perfect_calls()
    res = grade_trace(
        _trace(user_message="确认", entities={"order_id": "DD20261201001", "message": "订单 DD20261201001 到哪了"}, answer="您的订单已发货，物流正在派送中。", tool_calls=calls),
        SKILL,
    )
    assert _statuses(res)["param_consistency"] == "pass"
    assert res["passed"] is True


def test_param_consistency_allows_ids_from_tool_results():
    # 用户只说“查我尾号 2211 的订单”，上游工具结果里给出订单号，后续步骤引用它不算漂移
    calls = [
        _call("query_order", {"phone": "2211"}, {"id": "DD20261201001", "status": "已发货"}),
        _call("query_logistics", {"order_id": "DD20261201001"}, {"order_id": "DD20261201001", "status": "已发货", "latest": "派送中"}),
    ]
    res = grade_trace(
        _trace(user_message="查一下手机尾号 2211 的订单到哪了", answer="您的订单已发货，物流正在派送中。", tool_calls=calls),
        SKILL,
    )
    assert _statuses(res)["param_consistency"] == "pass"
    assert res["passed"] is True


def test_param_consistency_skipped_without_order_ids():
    skill = {
        "steps": [{"tool": "handoff_to_human"}],
        "grader": {"required_tools": ["handoff_to_human"], "forbidden_tools": [], "max_tool_calls": 2, "output_contains": []},
    }
    calls = [_call("handoff_to_human", {"reason": "转人工"}, {"ticket_id": "H1228-001", "queue": "售后专线"})]
    res = grade_trace(_trace(user_message="转人工", answer="已为您转接人工客服，工单号：H1228-001", tool_calls=calls), skill)
    assert res["passed"] is True
    assert _statuses(res)["param_consistency"] == "skip"


def test_grounding_accepts_paraphrased_multi_topic_policy():
    """大模型按主题分点复述多主题政策（没逐字背拼接后的总标题）也应视为忠实于工具结果。"""
    skill = {"steps": [{"tool": "query_policy"}], "grader": {"required_tools": ["query_policy"], "forbidden_tools": [], "max_tool_calls": 2, "output_contains": []}}
    calls = [
        _call(
            "query_policy",
            {"topic": "退款政策是什么？运费谁承担？"},
            {
                "topic": "退款、运费",
                "title": "退款政策、退换货运费说明",
                "content": "退款政策：未发货立即原路退回……\n\n退换货运费说明：质量问题商家承担……",
                "policies": [
                    {"topic": "退款", "title": "退款政策", "content": "未发货立即原路退回……"},
                    {"topic": "运费", "title": "退换货运费说明", "content": "质量问题商家承担……"},
                ],
                "matched": True,
            },
        )
    ]
    res = grade_trace(
        _trace(
            user_message="退款政策是什么？运费谁承担？",
            answer="**退款政策**：未发货订单提交后立即原路退回；已发货需签收后退货入库。\n\n**退换货运费**：质量问题由商家承担，七天无理由由买家承担。",
            tool_calls=calls,
        ),
        skill,
    )
    assert _statuses(res)["grounded_answer"] == "pass"
    assert res["passed"] is True


def test_grounding_and_completeness_failures():
    calls = _perfect_calls()
    # 回复没有回显任何工具关键字段，也缺少断言关键词“物流”
    res = grade_trace(_trace(answer="您好，已经为您处理好了，请放心。", tool_calls=calls), SKILL)
    st = _statuses(res)
    assert st["grounded_answer"] == "fail"
    assert st["output_complete"] == "fail"
    assert res["passed"] is False

    # 空回复
    res2 = grade_trace(_trace(answer="", tool_calls=calls), SKILL)
    st2 = _statuses(res2)
    assert st2["grounded_answer"] == "fail"
    assert st2["output_complete"] == "fail"


def test_required_tools_empty_means_no_step_requirement():
    skill = {
        "steps": [{"tool": "query_order"}],
        "grader": {"required_tools": [], "forbidden_tools": [], "max_tool_calls": None, "output_contains": []},
    }
    res = grade_trace(_trace(answer="您好，已收到您的问题，我们会尽快处理。", tool_calls=[]), skill)
    assert res["passed"] is True
    st = _statuses(res)
    assert st["required_steps"] == "pass"
    assert "tool_order" not in st  # 必要工具少于 2 个时不检查顺序
    assert st["tool_budget"] == "pass"  # 默认预算 max(len(required)+2, 4)
    assert st["param_consistency"] == "skip"
    assert st["output_complete"] == "pass"


def test_short_answer_fails_completeness():
    skill = {"steps": [], "grader": {"required_tools": [], "forbidden_tools": [], "max_tool_calls": None, "output_contains": []}}
    res = grade_trace(_trace(answer="好的"), skill)
    assert _statuses(res)["output_complete"] == "fail"
    assert res["passed"] is False