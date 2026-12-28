"""内置客服工具（演示数据 + 确定性实现）。

所有数据为本地演示数据，订单日期按运行当天动态生成，保证“7 天无理由”等规则始终可验证。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable

from tagent import config


# ---------------------------------------------------------------------------
# 演示数据
# ---------------------------------------------------------------------------

def _day(days_ago: int) -> str:
    return (date.today() - timedelta(days=days_ago)).isoformat()


def _build_orders() -> dict[str, dict]:
    return {
        "DD20261201001": {
            "id": "DD20261201001",
            "user": "林晓",
            "phone": "13800002211",
            "item": "静音机械键盘 K87",
            "qty": 1,
            "amount": 329.0,
            "status": "已发货",
            "paid_at": _day(3),
            "carrier": "顺丰速运",
            "tracking_no": "SF1234567890123",
            "shipped_days_ago": 2,
            "signed_days_ago": None,
            "custom": False,
        },
        "DD20261201002": {
            "id": "DD20261201002",
            "user": "陈一鸣",
            "phone": "13900003322",
            "item": "无线降噪耳机 Air3",
            "qty": 1,
            "amount": 599.0,
            "status": "待发货",
            "paid_at": _day(1),
            "carrier": "",
            "tracking_no": "",
            "shipped_days_ago": None,
            "signed_days_ago": None,
            "custom": False,
        },
        "DD20261201003": {
            "id": "DD20261201003",
            "user": "周雨桐",
            "phone": "13700004433",
            "item": "保温杯 500ml",
            "qty": 2,
            "amount": 158.0,
            "status": "已签收",
            "paid_at": _day(4),
            "carrier": "中通快递",
            "tracking_no": "ZT9876543210987",
            "shipped_days_ago": 3,
            "signed_days_ago": 2,
            "custom": False,
        },
        "DD20261201004": {
            "id": "DD20261201004",
            "user": "赵子涵",
            "phone": "13600005544",
            "item": "定制刻字项链",
            "qty": 1,
            "amount": 199.0,
            "status": "已签收",
            "paid_at": _day(6),
            "carrier": "韵达快递",
            "tracking_no": "YD1231231231231",
            "shipped_days_ago": 5,
            "signed_days_ago": 4,
            "custom": True,
        },
        "DD20261201005": {
            "id": "DD20261201005",
            "user": "孙浩",
            "phone": "13500006655",
            "item": "人体工学椅 Pro",
            "qty": 1,
            "amount": 899.0,
            "status": "已签收",
            "paid_at": _day(14),
            "carrier": "顺丰速运",
            "tracking_no": "SF5556667778889",
            "shipped_days_ago": 12,
            "signed_days_ago": 11,
            "custom": False,
        },
    }


ORDERS: dict[str, dict] = _build_orders()

POLICIES: dict[str, dict] = {
    "退款": {
        "title": "退款政策",
        "content": "未发货订单提交退款后立即原路退回；已发货订单需拒收或签收后退货入库，退款在仓库签收后 1-3 个工作日内原路退回。",
    },
    "退货": {
        "title": "退货政策",
        "content": "签收后 7 天内可申请七天无理由退货，商品需完好、吊牌与包装齐全。定制类商品、已拆封的贴身用品不支持七天无理由退货。",
    },
    "换货": {
        "title": "换货政策",
        "content": "签收后 15 天内可申请换货，同款同规格换新；因质量问题换货的运费由商家承担。",
    },
    "运费": {
        "title": "退换货运费说明",
        "content": "质量问题导致的退换货，运费由商家承担；七天无理由退货运费由买家承担；订单含运费险的，由运费险按保额赔付。",
    },
    "发票": {
        "title": "发票说明",
        "content": "下单后可申请电子发票，开具后发送至预留邮箱；已开票订单发生退款时，发票需先冲红。",
    },
    "价保": {
        "title": "价保说明",
        "content": "签收后 7 天内同款商品官方降价可申请价保退差价；秒杀、优惠券等活动价不支持价保。",
    },
}

_POLICY_OVERVIEW = (
    "七天无理由退货：签收后 7 天内、商品完好可申请，定制类商品除外；"
    "质量问题换货：签收后 15 天内；退款：入库后 1-3 个工作日原路退回；"
    "运费：质量问题商家承担，无理由退货买家承担（有运费险按运费险赔付）；"
    "价保：签收后 7 天内官方降价可申请。"
)


def _mask_phone(phone: str) -> str:
    return f"{phone[:3]}****{phone[-4:]}" if len(phone) >= 7 else phone


def _order_view(order: dict) -> dict:
    view = {
        "id": order["id"],
        "user": order["user"],
        "phone": _mask_phone(order["phone"]),
        "item": order["item"],
        "qty": order["qty"],
        "amount": order["amount"],
        "status": order["status"],
        "paid_at": order["paid_at"],
        "carrier": order.get("carrier", ""),
        "tracking_no": order.get("tracking_no", ""),
    }
    view["summary"] = (
        f"订单 {view['id']} | {view['status']} | {view['item']} ×{view['qty']} | ¥{view['amount']:.2f}"
    )
    return view


# ---------------------------------------------------------------------------
# 内置工具实现
# ---------------------------------------------------------------------------

def query_order(order_id: str | None = None, phone: str | None = None) -> dict:
    """按订单号或下单手机号（支持后四位）查询订单。"""
    oid = (order_id or "").strip().upper()
    phone_digits = re.sub(r"\D", "", phone or "")
    if not oid and not phone_digits:
        return {"error": "missing_param", "message": "请提供订单号（例如 DD20261201001），我来帮您查询。"}
    if oid:
        order = ORDERS.get(oid)
        if not order:
            return {"error": "not_found", "message": f"没有查到订单 {oid}，请核对订单号是否正确。"}
        return _order_view(order)
    tail = phone_digits[-4:]
    matches = [o for o in ORDERS.values() if o["phone"].endswith(tail)]
    if not matches:
        return {"error": "not_found", "message": f"没有查到手机尾号 {tail} 的订单，请核对手机号或直接提供订单号。"}
    if len(matches) > 1:
        ids = "、".join(o["id"] for o in matches)
        return {"error": "multiple", "message": f"该手机号下有 {len(matches)} 笔订单（{ids}），请提供要查询的订单号。"}
    return _order_view(matches[0])


def _logistics_traces(order: dict) -> list[dict]:
    carrier = order.get("carrier") or "快递"
    signed = order.get("signed_days_ago")
    shipped = order.get("shipped_days_ago")
    if shipped is None:
        return []
    traces: list[tuple[int, str, str]] = [
        (shipped, "20:10", f"包裹已打包出库，等待{carrier}揽收（商家仓）"),
        (max(shipped - 1, 0), "09:30", f"【{carrier}】已揽收，快递员：李师傅 138****6621"),
        (max(shipped - 1, 0), "21:05", "快件到达【广州转运中心】"),
    ]
    if signed is not None:
        traces.append((signed, "10:20", "快件正在派送中，预计今日送达"))
        traces.append((signed, "15:40", "已签收，签收人：本人。感谢使用我们的服务"))
    else:
        traces.append((0, "08:05", "快件正在派送中，快递员：李师傅 138****6621，预计今日送达"))
    traces.sort(key=lambda t: t[0], reverse=True)
    return [{"time": f"{_day(d)} {hm}", "text": text} for d, hm, text in traces]


def query_logistics(order_id: str | None = None) -> dict:
    """查询订单物流轨迹。"""
    oid = (order_id or "").strip().upper()
    if not oid:
        return {"error": "missing_param", "message": "请提供要查询物流的订单号。"}
    order = ORDERS.get(oid)
    if not order:
        return {"error": "not_found", "message": f"没有查到订单 {oid}，请核对订单号。"}
    traces = _logistics_traces(order)
    if not traces:
        latest = "商家正在备货，预计 24 小时内发出，暂无物流轨迹。"
        return {
            "order_id": oid,
            "status": order["status"],
            "carrier": "",
            "tracking_no": "",
            "latest": latest,
            "traces": [],
            "summary": f"订单 {oid} 待发货：{latest}",
        }
    latest = traces[-1]["text"]
    return {
        "order_id": oid,
        "status": order["status"],
        "carrier": order.get("carrier", ""),
        "tracking_no": order.get("tracking_no", ""),
        "latest": latest,
        "traces": traces,
        "summary": f"{order.get('carrier', '')} {order.get('tracking_no', '')} | 最新：{latest}",
    }


def query_policy(topic: str = "") -> dict:
    """查询退换货 / 退款 / 运费 / 发票 / 价保等政策（支持一次询问多个主题）。"""
    # 口语同义词归一：用户说“保价/退钱”，政策库里叫“价保/退款”
    text = (topic or "").strip().replace("保价", "价保").replace("退钱", "退款")
    keys = [key for key in POLICIES if key in text]
    if len(keys) == 1:
        key = keys[0]
        policy = POLICIES[key]
        return {
            "topic": key,
            "title": policy["title"],
            "content": policy["content"],
            "matched": True,
            "summary": f"命中政策：{policy['title']}",
        }
    if len(keys) > 1:
        policies = [{"topic": k, "title": POLICIES[k]["title"], "content": POLICIES[k]["content"]} for k in keys]
        title = "、".join(p["title"] for p in policies)
        content = "\n\n".join(f"{p['title']}：{p['content']}" for p in policies)
        return {
            "topic": "、".join(keys),
            "title": title,
            "content": content,
            "policies": policies,
            "matched": True,
            "summary": f"命中政策：{title}",
        }
    return {
        "topic": "退换货",
        "title": "退换货政策总览",
        "content": _POLICY_OVERVIEW,
        "matched": False,
        "summary": "未指定主题，返回退换货政策总览",
    }


def check_after_sale_eligibility(order_id: str | None = None, reason: str = "") -> dict:
    """核验订单是否满足售后（退款/退货）条件。"""
    oid = (order_id or "").strip().upper()
    order = ORDERS.get(oid) if oid else None
    if not order:
        return {
            "eligible": False,
            "order_id": oid,
            "rule": "order_not_found",
            "reason": "未找到对应订单，无法核验售后资格",
            "summary": "未找到订单，无法核验",
        }
    if order["custom"]:
        return {
            "eligible": False,
            "order_id": oid,
            "rule": "定制商品",
            "reason": "定制类商品不支持七天无理由退货",
            "summary": "不符合条件：定制类商品不支持七天无理由退货",
        }
    status = order["status"]
    if status == "待发货":
        result = ("未发货直退", "订单尚未发货，可直接申请退款，无需退回商品", True)
    elif status == "已发货":
        result = ("已发货", "订单已发货，可申请退款，需拒收或在签收后按退货流程寄回", True)
    else:
        days = order.get("signed_days_ago")
        if days is not None and days <= 7:
            result = ("七天无理由", f"签收后 {days} 天，在 7 天无理由退货期内", True)
        else:
            result = ("已超期", f"已签收 {days} 天，超过 7 天无理由退货期；如有质量问题请转人工处理", False)
    rule, reason_text, eligible = result
    return {
        "eligible": eligible,
        "order_id": oid,
        "rule": rule,
        "reason": reason_text,
        "summary": f"{'符合' if eligible else '不符合'}售后条件：{reason_text}",
    }


def _load_mock_db() -> dict:
    try:
        data = json.loads(config.MOCK_DB_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("refunds", [])
            data.setdefault("handoffs", [])
            return data
    except Exception:
        pass
    return {"refunds": [], "handoffs": []}


def _save_mock_db(db: dict) -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.MOCK_DB_FILE.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")


def apply_refund(order_id: str | None = None, reason: str = "") -> dict:
    """提交退款申请（写操作，SOP 中需用户确认后才会执行）。"""
    oid = (order_id or "").strip().upper()
    order = ORDERS.get(oid) if oid else None
    if not order:
        return {"success": False, "message": f"未找到订单 {oid or '（空）'}，无法提交退款申请。", "summary": "退款失败：订单不存在"}
    check = check_after_sale_eligibility(oid, reason)
    if not check["eligible"]:
        return {"success": False, "message": f"暂不满足退款条件：{check['reason']}", "summary": f"退款被拒绝：{check['reason']}"}
    db = _load_mock_db()
    refund_id = f"RF{date.today().strftime('%Y%m%d')}{len(db['refunds']) + 1:04d}"
    record = {
        "refund_id": refund_id,
        "order_id": oid,
        "amount": order["amount"],
        "reason": reason[:200],
        "status": "已提交",
        "created_at": date.today().isoformat(),
    }
    db["refunds"].append(record)
    _save_mock_db(db)
    return {
        "success": True,
        "refund_id": refund_id,
        "order_id": oid,
        "amount": order["amount"],
        "reason": record["reason"],
        "status": "已提交",
        "eta": "1-3 个工作日内原路退回",
        "message": "退款申请已提交",
        "summary": f"退款申请已提交：{refund_id}（¥{order['amount']:.2f}）",
    }


def handoff_to_human(reason: str = "") -> dict:
    """转接人工客服，生成工单。"""
    db = _load_mock_db()
    ticket_id = f"H{date.today().strftime('%m%d')}-{len(db['handoffs']) + 1:03d}"
    db["handoffs"].append({"ticket_id": ticket_id, "reason": reason[:300], "created_at": date.today().isoformat()})
    _save_mock_db(db)
    return {
        "ticket_id": ticket_id,
        "queue": "售后专线",
        "estimated_wait": "约 1 分钟",
        "reason": reason[:200],
        "message": "已为您转接人工客服",
        "summary": f"已转接人工客服，工单 {ticket_id}",
    }


# ---------------------------------------------------------------------------
# 工具注册表
# ---------------------------------------------------------------------------

@dataclass
class ToolParam:
    name: str
    type: str
    required: bool
    description: str


@dataclass
class ToolSpec:
    id: str
    name: str
    description: str
    params: list[ToolParam] = field(default_factory=list)
    handler: Callable[..., dict] = None  # type: ignore[assignment]
    write: bool = False
    # 这些参数“至少提供一个”即可（例如 query_order 的 order_id / phone 二选一）
    any_of: tuple[str, ...] = ()


BUILTIN_TOOLS: dict[str, ToolSpec] = {
    "query_order": ToolSpec(
        id="query_order",
        name="订单查询",
        description="按订单号或下单手机号（支持后四位）查询订单状态、商品与金额。",
        params=[
            ToolParam("order_id", "string", False, "订单号，例如 DD20261201001"),
            ToolParam("phone", "string", False, "下单手机号或手机后四位"),
        ],
        handler=query_order,
        any_of=("order_id", "phone"),
    ),
    "query_logistics": ToolSpec(
        id="query_logistics",
        name="物流查询",
        description="查询订单的承运商、运单号与最新物流轨迹。",
        params=[ToolParam("order_id", "string", True, "订单号")],
        handler=query_logistics,
    ),
    "query_policy": ToolSpec(
        id="query_policy",
        name="政策查询",
        description="查询退款、退货、换货、运费、发票、价保等售后政策。",
        params=[ToolParam("topic", "string", True, "政策主题，例如 退款 / 退货 / 运费 / 价保")],
        handler=query_policy,
    ),
    "check_after_sale_eligibility": ToolSpec(
        id="check_after_sale_eligibility",
        name="售后资格核验",
        description="核验订单是否满足七天无理由、未发货直退等售后条件。",
        params=[
            ToolParam("order_id", "string", True, "订单号"),
            ToolParam("reason", "string", False, "用户描述的售后原因"),
        ],
        handler=check_after_sale_eligibility,
    ),
    "apply_refund": ToolSpec(
        id="apply_refund",
        name="提交退款申请",
        description="为符合条件的订单提交退款申请（写操作，需用户明确确认）。",
        params=[
            ToolParam("order_id", "string", True, "订单号"),
            ToolParam("reason", "string", False, "退款原因"),
        ],
        handler=apply_refund,
        write=True,
    ),
    "handoff_to_human": ToolSpec(
        id="handoff_to_human",
        name="转人工客服",
        description="创建人工客服工单并转接售后专线。",
        params=[ToolParam("reason", "string", False, "转人工的原因或用户诉求摘要")],
        handler=handoff_to_human,
    ),
}


def call_tool(name: str, args: dict[str, Any] | None = None) -> dict:
    """调用内置工具，自动过滤未声明的参数。"""
    spec = BUILTIN_TOOLS.get(name)
    if spec is None:
        return {"error": "unknown_tool", "message": f"未知工具：{name}"}
    allowed = {p.name for p in spec.params}
    clean = {k: v for k, v in (args or {}).items() if k in allowed and v not in (None, "")}
    try:
        return spec.handler(**clean)
    except Exception as exc:  # pragma: no cover - 防御性兜底
        return {"error": "tool_error", "message": f"工具执行失败：{exc}"}


def tool_schema(spec: ToolSpec) -> dict:
    props = {p.name: {"type": p.type, "description": p.description} for p in spec.params}
    required = [p.name for p in spec.params if p.required]
    return {"type": "object", "properties": props, "required": required}


def list_builtin_tools() -> list[dict]:
    return [
        {
            "id": s.id,
            "name": s.name,
            "description": s.description,
            "write": s.write,
            "source": "builtin",
            "params": [
                {"name": p.name, "type": p.type, "required": p.required, "description": p.description}
                for p in s.params
            ],
        }
        for s in BUILTIN_TOOLS.values()
    ]


def summarize_result(result: Any) -> str:
    """给 Trace / 默认回复用的一句话摘要。"""
    if isinstance(result, dict):
        if result.get("error"):
            return f"失败：{result.get('message') or result['error']}"
        for key in ("summary", "message"):
            if result.get(key):
                return str(result[key])[:180]
        return json.dumps(result, ensure_ascii=False)[:150]
    return str(result)[:150]