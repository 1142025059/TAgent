"""Agent 运行时：LangGraph 状态图（路由 → SOP 执行 / LLM 工具循环 → 回复）+ Trace 采集 + 评测落库。

两种模式：
- sop（默认，无需大模型）：按技能配置的 SOP 步骤确定性执行，条件分支用 when 表达式判断，写操作前有确认闸门。
- llm（配置了 LLM 后启用）：把该技能的 allowed_tools 交给模型做 ReAct 循环，失败时自动回退到 SOP 引擎。

图结构：
    START → route → (sop_exec ⇄ sop_exec) → respond → END
                  ↘ (llm_model ⇄ llm_tools) → respond
                  ↘ confirm_exec（执行用户确认过的 LLM 写操作）→ respond
                  ↘ respond（澄清追问 / 取消）
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, AsyncIterator, TypedDict

from jinja2 import ChainableUndefined, Environment
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from tagent import config as app_config
from tagent import store, tools
from tagent.grading import grade_trace
from tagent.util import new_id, now_iso

_JINJA = Environment(undefined=ChainableUndefined, trim_blocks=True, lstrip_blocks=True, autoescape=False)

ORDER_RE = re.compile(r"(?:DD\d{6,}|[A-Z]{2,4}\d{8,})", re.I)
PHONE_RE = re.compile(r"1[3-9]\d{9}")
PHONE_TAIL_RE = re.compile(r"(?:尾号|后四位|后4位)\D{0,4}(\d{4})")

# 工具名 → 回复模板里 results 的变量名（与种子技能 steps.save_as 保持一致）
RESULT_KEYS = {
    "query_order": "order",
    "query_logistics": "logistics",
    "query_policy": "policy",
    "check_after_sale_eligibility": "eligibility",
    "apply_refund": "refund",
    "handoff_to_human": "handoff",
}

# 否定前缀：否定词后面至多跟几个修饰字（如“不用转人工”“先别帮我退款”）就紧接触发词时，视为否定该意图
_NEG_BEFORE_RE = re.compile(r"(?:不要|不用|不需要|不必|没必要|不想|先别|别再|别)(?:帮我|给我|再)?[^\s，。！？,.!?]{0,3}$")

HELP_TEXT = """您好，我是 TAgent 客服助手，可以帮您：

- 📦 查询订单与物流（例如：查一下订单 DD20261201001 到哪了）
- 📋 解答退款、退货、换货、运费等政策（例如：退款政策是什么？）
- 💰 办理退款申请（例如：订单 DD20261201003 我想申请退款）
- 🧑‍💼 转接人工客服（例如：转人工）

