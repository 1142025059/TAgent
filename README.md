# TAgent · 可评测的客服 Agent 工作台

TAgent 是一个**客服形态的 Agent 项目**：Python（FastAPI + LangGraph）后端 + 两个自包含前端页面（用户对话页、管理后台）。

它以《Agent 评测白皮书》第 02 篇「商家 AI 助手的评测与优化闭环实践」的口径为设计对齐对象：**每一轮对话都产出可取证的 Trace，并由确定性 Grader 自动给出任务完成、路径规划、工具与事实一致性、输出质量四类指标**。

> 为什么没有引入 deepagents：deepagents 的 max agency（自由规划 + todo 清单 + 虚拟文件系统 + 子代理）会把执行过程变成模型自由发挥，Trace 不可预期、Token 开销高，难以做「步骤覆盖 / 调用顺序 / 参数一致性」这类可取证评测。TAgent 改用 **LangGraph 显式 SOP 状态图**：业务分支、停止条件写进技能（Skill），解析/计算/筛选交给确定性代码与工具，模型只负责流程调度、条件理解与业务表达。

---

## 快速开始

环境要求：Windows + Python 3.11+（已在 Python 3.13 验证）。首次启动会自动创建 `.venv` 并安装依赖。

```powershell
cd C:\workwork\project\TAgent
.\start.ps1
# 若 PowerShell 提示禁止运行脚本：
#   powershell -ExecutionPolicy Bypass -File .\start.ps1
```

启动后：

| 入口 | 地址 |
| --- | --- |
| 用户对话页面 | http://127.0.0.1:8010/chat |
| 管理后台 | http://127.0.0.1:8010/admin |
| 接口文档（Swagger） | http://127.0.0.1:8010/docs |

手动启动（不走脚本）：

```powershell
cd C:\workwork\project\TAgent
.\.venv\Scripts\python.exe -m uvicorn tagent.api:app --host 127.0.0.1 --port 8010
```

端口可改：`.\start.ps1 -Port 8011`。数据默认落在 `var/`（已在 `.gitignore` 中忽略），首次启动自动写入 4 个内置技能、2 个 MCP 示例与演示订单数据。

---

## 两种运行模式

| 模式 | 触发条件 | 行为 |
| --- | --- | --- |
| **sop 演示模式（默认）** | 不配置任何 LLM Key | 规则路由（触发词打分 → 技能）→ 按技能配置的 SOP 步骤确定性执行（条件分支 `when`、写操作确认闸门）→ Jinja2 回复模板。**开箱即用，无需大模型** |
| **llm 在线模式** | 配置 `TAGENT_LLM_API_KEY`（或 `OPENAI_API_KEY`） | 技能路由外增加 LLM 兜底路由；命中技能后把 `allowed_tools` 交给 `ChatOpenAI.bind_tools` 做 ReAct 循环（最多 8 轮），**调用失败自动回退到 SOP 引擎**，保证服务可用 |

复制 `.env.example` 为 `.env` 并填写：

```dotenv
TAGENT_LLM_API_KEY=sk-xxxxxxxx
TAGENT_LLM_BASE_URL=https://api.openai.com/v1   # 任意 OpenAI 兼容网关
TAGENT_LLM_MODEL=gpt-4o-mini
```

---

## 架构

```
浏览器
 ├─ /chat  用户对话页（单文件 HTML，fetch + SSE 流式读取）
 └─ /admin 管理后台（单文件 HTML，hash 路由 5 个视图）
        │
        ▼
FastAPI（tagent/api.py）
 ├─ /api/chat（SSE）：session → run(事件流) → done
 ├─ /api/sessions、/api/traces、/api/skills、/api/mcp、/api/tools、/api/overview
 │
 ├─ runtime.py：LangGraph 状态图 + Trace 采集
 │     START → route ─┬→ sop_exec ⇄ sop_exec → respond → END
 │                    ├→ llm_model ⇄ llm_tools → respond → END
 │                    └→ respond（澄清 / 取消）
 │     RunRecorder 记录 events / tool_calls / latency_ms / ttft_ms / tokens / llm_rounds
 │
 ├─ grading.py：确定性 Grader（从 Trace 取证）+ 概览指标聚合
 ├─ mcp_manager.py：MCP 探测（stdio / streamable_http / sse，mcp 官方 SDK）
 ├─ demo_mcp_server.py：内置演示 MCP 服务（会员积分、优惠券）
 ├─ tools.py：6 个内置客服工具 + 演示订单数据
 ├─ seed.py：4 个内置技能 + 2 个 MCP 示例
 └─ store.py：JSON 文件持久化（var/）
```

