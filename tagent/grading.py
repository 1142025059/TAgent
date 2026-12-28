"""确定性评测（Grader）与概览指标聚合。

对应评测口径里的三个可取证维度：
- 路径规划：必要步骤覆盖、工具顺序、禁止工具、调用预算
- 工具与事实一致性：未知工具、参数一致性、输出忠实于工具结果
- 输出质量：输出完整性 / 断言关键词
任务完成率、平均耗时、平均 Token 等聚合在 build_overview 中给出。
"""

from __future__ import annotations

import json
import re
from typing import Any

ORDER_ID_RE = re.compile(r"(?:DD\d{6,}|[A-Z]{2,4}\d{8,})")


def derive_required_tools(skill: dict) -> list[str]:
    grader = skill.get("grader") or {}
    required = grader.get("required_tools")
    if required is not None:
        return [t for t in required if t]
    return [s.get("tool") for s in (skill.get("steps") or []) if s.get("tool")]


def _is_subsequence(expected: list[str], actual: list[str]) -> bool:
    it = iter(actual)
    return all(any(x == y for y in it) for x in expected)


def _collect_ids(value: Any, out: set[str]) -> None:
    """递归收集工具结果里出现过的订单号。"""
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, str):
                if k in ("id", "order_id") and ORDER_ID_RE.fullmatch(v.strip().upper()):
                    out.add(v.strip().upper())
            else:
                _collect_ids(v, out)
    elif isinstance(value, list):
        for item in value:
            _collect_ids(item, out)


def _check(cid: str, dimension: str, label: str, status: str, detail: str) -> dict:
    return {"id": cid, "dimension": dimension, "label": label, "status": status, "detail": detail}