请告诉我您的订单号或具体问题～"""


# ---------------------------------------------------------------------------
# Trace 记录器
# ---------------------------------------------------------------------------

class RunRecorder:
    def __init__(self, session_id: str, user_message: str, mode: str) -> None:
        self.t0 = time.perf_counter()
        self.seq = 0
        self.trace: dict[str, Any] = {
            "id": new_id("t"),
            "session_id": session_id,
            "created_at": now_iso(),
            "user_message": user_message,
            "mode": mode,
            "skill_id": None,
            "skill_name": None,
            "route_reason": None,
            "events": [],
            "tool_calls": [],
            "llm_rounds": 0,
            "tokens": {"prompt": 0, "completion": 0, "total": 0},
            "latency_ms": 0,
            "ttft_ms": None,
            "status": "ok",
            "pending_confirmation": False,
            "cancelled": False,
            "awaiting_slot": False,
            "entities": {},
            "answer": "",
            "checks": None,
        }

    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self.t0) * 1000)

    def event(self, etype: str, data: dict | None = None) -> dict:
        self.seq += 1
        ev: dict[str, Any] = {"seq": self.seq, "type": etype, "ts": now_iso(), "elapsed_ms": self.elapsed_ms()}
        if data is not None:
            ev["data"] = data
        self.trace["events"].append(ev)
        if etype == "answer" and self.trace.get("ttft_ms") is None:
            self.trace["ttft_ms"] = ev["elapsed_ms"]
        return ev


def _emit(rec: RunRecorder, etype: str, data: dict | None = None) -> None:
    """记录事件，并（在 LangGraph 节点上下文内）推给自定义流。"""
    ev = rec.event(etype, data)
    try:
        writer = get_stream_writer()
        writer(ev)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 状态
# ---------------------------------------------------------------------------

class AgentState(TypedDict, total=False):
    session_id: str
    user_message: str
    history: list[dict]
    mode: str
    session_pending: dict | None
    session_awaiting: dict | None
    awaiting_action: dict | None
    pending_op: dict | None
    route_action: str  # run | confirm | cancel | clarify
    skill_id: str | None
    skill: dict | None
    route_reason: str
    entities: dict
    results: dict
    step_index: int
    tool_calls: list[dict]
    confirmed_pending: bool
    pending_action: dict | None
    answer: str | None
    llm_rounds: int
    tokens: dict
    llm_messages: list[Any]
    llm_should_tools: bool
    llm_failed: bool
    error: str | None


# ---------------------------------------------------------------------------
# 路由与 SOP 辅助
# ---------------------------------------------------------------------------

def _is_negative(text: str) -> bool:
    t = (text or "").strip().lower()
    return any(k in t for k in ("取消", "不用", "不要", "算了", "放弃", "不提交", "否", "no"))


def _is_affirmative(text: str) -> bool:
    t = (text or "").strip().lower()
    if _is_negative(t):
        return False
    if t in ("好", "好的", "行", "可以", "嗯", "对", "嗯嗯"):
        return True
    return any(k in t for k in ("确认", "确定", "同意", "提交", "继续", "yes", "ok", "okay"))


def extract_entities(message: str) -> dict:
    text = (message or "").strip()
    ent: dict[str, Any] = {"message": text}
    m = ORDER_RE.search(text)
    if m:
        ent["order_id"] = m.group(0).upper()
    pm = PHONE_RE.search(text)
    if pm:
        ent["phone"] = pm.group(0)
    else:
        tm = PHONE_TAIL_RE.search(text)
        if tm:
            ent["phone"] = tm.group(1)
    topics = [key for key in tools.POLICIES if key in text]
    ent["topic"] = "、".join(topics) or text[:60]
    ent["reason"] = text
    return ent


def _negated_at(text: str, idx: int) -> bool:
    """触发词出现的位置前面是否紧贴否定词（含“不用转人工”这类中间夹 1-3 个字的情况）。"""
    prefix = text[max(0, idx - 12):idx].strip()
    return bool(_NEG_BEFORE_RE.search(prefix))


def match_skill(message: str, skills: list[dict]) -> tuple[dict | None, str, int]:
    text = (message or "").strip().lower()
    best: dict | None = None
    best_score = 0
    best_hits: list[str] = []
    for skill in skills:
        if not skill.get("enabled"):
            continue
        hits: list[str] = []
        score = 0
        for t in (skill.get("triggers") or []):
            if not t:
                continue
            needle = t.lower()
            start = 0
            while True:
                idx = text.find(needle, start)
                if idx < 0:
                    break
                if not _negated_at(text, idx):
                    hits.append(t)
                    score += len(t)
                    break
                start = idx + len(needle)
        if skill.get("id") and skill["id"].lower() in text:
            score += 100
            hits.append(skill["id"])
        if skill.get("name") and skill["name"] in message:
            score += 80
            hits.append(skill["name"])
        if score > best_score:
            best, best_score, best_hits = skill, score, hits
    if best is None:
        return None, "未命中任何技能的触发词", 0
    return best, f"命中触发词：{'、'.join(best_hits)}（得分 {best_score}）", best_score


def _social_reply(message: str) -> str | None:
    """致谢 / 道别等轻量寒暄，不进入业务技能。"""
    t = (message or "").strip().lower()
    if not t or len(t) > 16:
        return None
    if any(k in t for k in ("谢谢", "感谢", "多谢", "thanks", "thank you", "thx")):
        return "不客气～很高兴能帮到您！还有其他订单或售后问题，随时找我。"
    if any(k in t for k in ("再见", "拜拜", "bye")) or t in ("没事了", "没有了"):
        return "好的，感谢您的咨询，祝您生活愉快！有需要随时再来找我～"
    return None


def _first_missing_slot(skill: dict, entities: dict) -> list[str] | None:
    """检查技能第一个工具步骤需要的必填参数是否已从用户消息里拿到，缺什么返回什么。"""
    for step in skill.get("steps") or []:
        tool_id = step.get("tool")
        if not tool_id:
            continue
        spec = tools.BUILTIN_TOOLS.get(tool_id)
        if spec is None:
            return None
        missing = [p.name for p in spec.params if p.required and not entities.get(p.name)]
        if not missing and spec.any_of and not any(entities.get(k) for k in spec.any_of):
            missing = list(spec.any_of)
        return missing or None
    return None


def _slot_question(skill: dict, missing: list[str]) -> str:
    name = skill.get("name") or "办理业务"
    if any(k in ("order_id", "phone") for k in missing):
        return (
            f"好的，为了帮您完成「{name}」，请把**订单号**发给我（例如 DD20261201001），"
            "或者下单手机号的后四位～"
        )
    labels = {"topic": "想咨询的政策主题（如退款、退货、运费、价保）"}
    need = "、".join(labels.get(k, k) for k in missing)
    return f"好的，为了帮您完成「{name}」，请补充：{need}。"


def _results_from_calls(calls: list[dict]) -> dict:
    """从工具调用记录还原回复模板需要的 results 变量。"""
    results: dict[str, Any] = {}
    for c in calls or []:
        key = RESULT_KEYS.get(c.get("name") or "")
        if key:
            results[key] = c.get("result") or {}
    return results


def _find_order(calls: list[dict]) -> dict | None:
    for c in reversed(calls or []):
        res = c.get("result")
        if c.get("name") == "query_order" and isinstance(res, dict) and res.get("id"):
            return res
    return None


def _confirm_question(tool_id: str, title: str, calls: list[dict]) -> str:
    """写操作前向用户确认的话术（SOP 与 LLM 模式共用）。"""
    if tool_id == "apply_refund":
        order = _find_order(calls)
        if order:
            return (
                f"即将为订单 **{order.get('id')}**（{order.get('item', '')}，¥{order.get('amount')}）提交退款申请。\n\n"
                "请回复「确认」继续提交，或回复「取消」放弃本次申请。"
            )
    return f"即将执行写操作「{title}」，请回复「确认」继续，或回复「取消」放弃。"


def _resolve_value(value: Any, state: dict) -> Any:
    """解析步骤参数模板：$var / $result.field / $message。"""
    if isinstance(value, str) and value.startswith("$"):
        ref = value[1:]
        if ref == "message":
            return (state.get("entities") or {}).get("message") or state.get("user_message", "")
        parts = ref.split(".")
        if len(parts) == 1:
            if ref in (state.get("entities") or {}):
                return state["entities"][ref]
            if ref in (state.get("results") or {}):
                return state["results"][ref]
            return ""
        cur: Any = (state.get("results") or {}).get(parts[0])
        if cur is None:
            cur = (state.get("entities") or {}).get(parts[0])
        for p in parts[1:]:
            cur = cur.get(p) if isinstance(cur, dict) else None
        return cur if cur is not None else ""
    if isinstance(value, dict):
        return {k: _resolve_value(v, state) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_value(v, state) for v in value]
    return value


def _build_args(step: dict, state: dict) -> dict:
    spec = tools.BUILTIN_TOOLS.get(step.get("tool") or "")
    args: dict[str, Any] = {}
    for key, value in (step.get("args") or {}).items():
        resolved = _resolve_value(value, state)
        if resolved not in (None, ""):
            args[key] = resolved
    if spec is not None:
        ent = state.get("entities") or {}
        for p in spec.params:
            if p.name in args:
                continue
            if p.name in ent and ent[p.name] not in (None, ""):
                args[p.name] = ent[p.name]
    return args


def _eval_when(expr: str | None, state: dict) -> bool:
    if not expr or not expr.strip():
        return True
    ctx: dict[str, Any] = {"message": state.get("user_message", ""), "entities": state.get("entities") or {}}
    ctx.update(state.get("entities") or {})
    ctx.update(state.get("results") or {})
    try:
        return bool(eval(expr, {"__builtins__": {}}, ctx))  # noqa: S307 - 本地管理端配置的 SOP 条件
    except Exception:
        return False


def _default_summary(state: dict) -> str:
    results = state.get("results") or {}
    lines = [f"- {key}：{tools.summarize_result(res)}" for key, res in results.items()]
    if not lines:
        return "已为您处理完成。"
    return "处理结果：\n" + "\n".join(lines)


def _template_ctx(state: dict) -> dict:
    ctx: dict[str, Any] = {"message": state.get("user_message", ""), "entities": state.get("entities") or {}}
    ctx.update(state.get("entities") or {})
    ctx.update(state.get("results") or {})
    ctx["default_summary"] = _default_summary(state)
    return ctx


def render_template(template: str, ctx: dict) -> str:
    if not template or not template.strip():
        return ""
    try:
        out = _JINJA.from_string(template).render(**ctx)
    except Exception:
        return ""
    out = out.strip()
    return re.sub(r"\n{3,}", "\n\n", out)


# ---------------------------------------------------------------------------
# LLM 辅助（在线模式）
# ---------------------------------------------------------------------------

def _chat_model():
    from langchain_openai import ChatOpenAI

    llm = app_config.llm_settings()
    kwargs: dict[str, Any] = {"model": llm["model"], "api_key": llm["api_key"], "temperature": 0}
    if llm["base_url"]:
        kwargs["base_url"] = llm["base_url"]
    return ChatOpenAI(**kwargs)


def _message_text(msg: Any) -> str:
    content = getattr(msg, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return str(content or "")


def _record_llm_usage(rec: RunRecorder, msg: Any) -> None:
    rec.trace["llm_rounds"] = int(rec.trace.get("llm_rounds") or 0) + 1
    usage = getattr(msg, "usage_metadata", None) or {}
    prompt = int(usage.get("input_tokens") or 0)
    completion = int(usage.get("output_tokens") or 0)
    total = int(usage.get("total_tokens") or (prompt + completion))
    tokens = rec.trace["tokens"]
    tokens["prompt"] += prompt
    tokens["completion"] += completion
    tokens["total"] += total


def _system_prompt(skill: dict) -> str:
    base = (
        "你是 TAgent 电商客服助手，语气友好、简洁、准确。只能依据工具返回的真实数据回答，"
        "禁止编造订单、物流与政策信息；信息不足时先向用户追问，不要臆测。\n"
        "工作规则：\n"
        "1. 必须按当前技能的流程调用工具获取事实，不要凭猜测回答；也不要向用户索要工具的非必填参数（用户没说明的留空或使用用户原话即可）。\n"
        "2. 退款等写操作必须通过对应的写操作工具发起（例如 apply_refund）：调用后系统会自动暂停并请用户确认，用户确认后才会真正执行。"
        "不要只在文字里询问用户“是否确认”而不调用工具，也不要在调用前就声称已经提交。\n"
        "3. 工具返回什么就答什么，回复中引用关键信息（订单号、状态、物流、单号、退款单号、工单号等）。"
    )
    parts = [base]
    if skill.get("instructions"):
        parts.append(f"当前技能：{skill.get('name', '')}\n{skill['instructions']}")
    return "\n\n".join(parts)


def _llm_tool_defs(skill: dict) -> list[dict]:
    defs: list[dict] = []
    for tid in skill.get("allowed_tools") or []:
        spec = tools.BUILTIN_TOOLS.get(tid)
        if spec is None:
            continue
        defs.append(
            {
                "type": "function",
                "function": {
                    "name": spec.id,
                    "description": spec.description,
                    "parameters": tools.tool_schema(spec),
                },
            }
        )
    return defs


async def _llm_route(message: str, skills: list[dict], rec: RunRecorder) -> dict | None:
    """规则未命中时的兜底：让模型从启用技能里选一个。"""
    if not skills:
        return None
    try:
        model = _chat_model()
        listing = "\n".join(
            f"- {s['id']}: {s.get('name', '')} — {s.get('description', '')}" for s in skills
        )
        prompt = (
            "你是客服系统的意图路由器。根据用户消息，从下列技能中选出最匹配的一个，只输出技能 id；"
            f"都不匹配则输出 general。\n{listing}\n\n用户消息：{message}"
        )
        resp = await model.ainvoke([HumanMessage(content=prompt)])
        _record_llm_usage(rec, resp)
        text = _message_text(resp).strip().lower()
        for s in skills:
            if s["id"].lower() in text:
                return s
        return None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# LangGraph 节点
# ---------------------------------------------------------------------------

async def route_node(state: AgentState, config: RunnableConfig) -> dict:
    rec: RunRecorder = config["configurable"]["recorder"]
    msg = (state.get("user_message") or "").strip()
    pending = state.get("session_pending")

    if pending:
        skill = store.get_skill(pending.get("skill_id") or "")
        if skill is None:
            rec.trace["route_reason"] = "上一轮待确认的技能已被删除"
        elif _is_negative(msg):
            rec.trace["skill_id"] = skill.get("id")
            rec.trace["skill_name"] = skill.get("name")
            rec.trace["route_reason"] = "用户取消上一轮待确认的操作"
            _emit(rec, "route", {"action": "cancel", "skill_id": skill.get("id"), "skill_name": skill.get("name"), "reason": rec.trace["route_reason"]})
            return {"route_action": "cancel", "skill": skill, "skill_id": skill.get("id"), "route_reason": rec.trace["route_reason"]}
        elif _is_affirmative(msg):
            rec.trace["skill_id"] = skill.get("id")
            rec.trace["skill_name"] = skill.get("name")
            rec.trace["route_reason"] = "用户确认上一轮待提交的写操作"
            _emit(rec, "route", {"action": "confirm", "skill_id": skill.get("id"), "skill_name": skill.get("name"), "reason": rec.trace["route_reason"]})
            result: dict[str, Any] = {
                "route_action": "confirm",
                "skill_id": skill.get("id"),
                "skill": skill,
                "route_reason": rec.trace["route_reason"],
                "entities": pending.get("entities") or {},
                "results": pending.get("results") or {},
                "tool_calls": pending.get("tool_calls") or [],
                "awaiting_action": None,
            }
            if pending.get("source") == "llm" and pending.get("action"):
                # LLM 模式挂起的写操作：确认后直接执行该工具，不再回到模型
                result["pending_op"] = pending["action"]
            else:
                result["step_index"] = pending.get("step_index", 0)
                result["confirmed_pending"] = True
            return result
        # 其他内容：放弃挂起操作，按新问题继续路由

    skills = [s for s in store.list_skills() if s.get("enabled")]
    skill, reason, score = match_skill(msg, skills)
    ent = extract_entities(msg)

    # 上一轮因缺少订单信息被追问：本轮消息带了订单号/手机号时，优先承接上一轮技能
    awaiting = state.get("session_awaiting") or {}
    if awaiting.get("skill_id"):
        aw = next((s for s in skills if s.get("id") == awaiting.get("skill_id")), None)
        if aw is not None and (ent.get("order_id") or ent.get("phone")):
            same_skill = skill is not None and skill.get("id") == aw.get("id")
            if skill is None or same_skill or score < 4:
                old_entities = awaiting.get("entities") or {}
                merged = dict(old_entities)
                merged.update({k: v for k, v in ent.items() if v})
                if skill is not None and same_skill:
                    # 用户完整重述了诉求：沿用新消息文本
                    ent = merged
                    reason = f"{reason}（补齐上一轮缺少的订单信息）"
                else:
                    # 用户只补了订单信息：保留上一轮的原始诉求文本（用于回复与退款原因）
                    if old_entities.get("message"):
                        merged["message"] = old_entities["message"]
                        merged["reason"] = old_entities.get("reason") or old_entities["message"]
                        merged["topic"] = old_entities.get("topic") or merged.get("topic")
                    ent = merged
                    reason = f"承接上一轮未完成的技能「{aw.get('name')}」，已补齐订单信息"
                skill = aw
                score = 100

    if skill is None and state.get("mode") == "llm":
        skill = await _llm_route(msg, skills, rec)
        if skill is not None:
            reason = f"规则未命中，由 LLM 路由到技能 {skill['id']}"

    # 只发了一串订单号 / 手机号（没带其他诉求）：默认按订单查询处理（只读、安全）
    if skill is None and (ent.get("order_id") or ent.get("phone")):
        default_skill = next((s for s in skills if s.get("id") == "order_logistics"), None)
        if default_skill is not None:
            skill = default_skill
            reason = "仅提供了订单号/手机号，默认按订单物流查询处理"

    if skill is None:
        social = _social_reply(msg)
        if social:
            rec.trace["route_reason"] = "寒暄类消息，直接回应"
            _emit(rec, "route", {"action": "clarify", "skill_id": None, "skill_name": None, "reason": rec.trace["route_reason"]})
            return {"route_action": "clarify", "skill": None, "skill_id": None, "route_reason": rec.trace["route_reason"], "answer": social, "awaiting_action": None}
        rec.trace["route_reason"] = reason
        rec.trace["skill_id"] = None
        rec.trace["skill_name"] = None
        _emit(rec, "route", {"action": "clarify", "skill_id": None, "skill_name": None, "reason": reason})
        return {"route_action": "clarify", "skill": None, "skill_id": None, "route_reason": reason, "awaiting_action": None}

    # SOP 模式：第一个工具步骤缺少必填参数（如订单号）时先追问，下一轮补齐后接着执行
    if state.get("mode") != "llm":
        missing = _first_missing_slot(skill, ent)
        if missing:
            question = _slot_question(skill, missing)
            rec.trace["skill_id"] = skill.get("id")
            rec.trace["skill_name"] = skill.get("name")
            rec.trace["route_reason"] = f"命中技能「{skill.get('name')}」，但缺少必要信息，已向用户追问"
            _emit(rec, "route", {"action": "clarify", "skill_id": skill.get("id"), "skill_name": skill.get("name"), "reason": rec.trace["route_reason"]})
            return {
                "route_action": "clarify",
                "skill": skill,
                "skill_id": skill.get("id"),
                "route_reason": rec.trace["route_reason"],
                "entities": ent,
                "awaiting_action": {"skill_id": skill.get("id"), "entities": ent},
                "answer": question,
            }

    rec.trace["skill_id"] = skill.get("id")
    rec.trace["skill_name"] = skill.get("name")
    rec.trace["route_reason"] = reason
    _emit(rec, "route", {"action": "run", "skill_id": skill.get("id"), "skill_name": skill.get("name"), "reason": reason})
    return {
        "route_action": "run",
        "skill_id": skill.get("id"),
        "skill": skill,
        "route_reason": reason,
        "entities": ent,
        "results": {},
        "tool_calls": [],
        "step_index": 0,
        "awaiting_action": None,
        "pending_op": None,
    }


def route_cond(state: AgentState) -> str:
    action = state.get("route_action") or "run"
    if action in ("cancel", "clarify"):
        return "respond"
    if action == "confirm":
        return "confirm_exec" if state.get("pending_op") else "sop_exec"
    if state.get("mode") == "llm":
        return "llm_model"
    return "sop_exec"


async def sop_exec_node(state: AgentState, config: RunnableConfig) -> dict:
    rec: RunRecorder = config["configurable"]["recorder"]
    skill = state.get("skill") or {}
    steps = skill.get("steps") or []
    idx = int(state.get("step_index") or 0)

    # 跳过条件不满足的步骤，找到下一个要执行的步骤
    while idx < len(steps):
        step = steps[idx] or {}
        if step.get("tool") and not _eval_when(step.get("when"), state):
            _emit(
                rec,
                "step_skipped",
                {
                    "index": idx + 1,
                    "title": step.get("title") or step.get("id"),
                    "tool": step.get("tool"),
                    "reason": f"条件不满足：{step.get('when')}",
                },
            )
            idx += 1
            continue
        break
    if idx >= len(steps):
        return {"step_index": idx}

    step = steps[idx] or {}
    tool_id = step.get("tool")
    title = step.get("title") or step.get("id") or f"步骤 {idx + 1}"
    if not tool_id:
        return {"step_index": idx + 1}

    args = _build_args(step, state)

    # 写操作确认闸门：第一次到达该步骤时停下来问用户
    if step.get("confirm") and not state.get("confirmed_pending"):
        question = _confirm_question(tool_id, title, state.get("tool_calls") or [])
        rec.trace["pending_confirmation"] = True
        _emit(rec, "confirm", {"action": tool_id, "title": title, "args": args, "question": question})
        _emit(rec, "answer", {"content": question, "pending": True})
        pending = {
            "source": "sop",
            "skill_id": skill.get("id"),
            "step_index": idx,
            "entities": state.get("entities") or {},
            "results": state.get("results") or {},
            "tool_calls": state.get("tool_calls") or [],
            "action": {"tool": tool_id, "args": args, "title": title},
        }
        return {"pending_action": pending, "answer": question, "step_index": idx}

    _emit(rec, "step_start", {"index": idx + 1, "title": title, "tool": tool_id})
    seq = len(rec.trace["tool_calls"]) + 1
    call_id = f"tc{seq}"
    _emit(rec, "tool_call", {"call_id": call_id, "name": tool_id, "args": args, "title": title})

    t0 = time.perf_counter()
    result = tools.call_tool(tool_id, args)
    duration = int((time.perf_counter() - t0) * 1000)
    ok = not (isinstance(result, dict) and result.get("error"))
    summary = tools.summarize_result(result)
    record = {
        "seq": seq,
        "name": tool_id,
        "args": args,
        "ok": ok,
        "error": result.get("error") if isinstance(result, dict) else None,
        "summary": summary,
        "result": result,
        "duration_ms": duration,
    }
    rec.trace["tool_calls"].append(record)
    _emit(rec, "tool_result", {"call_id": call_id, "name": tool_id, "ok": ok, "summary": summary, "result": result, "duration_ms": duration})

    results = dict(state.get("results") or {})
    results[step.get("save_as") or step.get("id") or tool_id] = result
    tool_calls = list(state.get("tool_calls") or []) + [record]
    return {
        "step_index": idx + 1,
        "results": results,
        "tool_calls": tool_calls,
        "confirmed_pending": False,
        "pending_action": None,
    }


def sop_cond(state: AgentState) -> str:
    steps = (state.get("skill") or {}).get("steps") or []
    if state.get("pending_action"):
        return "respond"
    if int(state.get("step_index") or 0) >= len(steps):
        return "respond"
    return "sop_exec"


async def confirm_exec_node(state: AgentState, config: RunnableConfig) -> dict:
    """执行用户在上一轮明确确认过的写操作（LLM 模式挂起的 pending 走这里，SOP 模式仍由 sop_exec 续跑）。"""
    rec: RunRecorder = config["configurable"]["recorder"]
    op = state.get("pending_op") or {}
    tool_id = op.get("tool") or ""
    args = op.get("args") or {}
    title = op.get("title") or tool_id
    prev_calls = list(state.get("tool_calls") or [])

    _emit(rec, "step_start", {"index": len(prev_calls) + 1, "title": title, "tool": tool_id})
    seq = len(prev_calls) + 1
    call_id = f"tc{seq}"
    _emit(rec, "tool_call", {"call_id": call_id, "name": tool_id, "args": args, "title": title})

    t0 = time.perf_counter()
    result = tools.call_tool(tool_id, args)
    duration = int((time.perf_counter() - t0) * 1000)
    ok = not (isinstance(result, dict) and result.get("error"))
    summary = tools.summarize_result(result)
    record = {
        "seq": seq,
        "name": tool_id,
        "args": args,
        "ok": ok,
        "error": result.get("error") if isinstance(result, dict) else None,
        "summary": summary,
        "result": result,
        "duration_ms": duration,
    }
    _emit(rec, "tool_result", {"call_id": call_id, "name": tool_id, "ok": ok, "summary": summary, "result": result, "duration_ms": duration})

    results = dict(state.get("results") or {})
    results[RESULT_KEYS.get(tool_id, tool_id)] = result
    return {"tool_calls": prev_calls + [record], "results": results, "pending_op": None}


async def llm_model_node(state: AgentState, config: RunnableConfig) -> dict:
    rec: RunRecorder = config["configurable"]["recorder"]
    skill = state.get("skill") or {}
    try:
        model = _chat_model()
        tool_defs = _llm_tool_defs(skill)
        bound = model.bind_tools(tool_defs) if tool_defs else model

        msgs = list(state.get("llm_messages") or [])
        if not msgs:
            msgs.append(SystemMessage(content=_system_prompt(skill)))
            for item in (state.get("history") or [])[-6:]:
                if item.get("role") == "user":
                    msgs.append(HumanMessage(content=item.get("content") or ""))
                elif item.get("role") == "assistant":
                    msgs.append(AIMessage(content=item.get("content") or ""))
            msgs.append(HumanMessage(content=state.get("user_message", "")))

        rounds = int(state.get("llm_rounds") or 0)
        resp = await bound.ainvoke(msgs)
        _record_llm_usage(rec, resp)
        msgs.append(resp)
        tool_calls = list(getattr(resp, "tool_calls", None) or [])
        _emit(
            rec,
            "llm",
            {
                "round": rounds + 1,
                "tool_calls": [tc.get("name") for tc in tool_calls],
                "content_preview": _message_text(resp)[:120],
            },
        )
        if tool_calls and rounds + 1 < 8:
            return {"llm_messages": msgs, "llm_rounds": rounds + 1, "llm_should_tools": True}
        text = _message_text(resp).strip()
        return {"llm_messages": msgs, "llm_rounds": rounds + 1, "llm_should_tools": False, "answer": text}
    except Exception as exc:  # 回退到 SOP 规则引擎，保证服务可用
        _emit(rec, "error", {"message": f"LLM 调用失败，已回退到 SOP 规则引擎：{exc}"})
        return {"llm_failed": True}


async def llm_tools_node(state: AgentState, config: RunnableConfig) -> dict:
    rec: RunRecorder = config["configurable"]["recorder"]
    skill = state.get("skill") or {}
    msgs = list(state.get("llm_messages") or [])
    last = msgs[-1] if msgs else None
    requested = list(getattr(last, "tool_calls", None) or [])
    new_msgs = list(msgs)
    acc = list(state.get("tool_calls") or [])

    for tc in requested:
        name = tc.get("name") or ""
        args = tc.get("args") or {}
        spec = tools.BUILTIN_TOOLS.get(name)

        # 写操作确认闸门：即使模型自己决定调用（如 apply_refund），也绝不直接执行，先挂起等用户确认
        if spec is not None and spec.write:
            question = _confirm_question(name, spec.name, acc)
            rec.trace["pending_confirmation"] = True
            _emit(rec, "confirm", {"action": name, "title": spec.name, "args": args, "question": question})
            _emit(rec, "answer", {"content": question, "pending": True})
            pending = {
                "source": "llm",
                "skill_id": skill.get("id"),
                "action": {"tool": name, "args": args, "title": spec.name},
                "entities": state.get("entities") or {},
                "results": _results_from_calls(acc),
                "tool_calls": acc,
            }
            return {"llm_messages": msgs, "tool_calls": acc, "pending_action": pending, "answer": question, "llm_should_tools": False}

        call_id = tc.get("id") or new_id("call")
        _emit(rec, "tool_call", {"call_id": call_id, "name": name, "args": args})

        t0 = time.perf_counter()
        result = tools.call_tool(name, args)
        duration = int((time.perf_counter() - t0) * 1000)
        ok = not (isinstance(result, dict) and result.get("error"))
        summary = tools.summarize_result(result)
        seq = len(rec.trace["tool_calls"]) + 1
        record = {
            "seq": seq,
            "name": name,
            "args": args,
            "ok": ok,
            "error": result.get("error") if isinstance(result, dict) else None,
            "summary": summary,
            "result": result,
            "duration_ms": duration,
        }
        rec.trace["tool_calls"].append(record)
        acc.append(record)
        _emit(rec, "tool_result", {"call_id": call_id, "name": name, "ok": ok, "summary": summary, "result": result, "duration_ms": duration})
        new_msgs.append(ToolMessage(content=json.dumps(result, ensure_ascii=False), tool_call_id=call_id))

    return {"llm_messages": new_msgs, "tool_calls": acc}


def llm_cond(state: AgentState) -> str:
    if state.get("pending_action"):
        return "respond"
    if state.get("llm_failed"):
        # 还没执行过任何工具时回退到 SOP 从零开始是安全的；
        # 已经执行过工具时不再重跑 SOP（否则会重复调用工具），改为用已有结果渲染回复
        return "sop_exec" if not state.get("tool_calls") else "respond"
    if state.get("llm_should_tools"):
        return "llm_tools"
    return "respond"


async def respond_node(state: AgentState, config: RunnableConfig) -> dict:
    rec: RunRecorder = config["configurable"]["recorder"]
    action = state.get("route_action") or "run"
    answer = (state.get("answer") or "").strip()
    pending = state.get("pending_action")

    if action == "cancel":
        answer = "好的，已取消本次操作，没有提交任何申请。还需要我帮您做什么吗？"
    elif not answer and action == "clarify":
        answer = HELP_TEXT
    elif not answer:
        skill = state.get("skill") or {}
        # LLM 模式/回退路径没有维护 results 字典，从工具调用记录里还原模板变量
        results = dict(state.get("results") or {})
        if not results and state.get("tool_calls"):
            results = _results_from_calls(state.get("tool_calls") or [])
        ctx = _template_ctx({**state, "results": results})
        answer = render_template(skill.get("reply_template") or "", ctx)
        if not answer:
            answer = ctx["default_summary"]

    rec.trace["answer"] = answer
    # 等待确认的回合已经在闸门处发过带 pending 标记的 answer 事件，不再重复发
    if not (pending and answer):
        _emit(rec, "answer", {"content": answer})
    return {"answer": answer}


# ---------------------------------------------------------------------------
# 编译图
# ---------------------------------------------------------------------------

_GRAPH = None


def build_graph():
    graph = StateGraph(AgentState)
    graph.add_node("route", route_node)
    graph.add_node("sop_exec", sop_exec_node)
    graph.add_node("confirm_exec", confirm_exec_node)
    graph.add_node("llm_model", llm_model_node)
    graph.add_node("llm_tools", llm_tools_node)
    graph.add_node("respond", respond_node)

    graph.add_edge(START, "route")
    graph.add_conditional_edges(
        "route",
        route_cond,
        {"sop_exec": "sop_exec", "llm_model": "llm_model", "confirm_exec": "confirm_exec", "respond": "respond"},
    )
    graph.add_conditional_edges("sop_exec", sop_cond, {"sop_exec": "sop_exec", "respond": "respond"})
    graph.add_edge("confirm_exec", "respond")
    graph.add_conditional_edges("llm_model", llm_cond, {"llm_tools": "llm_tools", "respond": "respond", "sop_exec": "sop_exec"})
    graph.add_edge("llm_tools", "llm_model")
    graph.add_edge("respond", END)
    return graph.compile()


def get_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH


# ---------------------------------------------------------------------------
# 对外入口：跑一轮对话，流式产出 (event_name, payload)
# ---------------------------------------------------------------------------

async def stream_turn(session: dict, message: str) -> AsyncIterator[tuple[str, dict]]:
    """执行一轮对话：追加用户消息 → 跑 LangGraph → 评测 → 落库，过程中产出事件。"""
    store.ensure_storage()
    mode = app_config.current_mode()
    rec = RunRecorder(session["id"], message, mode)
    history = [
        {"role": m.get("role"), "content": m.get("content", "")}
        for m in (session.get("messages") or [])
        if m.get("role") in ("user", "assistant")
    ][-6:]

    # 用户消息先入会话（同时更新自动标题）
    store.append_message(session, "user", message)
    yield ("session", {"session_id": session["id"], "title": session["title"]})

    initial: AgentState = {
        "session_id": session["id"],
        "user_message": message,
        "history": history,
        "mode": mode,
        "session_pending": session.get("pending"),
        "session_awaiting": session.get("awaiting"),
        "step_index": 0,
        "results": {},
        "tool_calls": [],
    }

    final_state: dict = dict(initial)
    try:
        async for item in get_graph().astream(
            initial,
            config={"configurable": {"recorder": rec}},
            stream_mode=["custom", "values"],
        ):
            kind, chunk = item
            if kind == "custom":
                yield ("run", chunk)
            elif kind == "values":
                final_state = chunk
    except Exception as exc:  # noqa: BLE001
        rec.trace["status"] = "error"
        rec.trace["error"] = str(exc)[:500]
        ev = rec.event("error", {"message": f"运行出错：{exc}"})
        yield ("run", ev)

    # ---- 收尾：评测 + 落库 ----
    answer = (final_state.get("answer") or rec.trace.get("answer") or "").strip()
    if not answer:
        answer = HELP_TEXT
    pending = final_state.get("pending_action")
    skill = final_state.get("skill") or {}
    rec.trace["answer"] = answer
    rec.trace["latency_ms"] = rec.elapsed_ms()
    rec.trace["pending_confirmation"] = bool(pending)
    rec.trace["cancelled"] = (not pending) and final_state.get("route_action") == "cancel"
    rec.trace["awaiting_slot"] = bool(final_state.get("awaiting_action"))
    rec.trace["entities"] = dict(final_state.get("entities") or {})
    rec.trace["skill_id"] = rec.trace.get("skill_id") or final_state.get("skill_id")
    rec.trace["skill_name"] = rec.trace.get("skill_name") or (skill.get("name") if skill else None)
    rec.trace["route_reason"] = rec.trace.get("route_reason") or final_state.get("route_reason")

    # 确认类回合会从 session.pending 恢复上一轮的工具调用，评测需看完整链路
    state_calls = final_state.get("tool_calls") or []
    if len(state_calls) > len(rec.trace["tool_calls"]):
        rec.trace["tool_calls"] = state_calls

    checks = grade_trace(rec.trace, skill if final_state.get("skill_id") else None)
    rec.trace["checks"] = checks

    session["pending"] = pending if pending else None
    session["awaiting"] = final_state.get("awaiting_action") or None

    tool_calls_light = [
        {
            "name": c.get("name"),
            "args": c.get("args") or {},
            "ok": c.get("ok"),
            "summary": c.get("summary", ""),
            "duration_ms": c.get("duration_ms", 0),
        }
        for c in rec.trace["tool_calls"]
    ]
    trace_light = {
        "trace_id": rec.trace["id"],
        "skill_id": rec.trace["skill_id"],
        "skill_name": rec.trace["skill_name"],
        "route_reason": rec.trace["route_reason"],
        "mode": mode,
        "latency_ms": rec.trace["latency_ms"],
        "llm_rounds": rec.trace["llm_rounds"],
        "tokens": rec.trace["tokens"],
        "tool_calls": tool_calls_light,
        "checks": checks,
        "pending_confirmation": bool(pending),
        "awaiting_slot": bool(rec.trace["awaiting_slot"]),
    }
    store.append_message(session, "assistant", answer, trace=trace_light)
    store.save_trace(rec.trace)

    yield (
        "done",
        {
            "session_id": session["id"],
            "message_id": session["messages"][-1]["id"] if session.get("messages") else None,
            "trace_id": rec.trace["id"],
            "answer": answer,
            "skill_id": rec.trace["skill_id"],
            "skill_name": rec.trace["skill_name"],
            "route_reason": rec.trace["route_reason"],
            "mode": mode,
            "latency_ms": rec.trace["latency_ms"],
            "llm_rounds": rec.trace["llm_rounds"],
            "tokens": rec.trace["tokens"],
            "tool_calls": tool_calls_light,
            "checks": checks,
            "pending_confirmation": bool(pending),
            "awaiting_slot": bool(rec.trace["awaiting_slot"]),
        },
    )