目录结构：

```
TAgent/
├─ tagent/
│  ├─ api.py                FastAPI 接口层（页面 + API + SSE）
│  ├─ runtime.py            LangGraph 运行时、SOP 引擎、LLM 循环、Trace 采集
│  ├─ grading.py            确定性 Grader 与概览聚合
│  ├─ models.py             Pydantic 模型（Skill / MCP / Chat 等）
│  ├─ store.py              JSON 持久化（skills / mcp / sessions / traces）
│  ├─ seed.py               内置技能、回复模板、MCP 示例
│  ├─ tools.py              内置工具与演示数据
│  ├─ mcp_manager.py        MCP 连接测试（list_tools）
│  ├─ demo_mcp_server.py    演示 MCP 服务（stdio）
│  ├─ config.py             环境变量 / 数据目录 / LLM 配置
│  ├─ util.py               now_iso / new_id
│  └─ web/
│     ├─ chat.html          用户对话页面
│     └─ admin.html         管理后台
├─ tests/                   pytest 自动化测试（39 例）
├─ requirements.txt
├─ start.ps1                一键启动脚本（自动建 venv / 装依赖 / 起 uvicorn）
├─ .env.example
└─ .gitignore
```

---

## 两个前端页面

### 1. 用户对话页 `/chat`

- 左侧会话列表：新建对话、切换历史会话、hover 删除（带确认弹窗）、底部运行模式徽章与管理后台入口
- 欢迎态 4 个建议卡片：查订单物流 / 问售后政策 / 办理退款申请 / 转接人工
- 流式对话：`POST /api/chat` 的 SSE 事件实时渲染为「路由 → 工具调用 → 工具结果」进度步骤，最后输出 Markdown 回复
- 每条助手回复下方：命中技能胶囊、**执行过程**折叠区（路由原因、工具调用及参数/摘要、各评测检查项）、评测徽章（评测通过 / 评测未通过 / 待确认 / 未评测）、耗时
- **查看完整 Trace**：右侧抽屉展示耗时 / TTFT / LLM 轮次 / Token / 模式、路由、评测检查明细、执行时间线、原始 JSON

### 2. 管理后台 `/admin`

hash 路由 5 个视图：

| 视图 | 内容 |
| --- | --- |
| `#/overview` 概览 | 评测通过率、累计运行、平均耗时、平均 Token 四张统计卡；最近运行列表；评测维度进度条（任务完成 / 路径规划 / 工具与事实一致性 / 输出质量）；技能使用分布；快捷管理入口 |
| `#/skills` 技能 | 技能卡片网格（启停开关、编辑、删除）；右侧编辑抽屉：基础信息、触发词、可用工具、技能指令、**SOP 步骤编辑器**（标题 / 工具 / 条件 `when` / 结果变量 / 写操作确认闸门 / 增删步骤）、Jinja2 回复模板、Grader 配置（必需工具 / 禁止工具 / 最大工具调用 / 输出关键词） |
| `#/mcp` MCP 服务 | 服务卡片（传输方式徽章、启动命令或 URL、连接状态、已发现工具、最近测试时间/错误）；**测试连接**（真实拉起 stdio 进程或请求 HTTP/SSE 做 `initialize` + `list_tools`）；新增/编辑抽屉（stdio：命令、参数、环境变量；streamable_http / sse：URL、请求头；启停开关） |
| `#/tools` 工具库 | 6 个内置工具 + 已发现的 MCP 工具，展示参数、必填/可选、写操作徽章 |
| `#/traces` 运行记录 | 技能 / 结果筛选（通过、未通过、待确认、未评测）；点击任意行打开 Trace 详情抽屉（指标、路由、评测检查、工具调用、事件时间线、原始 JSON） |