def grade_trace(trace: dict, skill: dict | None) -> dict:
    """对一次运行（Trace）做确定性评测。"""
    if trace.get("pending_confirmation"):
        return {
            "passed": None,
            "score": None,
            "checks": [
                _check(
                    "pending_confirmation",
                    "路径规划",
                    "写操作人工确认",
                    "skip",
                    "本轮停在写操作前的确认环节，用户确认/取消后再统一评测",
                )
            ],
        }
    if trace.get("cancelled"):
        calls = trace.get("tool_calls") or []
        wrote = [c.get("name") for c in calls if c.get("name") == "apply_refund"]
        ok = not wrote
        return {
            "passed": ok,
            "score": 1.0 if ok else 0.0,
            "checks": [
                _check(
                    "cancel_confirmation",
                    "路径规划",
                    "用户取消写操作",
                    "pass" if ok else "fail",
                    "用户取消后流程安全终止，未提交写操作" if ok else f"用户已取消但仍执行了写操作：{'、'.join(wrote)}",
                )
            ],
        }
    if trace.get("awaiting_slot"):
        return {
            "passed": None,
            "score": None,
            "checks": [
                _check(
                    "slot_filling",
                    "路径规划",
                    "信息不足先追问",
                    "skip",
                    "缺少必要的订单信息，本轮已向用户追问；用户补充后继续执行并统一评测",
                )
            ],
        }
    if not skill:
        return {"passed": None, "score": None, "checks": []}

    checks: list[dict] = []
    calls: list[dict] = trace.get("tool_calls") or []
    names = [c.get("name") for c in calls]
    answer = (trace.get("answer") or "").strip()
    grader = skill.get("grader") or {}
    required = derive_required_tools(skill)

    # 1. 必要步骤覆盖
    missing = [t for t in required if t not in names]
    if missing:
        checks.append(
            _check(
                "required_steps",
                "路径规划",
                "必要步骤覆盖",
                "fail",
                f"缺少必要步骤：{'、'.join(missing)}（实际调用：{' → '.join(names) or '无'}）",
            )
        )
    else:
        checks.append(
            _check(
                "required_steps",
                "路径规划",
                "必要步骤覆盖",
                "pass",
                f"已覆盖必要步骤：{' → '.join(required) if required else '无必需工具'}",
            )
        )

    # 2. 工具调用顺序（子序列匹配）
    if len(required) >= 2:
        ok = _is_subsequence(required, names)
        checks.append(
            _check(
                "tool_order",
                "路径规划",
                "工具调用顺序",
                "pass" if ok else "fail",
                f"SOP 期望顺序 {' → '.join(required)}；实际 {' → '.join(names)}",
            )
        )

    # 3. 禁止工具
    forbidden = [t for t in (grader.get("forbidden_tools") or []) if t]
    if forbidden:
        hit = [t for t in forbidden if t in names]
        checks.append(
            _check(
                "forbidden_tools",
                "路径规划",
                "未调用禁止工具",
                "fail" if hit else "pass",
                f"调用了禁止工具：{'、'.join(hit)}" if hit else f"未调用禁止工具（{'、'.join(forbidden)}）",
            )
        )

    # 4. 工具调用预算
    max_calls = grader.get("max_tool_calls") or max(len(required) + 2, 4)
    ok = len(calls) <= max_calls
    checks.append(
        _check(
            "tool_budget",
            "路径规划",
            "工具调用次数",
            "pass" if ok else "fail",
            f"共调用 {len(calls)} 次工具（上限 {max_calls} 次）",
        )
    )

    # 5. 工具选择：是否调用了未知工具
    unknown = [c.get("name") for c in calls if c.get("error") == "unknown_tool"]
    checks.append(
        _check(
            "unknown_tool",
            "工具与事实一致性",
            "工具选择有效性",
            "fail" if unknown else "pass",
            f"调用了不存在的工具：{'、'.join(unknown)}" if unknown else "未调用未知工具",
        )
    )

    # 6. 参数一致性：参数里的订单号必须来自用户输入或“上游”工具结果（当前调用自己的返回不算数）
    allowed_ids: set[str] = set()
    for m in ORDER_ID_RE.findall((trace.get("user_message") or "").upper()):
        allowed_ids.add(m)
    # 确认回合的 user_message 可能只是“确认”，上一轮识别出的实体（如订单号）也算合法来源
    for v in (trace.get("entities") or {}).values():
        if isinstance(v, str):
            allowed_ids.update(m.upper() for m in ORDER_ID_RE.findall(v))
    checked_args: list[str] = []
    bad_args: list[str] = []
    for c in calls:
        for k, v in (c.get("args") or {}).items():
            if not isinstance(v, str):
                continue
            for token in ORDER_ID_RE.findall(v.upper()):
                checked_args.append(f"{k}={token}")
                if token not in allowed_ids:
                    bad_args.append(f"{k}={token}")
        # 当前调用返回的订单号，可作为后续步骤的合法参数来源
        _collect_ids(c.get("result"), allowed_ids)
    if checked_args:
        checks.append(
            _check(
                "param_consistency",
                "工具与事实一致性",
                "工具参数一致性",
                "fail" if bad_args else "pass",
                f"参数订单号与用户输入/上游结果不一致：{'、'.join(bad_args)}"
                if bad_args
                else f"参数与用户输入/上游结果一致（{'、'.join(sorted(set(checked_args)))}）",
            )
        )
    else:
        checks.append(
            _check("param_consistency", "工具与事实一致性", "工具参数一致性", "skip", "本轮工具参数不含订单号，无需校验")
        )

    # 7. 输出忠实性：回复中要能回显关键工具结果（状态/工单号/退款单号/政策标题等）
    candidates: list[str] = []
    for c in calls:
        res = c.get("result")
        if not isinstance(res, dict):
            continue
        for key in ("ticket_id", "refund_id", "status", "title", "reason"):
            val = res.get(key)
            if isinstance(val, str) and len(val.strip()) >= 2:
                candidates.append(val.strip())
                # “已发货 / 已签收”这类状态，大模型常写成“已经发货 / 签收”，补一个去掉“已”的变体
                if key == "status" and val.startswith("已") and len(val.strip()) >= 3:
                    candidates.append(val.strip()[1:])
        # 政策类结果：多主题时 title 是拼接串，大模型通常按主题分点复述，改用子政策标题 / 主题词校验
        for p in res.get("policies") or []:
            if isinstance(p, dict) and isinstance(p.get("title"), str) and len(p["title"].strip()) >= 2:
                title = p["title"].strip()
                candidates.append(title)
                candidates.append(title.removesuffix("说明"))
        if isinstance(res.get("title"), str) and len(res["title"].strip()) >= 2:
            candidates.append(res["title"].strip().removesuffix("说明"))
        if isinstance(res.get("topic"), str) and res.get("content"):
            candidates.extend(t.strip() for t in res["topic"].split("、") if len(t.strip()) >= 2)
    if candidates and answer:
        hit = any(cand in answer for cand in candidates)
        checks.append(
            _check(
                "grounded_answer",
                "工具与事实一致性",
                "输出忠实于工具结果",
                "pass" if hit else "fail",
                "回复回显了工具返回的关键结果"
                if hit
                else f"回复未体现任何工具结果关键字段（如：{candidates[0][:24]}）",
            )
        )
    elif not answer:
        checks.append(_check("grounded_answer", "工具与事实一致性", "输出忠实于工具结果", "fail", "没有生成回复"))

    # 8. 输出完整性
    keywords = [k for k in (grader.get("output_contains") or []) if k]
    missing_kw = [k for k in keywords if k not in answer]
    ok = len(answer) >= 8 and not missing_kw
    detail = "回复完整，包含全部断言关键词" if ok and keywords else (
        "回复完整" if ok else ("回复为空或过短" if len(answer) < 8 else f"缺少关键词：{'、'.join(missing_kw)}")
    )
    checks.append(_check("output_complete", "输出质量", "输出完整性", "pass" if ok else "fail", detail))

    counted = [c for c in checks if c["status"] in ("pass", "fail")]
    passed_count = sum(1 for c in counted if c["status"] == "pass")
    passed = all(c["status"] != "fail" for c in checks)
    score = round(passed_count / len(counted), 3) if counted else None
    return {"passed": passed, "score": score, "checks": checks}


