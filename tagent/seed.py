"""内置种子数据：4 个客服技能（SOP / 回复模板 / 评测配置）+ 2 个 MCP 示例。"""

from __future__ import annotations

ORDER_LOGISTICS_TEMPLATE = """{% if not order or order.error %}抱歉，没能帮您查到订单：{{ (order or {}).get('message', '请提供订单号（例如 DD20261201001）。') }}

请把订单号发给我，我再帮您查一下。{% else %}**订单 {{ order.id }}** 当前状态：**{{ order.status }}**

- 商品：{{ order.item }} × {{ order.qty }}
- 实付：¥{{ order.amount }}
{% if logistics and not logistics.error %}- 物流：{{ logistics.carrier }} {{ logistics.tracking_no }}
- 最新进度：{{ logistics.latest }}
- 物流轨迹：
{% for t in logistics.traces %}{{ loop.index }}. {{ t.time }} {{ t.text }}
{% endfor %}{% elif order.status == '待发货' %}- 物流：商家正在备货，预计 24 小时内发出，暂无物流轨迹。{% endif %}

还需要我帮您做些什么吗？{% endif %}"""

REFUND_POLICY_TEMPLATE = """**{{ policy.title }}**

{{ policy.content }}

如果您需要办理退货或退款，把订单号发给我，我可以帮您核验是否符合条件并提交申请。"""

AFTER_SALE_TEMPLATE = """{% if not order or order.error %}{{ (order or {}).get('message', '请提供订单号（例如 DD20261201001），我来帮您核验是否可以退款。') }}{% elif refund and refund.success %}已为您提交**退款申请** ✅

- 退款单号：{{ refund.refund_id }}
- 订单号：{{ refund.order_id }}
- 退款金额：¥{{ refund.amount }}
- 到账时间：{{ refund.eta }}

退款进度可以随时找我查询。{% elif refund and not refund.success %}退款申请未能提交：{{ refund.message }}{% elif eligibility and not eligibility.eligible %}很抱歉，这个订单暂时不支持自助退款：{{ eligibility.reason }}。
如果对结果有疑问，可以回复「转人工」，由人工客服为您进一步处理。{% else %}订单 **{{ order.id }}**（{{ order.item }}，¥{{ order.amount }}）已核验：{{ eligibility.reason if eligibility else '待核验' }}。{% endif %}"""

HANDOFF_TEMPLATE = """已为您转接**人工客服** 🧑‍💼

- 工单号：{{ handoff.ticket_id }}
- 接入队列：{{ handoff.queue }}
- 预计等待：{{ handoff.estimated_wait }}

人工客服接入前，您可以继续补充问题描述，我会记录在本次工单中。"""