两个页面均为**单文件自包含 HTML**（内联 CSS / JS、原生 JS、无外部 CDN、无构建步骤），由 FastAPI 直接托管。

---

## 评测口径与确定性 Grader

对齐白皮书 §2.2 的「业务关切 → 评测维度 → 关键指标」，本项目的确定性 Grader（`tagent/grading.py` 的 `grade_trace`）直接从 Trace 取证：

| 检查项 id | 维度 | 判定逻辑 |
| --- | --- | --- |
| `pending_confirmation` | 路径规划 | 停在写操作前的确认环节 → skip（本轮不评测，确认/取消后再统一评测） |
| `cancel_confirmation` | 路径规划 | 用户取消待确认的写操作 → 通过当且仅当没有执行 `apply_refund` |
| `required_steps` | 路径规划 | 必要工具是否都被调用（默认由 SOP 步骤推导，可由技能 Grader 配置覆盖） |
| `tool_order` | 路径规划 | 必要工具 ≥ 2 个时，实际调用序列是否按 SOP 顺序形成子序列 |
| `forbidden_tools` | 路径规划 | 技能配置的禁止工具是否被调用（配置非空时检查） |
| `tool_budget` | 路径规划 | 工具调用次数是否 ≤ 上限（默认 `max(len(required)+2, 4)`） |
| `unknown_tool` | 工具与事实一致性 | 是否调用了不存在的工具 |
| `param_consistency` | 工具与事实一致性 | 工具参数里的订单号是否来自用户输入、上一轮实体或**上游**工具结果（不含当前调用自己的返回） |
| `grounded_answer` | 工具与事实一致性 | 回复是否回显了工具返回的关键字段（status / title / ticket_id / refund_id / reason） |
| `output_complete` | 输出质量 | 回复长度 ≥ 8 且包含配置的断言关键词 |

- 综合判定：所有检查项无 `fail` 即 `passed = true`，`score = 通过项 /（通过项 + 失败项）`；未命中技能（澄清）时 `passed = null`，不计入通过率。
- 概览指标：**任务完成**（任务完成率 / 通过数 / 已评测数）、**路径规划**、**工具与事实一致性**、**输出质量**四维通过率，以及平均耗时、平均工具调用、平均 LLM 轮次、平均 Token；每条 Trace 还记录 `ttft_ms`、`latency_ms`、`llm_rounds`、`tokens`，对应「成本与时延」维度。
- 确认回合（用户回复「确认」）的 Trace 会恢复上一轮挂起的工具调用，评测看完整链路：`query_order → check_after_sale_eligibility → apply_refund`。

---

## 演示数据与内置技能

演示订单（`tagent/tools.py`，签收/发货天数按当天动态生成，保证「7 天无理由」始终可验证）：

| 订单号 | 状态 | 商品 | 说明 |
| --- | --- | --- | --- |
| DD20261201001 | 已发货 | 静音机械键盘 K87 ×1 ¥329 | 顺丰单号 SF1234567890123，可查完整物流轨迹 |
| DD20261201002 | 待发货 | 无线降噪耳机 Air3 ×1 ¥599 | 只返回备货状态，SOP 自动跳过物流查询步骤 |
| DD20261201003 | 已签收（2 天前） | 保温杯 500ml ×2 ¥158 | 符合售后条件，可走「申请 → 确认 → 提交退款」 |
| DD20261201004 | 已签收 | 定制刻字项链 ¥199 | 定制商品，不符合七天无理由 |
| DD20261201005 | 已签收（11 天前） | 人体工学椅 Pro ¥899 | 超过 7 天无理由期 |

内置技能（`tagent/seed.py`）：

| 技能 ID | 名称 | SOP 步骤 | 评测要点 |
| --- | --- | --- | --- |
| `order_logistics` | 📦 订单物流查询 | query_order → query_logistics（条件：非待发货） | 必需 query_order，禁止 apply_refund |
| `refund_policy` | 📋 售后政策咨询 | query_policy（支持一次问多个主题，如「退款 + 运费」） | 必需 query_policy |
| `after_sale_apply` | 💰 售后申请办理 | query_order → check_after_sale_eligibility → apply_refund（`confirm=true` 确认闸门） | 必需 query_order、check_after_sale_eligibility，顺序检查 |
| `handoff_human` | 🧑‍💼 转人工客服 | handoff_to_human | 必需 handoff_to_human |