def trace_summary(trace: dict) -> dict:
    """给列表 / 概览用的精简 Trace。"""
    calls = trace.get("tool_calls") or []
    checks = trace.get("checks") or {}
    return {
        "id": trace.get("id"),
        "session_id": trace.get("session_id"),
        "created_at": trace.get("created_at"),
        "user_message": trace.get("user_message", ""),
        "answer_preview": (trace.get("answer") or "")[:120],
        "skill_id": trace.get("skill_id"),
        "skill_name": trace.get("skill_name"),
        "mode": trace.get("mode"),
        "status": trace.get("status"),
        "pending_confirmation": bool(trace.get("pending_confirmation")),
        "cancelled": bool(trace.get("cancelled")),
        "awaiting_slot": bool(trace.get("awaiting_slot")),
        "latency_ms": trace.get("latency_ms", 0),
        "llm_rounds": trace.get("llm_rounds", 0),
        "tokens": trace.get("tokens") or {},
        "tool_calls": [
            {"name": c.get("name"), "ok": c.get("ok"), "summary": c.get("summary", "")} for c in calls
        ],
        "checks": {"passed": checks.get("passed"), "score": checks.get("score"), "checks": checks.get("checks", [])},
    }


def build_overview() -> dict:
    """给管理后台概览页的聚合数据。"""
    from tagent import config, store, tools

    skills = store.list_skills()
    mcp = store.list_mcp()
    sessions = store.list_sessions()
    traces = store.list_traces(limit=500)
    skill_map = {s.get("id"): s.get("name") for s in skills}

    graded = [t for t in traces if isinstance(t.get("checks"), dict) and t["checks"].get("passed") is not None]
    passed = [t for t in graded if t["checks"]["passed"]]

    dims: dict[str, dict] = {}

    def _bump(name: str, ok: bool) -> None:
        item = dims.setdefault(name, {"name": name, "passed": 0, "total": 0})
        item["total"] += 1
        if ok:
            item["passed"] += 1

    for t in graded:
        _bump("任务完成", bool(t["checks"]["passed"]))
        for c in t["checks"].get("checks", []):
            if c.get("status") in ("pass", "fail"):
                _bump(c.get("dimension") or "其他", c["status"] == "pass")

    dim_order = ["任务完成", "路径规划", "工具与事实一致性", "输出质量"]
    dimensions = []
    for name in dim_order:
        if name in dims:
            item = dims[name]
            item["pass_rate"] = round(item["passed"] / item["total"], 3) if item["total"] else None
            dimensions.append(item)
    for name, item in dims.items():
        if name not in dim_order:
            item["pass_rate"] = round(item["passed"] / item["total"], 3) if item["total"] else None
            dimensions.append(item)

    usage: dict[str, int] = {}
    for t in traces:
        key = t.get("skill_id") or "general"
        usage[key] = usage.get(key, 0) + 1
    skill_usage = [
        {"skill_id": k, "name": skill_map.get(k, "未命中技能 / 兜底"), "runs": v}
        for k, v in sorted(usage.items(), key=lambda kv: kv[1], reverse=True)
    ]

    def _avg(values: list[float]) -> float:
        return round(sum(values) / len(values), 1) if values else 0

    mcp_tool_count = sum(len(m.get("tools") or []) for m in mcp if m.get("enabled"))
    llm = config.llm_settings()
    return {
        "mode": {
            "type": config.current_mode(),
            "label": "在线模式（LLM）" if llm["enabled"] else "演示模式（SOP 规则引擎）",
            "model": llm["model"] if llm["enabled"] else None,
        },
        "counts": {
            "skills_total": len(skills),
            "skills_enabled": sum(1 for s in skills if s.get("enabled")),
            "mcp_total": len(mcp),
            "mcp_connected": sum(1 for m in mcp if m.get("status") == "connected"),
            "tools_builtin": len(tools.BUILTIN_TOOLS),
            "tools_mcp": mcp_tool_count,
            "sessions": len(sessions),
            "traces": len(traces),
        },
        "metrics": {
            "pass_rate": round(len(passed) / len(graded), 3) if graded else None,
            "graded": len(graded),
            "passed": len(passed),
            "avg_latency_ms": _avg([t.get("latency_ms", 0) for t in traces]),
            "avg_tool_calls": _avg([len(t.get("tool_calls") or []) for t in traces]),
            "avg_llm_rounds": _avg([t.get("llm_rounds", 0) for t in traces]),
            "avg_tokens": _avg([(t.get("tokens") or {}).get("total", 0) for t in traces]),
            "total_tokens": sum((t.get("tokens") or {}).get("total", 0) for t in traces),
        },
        "dimensions": dimensions,
        "skill_usage": skill_usage,
        "recent_traces": [trace_summary(t) for t in traces[:8]],
    }