def seed_skills() -> list[dict]:
    return [
        {
            "id": "order_logistics",
            "name": "订单物流查询",
            "description": "查询订单状态、商品金额与物流轨迹；支持按订单号查询，未发货订单只回报备货状态。",
            "category": "订单服务",
            "icon": "📦",
            "enabled": True,
            "version": 1,
            "triggers": ["物流", "到哪", "快递", "发货", "派送", "签收", "订单", "运单", "包裹", "查单", "配送", "单号", "到哪儿", "到哪了", "什么时候到", "啥时候到", "几天到", "什么时候能到", "啥时候能到", "多久到", "多久能到", "几天能到", "什么时候发货", "啥时候发货", "发货了吗", "我的货", "货到", "寄到", "送到"],
            "allowed_tools": ["query_order", "query_logistics"],
            "instructions": "先调用 query_order 查询订单；订单已发货或已签收时再调用 query_logistics 查询物流轨迹。回复必须引用工具返回的真实状态与轨迹，不得编造。未提供订单号时先向用户索要。",
            "steps": [
                {"id": "query_order", "title": "查询订单", "tool": "query_order", "args": {}, "when": None, "save_as": "order", "confirm": False},
                {
                    "id": "query_logistics",
                    "title": "查询物流轨迹",
                    "tool": "query_logistics",
                    "args": {"order_id": "$order.id"},
                    "when": "order and not order.get('error') and order.get('status') != '待发货'",
                    "save_as": "logistics",
                    "confirm": False,
                },
            ],
            "reply_template": ORDER_LOGISTICS_TEMPLATE,
            "grader": {"required_tools": ["query_order"], "forbidden_tools": ["apply_refund"], "max_tool_calls": 4, "output_contains": []},
            "created_at": None,
            "updated_at": None,
        },
        {
            "id": "refund_policy",
            "name": "售后政策咨询",
            "description": "解答退款、退货、换货、运费、发票、价保等售后政策。",
            "category": "政策咨询",
            "icon": "📋",
            "enabled": True,
            "version": 1,
            "triggers": ["退款政策", "退货政策", "换货政策", "退换货", "运费", "七天无理由", "无理由", "怎么退", "能退吗", "可以退吗", "可以退", "能不能退", "退款吗", "退吗", "退钱", "规则", "政策", "价保", "保价", "发票", "谁承担", "谁出", "运费险", "多久到账", "多久退", "到账", "换货", "退货"],
            "allowed_tools": ["query_policy"],
            "instructions": "根据用户问题调用 query_policy（支持一次传入多个主题，调用一次即可覆盖，不要重复调用），回复严格基于工具返回的政策原文，不做超出政策的承诺。",
            "steps": [
                {
                    "id": "query_policy",
                    "title": "查询政策知识库",
                    "tool": "query_policy",
                    "args": {"topic": "$topic"},
                    "when": None,
                    "save_as": "policy",
                    "confirm": False,
                }
            ],
            "reply_template": REFUND_POLICY_TEMPLATE,
            "grader": {"required_tools": ["query_policy"], "forbidden_tools": [], "max_tool_calls": 2, "output_contains": []},
            "created_at": None,
            "updated_at": None,
        },
        {
            "id": "after_sale_apply",
            "name": "售后申请办理",
            "description": "为订单办理退款/退货申请：先核验订单与售后资格，经用户确认后再提交退款申请（写操作）。",
            "category": "售后服务",
            "icon": "💰",
            "enabled": True,
            "version": 1,
            "triggers": ["申请退款", "申请退货", "申请售后", "我要退货", "我要退款", "我想退款", "我想退货", "想退货", "想退款", "办理退货", "办理退款", "退款申请", "退货申请", "退一下", "想退", "想退钱", "帮我退", "给我退", "退掉", "不想要", "要退款", "要退货", "申请退", "售后申请", "退个", "退了吧"],
            "allowed_tools": ["query_order", "check_after_sale_eligibility", "apply_refund"],
            "instructions": "先调用 query_order 查询订单，再调用 check_after_sale_eligibility 核验售后资格（reason 可留空或使用用户原话）；资格通过后必须直接调用 apply_refund 发起退款（调用后系统会自动向用户展示确认问题并等待确认，不要在文字里重复询问是否确认，也不要提前声称已提交）；资格不通过时说明原因并引导转人工。",
            "steps": [
                {"id": "query_order", "title": "查询订单", "tool": "query_order", "args": {}, "when": None, "save_as": "order", "confirm": False},
                {
                    "id": "check_eligibility",
                    "title": "核验售后资格",
                    "tool": "check_after_sale_eligibility",
                    "args": {"order_id": "$order.id", "reason": "$message"},
                    "when": "order and not order.get('error')",
                    "save_as": "eligibility",
                    "confirm": False,
                },
                {
                    "id": "apply_refund",
                    "title": "提交退款申请",
                    "tool": "apply_refund",
                    "args": {"order_id": "$order.id", "reason": "$message"},
                    "when": "eligibility and eligibility.get('eligible')",
                    "save_as": "refund",
                    "confirm": True,
                },
            ],
            "reply_template": AFTER_SALE_TEMPLATE,
            "grader": {"required_tools": ["query_order", "check_after_sale_eligibility"], "forbidden_tools": [], "max_tool_calls": 6, "output_contains": []},
            "created_at": None,
            "updated_at": None,
        },
        {
            "id": "handoff_human",
            "name": "转人工客服",
            "description": "用户要求转人工、投诉或问题超出 SOP 能力边界时，创建工单并转接售后专线。",
            "category": "人工服务",
            "icon": "🧑‍💼",
            "enabled": True,
            "version": 1,
            "triggers": ["转人工", "人工客服", "人工", "投诉", "真人", "找人工", "接人工", "人工服务", "找客服", "活人", "客服经理", "投诉建议"],
            "allowed_tools": ["handoff_to_human"],
            "instructions": "用户明确要求人工或问题超出能力边界时调用 handoff_to_human，并告知工单号、队列与预计等待时间。",
            "steps": [
                {
                    "id": "handoff",
                    "title": "创建人工工单",
                    "tool": "handoff_to_human",
                    "args": {"reason": "$message"},
                    "when": None,
                    "save_as": "handoff",
                    "confirm": False,
                }
            ],
            "reply_template": HANDOFF_TEMPLATE,
            "grader": {"required_tools": ["handoff_to_human"], "forbidden_tools": [], "max_tool_calls": 2, "output_contains": []},
            "created_at": None,
            "updated_at": None,
        },
    ]


def seed_mcp_servers() -> list[dict]:
    return [
        {
            "id": "demo-crm",
            "name": "会员中心 MCP（演示）",
            "description": "内置演示 MCP 服务（stdio）：查询会员积分、等级与可用优惠券。",
            "transport": "stdio",
            "command": "python",
            "args": ["-m", "tagent.demo_mcp_server"],
            "env": {},
            "url": "",
            "headers": {},
            "enabled": True,
            "status": "untested",
            "tools": [],
            "last_checked": None,
            "last_error": None,
        },
        {
            "id": "kb-example",
            "name": "内部知识库 MCP（示例）",
            "description": "示例：以 Streamable HTTP 接入团队内部知识库，默认关闭，可按需修改地址后测试连接。",
            "transport": "streamable_http",
            "command": "",
            "args": [],
            "env": {},
            "url": "http://127.0.0.1:9100/mcp",
            "headers": {},
            "enabled": False,
            "status": "untested",
            "tools": [],
            "last_checked": None,
            "last_error": None,
        },
    ]