写操作确认闸门：`after_sale_apply` 的 `apply_refund` 步骤 `confirm=true`，第一次到达时 Agent 停下来生成确认问题，会话进入 `pending`；用户回复「确认」才真正提交退款（生成 `RF...` 单号），回复「取消」则安全终止（显示「评测通过」）。

---

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` → `/chat`、`/admin` | 两个页面 |
| GET | `/api/health` | `{ok, mode, model, time, version}` |
| GET | `/api/overview` | 概览聚合：计数、指标、维度、技能分布、最近运行 |
| GET/POST | `/api/sessions` | 会话列表 / 新建会话 |
| GET/DELETE | `/api/sessions/{id}` | 会话详情（含消息与 trace 轻量信息）/ 删除 |
| POST | `/api/chat` | 对话 SSE：`event: session` / `event: run`（`seq,type,ts,elapsed_ms,data`，type ∈ route/step_start/tool_call/tool_result/step_skipped/confirm/llm/answer/error）/ `event: done` / `event: error` |
| GET/POST | `/api/skills` | 技能列表 / 新建（校验 allowed_tools、steps.tool、`when` 表达式可编译、ID 正则） |
| PUT/DELETE | `/api/skills/{id}` | 更新（version+1）/ 删除 |
| GET | `/api/tools` | `{builtin: [...], mcp: [...]}` |
| GET/POST | `/api/mcp` | MCP 服务列表 / 新建 |
| PUT/DELETE | `/api/mcp/{id}` | 更新（重置探测状态）/ 删除 |
| POST | `/api/mcp/{id}/test` | 探测 `list_tools`，更新 status / tools / last_checked / last_error |
| GET | `/api/traces?limit=` | 运行记录摘要列表 |
| GET | `/api/traces/{id}` | 完整 Trace |

---

## 测试

```powershell
cd C:\workwork\project\TAgent
.\.venv\Scripts\python.exe -m pytest
```

- `tests/conftest.py` 在导入 `tagent` 之前把 `TAGENT_DATA_DIR` 指向临时目录并清空 LLM 相关环境变量，保证测试不污染 `var/`、始终跑在 SOP 演示模式。
- 覆盖：健康检查 / 页面 / 概览（`test_api_basic.py`）；SSE 对话全流程、确认与取消、资格不符、转人工、澄清、会话生命周期（`test_chat_flow.py`）；技能与 MCP 的 CRUD、校验、真实 MCP 探测成功与失败路径、新建技能端到端生效（`test_management.py`）；确定性 Grader 的正反例（`test_grading.py`）。

---

## 环境变量

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `TAGENT_DATA_DIR` | 数据目录（skills / mcp / sessions / traces / mock_db） | `<项目根>/var` |
| `TAGENT_LLM_API_KEY` / `OPENAI_API_KEY` | 配置后进入 llm 在线模式 | 空（sop 演示模式） |
| `TAGENT_LLM_BASE_URL` / `OPENAI_BASE_URL` | OpenAI 兼容接口地址 | 空 |
| `TAGENT_LLM_MODEL` | 模型名 | `gpt-4o-mini` |
| `TAGENT_ENV_FILE` | `.env` 文件路径 | `<项目根>/.env` |
| `TAGENT_HOST` / `TAGENT_PORT` | `start.ps1` 监听地址与端口 | `127.0.0.1` / `8010` |

---

## 已知边界与后续扩展

- **MCP 工具目前用于「接入管理 + 连通性测试 + 工具发现」**：在管理后台测试连接后，工具会出现在 `#/tools` 工具库和 `/api/tools` 中；Agent 运行时仍只执行内置工具（`allowed_tools` 与 SOP 步骤校验限定在内置工具范围）。让 LLM 模式直接调用 MCP 工具（`mcp:{server}:{tool}` 动态转 function schema）是下一步扩展点。
- LLM 在线模式需要可用的 OpenAI 兼容接口，本仓库测试与默认体验均不依赖它。
- 数据落盘为 JSON 文件，适合单机演示与评测调试；并发写入有进程内锁保护，但未做多进程共享存储。