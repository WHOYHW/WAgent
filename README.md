# WAgent · 校园智能体（湖南理工大学）

> 面向高校真实业务场景的 Agent 项目。核心不是"做一个聊天机器人"，而是**把高校的业务流程拆开，判断哪些环节可以交给 AI、哪些必须由人兜底，并给出可工程化的实现方案**。

---

## 一、项目缘起

高校信息化建设二十年，沉淀了教务、图书馆、一卡通、学工、后勤等一批**彼此独立的业务系统**。对学生的直接体验是：

- 查课表要开教务系统、查借阅要开图书馆公众号、查成绩要等系统开放 —— **入口分散，重复登录**；
- 补考报名、选课开放、借阅逾期、成绩发布这些**有严格时间窗口的事**，通知躺在各自系统里没人看，错过就是真损失；
- 真正复杂的事（成绩复核、学籍异动、奖助学金评定）流程长、跨部门、必须线下签字盖章，学生**不知道找谁、要带什么材料、走到哪一步了**。

本项目要用 Agent 承接「高频、低风险、规则明确」的信息类与提醒类业务，把复杂业务的「前期准备」做掉，**把最终决策与签章留给人和制度**。

## 二、目录结构

```
WAgent/
├── docs/                     设计文档集（docs/ 11 篇 + docs/项目文档/ 任务设计 18 篇，含 Mermaid 流程图）
│   ├── README.md             文档索引与阅读路径
│   ├── 00-行业总览-校园业务全景与AI落地地图.md
│   ├── 01-业务域-教务与学工.md
│   ├── 02-业务域-图书与资源服务.md
│   ├── 03-业务域-后勤生活与迎新离校.md
│   ├── 10-阶段一-校园助手Agent设计.md          ← 阶段一主文档
│   ├── 11-阶段一-AI可执行与人工兜底边界矩阵.md
│   ├── 12-阶段一-技术架构与数据契约.md
│   ├── 13-阶段一-风控合规与评测上线.md
│   ├── 14-技术选型-Agent平台后端框架对比.md
│   ├── 15-技术选型-FastAPI权限模型与SpringSecurity对应.md
│   └── 15-阶段一-核心设计任务实施规范.md
├── backend/                  阶段一后端实现（Python / FastAPI 方向）
│   └── app/
│       ├── config.py         全局配置（环境变量优先）
│       ├── cache.py          进程内 TTL 缓存（缓存与降级策略第一道）
│       ├── db.py             SQLite：审计日志 + 转人工工单
│       ├── models.py         工具契约数据模型
│       ├── security.py       会话身份层（student_id 由 JWT 注入）
│       ├── logging_util.py   会话级 trace + 脱敏审计
│       ├── edu_adapter.py    教务数据适配器（三级接入优先级）
│       └── tools/timetable.py  timetable_query 工具
└── main.py
```

## 三、设计主线

整套设计贯穿一条线：**还原真实流程 → 逐环节打标 → 识别可闭合链路 → 设计 Agent → 定义度量与红线**。

1. **业务域拆分** —— 按「服务方 + 学生生命周期」拆成 7 个域（教务教学 / 学工思政 / 图书情报 / 财务缴费 / 后勤生活 / 就业创业 / 一网通办），用「信息确定性 × 后果可逆性」二维模型评估各域 AI 适配度。
2. **三级边界标注** —— 每个环节必须标注 `AI`（可自动）/ `AI+H`（AI 准备 + 人工确认）/ `H`（禁止 AI 介入），**不允许存在说不清谁负责的灰色环节**。
3. **链路选型** —— 阶段一选取「学业信息与提醒链路」，理由是它建的五项基建（身份接入、数据适配、消息通道、提醒引擎、转人工协议）在后续阶段全部复用。
4. **度量与红线** —— 6 条红线（不做终局结论、不做不可逆写、不加工敏感数据、不代表达诉求、生命优先、不确定即转人工）落地为可热更新的规则配置。

## 四、四条设计约定

1. **只读优先。** 阶段一除「图书续借」外不引入任何写操作。凡涉及学籍、成绩、毕业结论的动作，Agent 一律不落库、不裁定。
2. **权威性可追溯。** 所有查询结果强制携带「数据来源系统 + 数据同步时间」，与源系统冲突时以源系统为准，Agent 不做二次推断。
3. **`student_id` 由会话身份层注入**，不作为模型可填参数 —— 从架构上根除「提示词注入导致越权查他人数据」。
4. **不做未授权抓取。** 数据接入优先级为：学校开放接口 / 数据中台只读视图 > 与信息中心共建适配器 > 学生本人授权后的个人数据接口。**不采用绕过统一身份认证的爬取方案。**

## 五、阅读入口

**建议从 [`docs/README.md`](./docs/README.md) 开始**，那里有完整的文档地图与阅读路径。

只想看结论的话：读 `00` 的第 3、5 节，再读 `10` 的第 3、4 节。

## 六、开发环境

```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

配置通过环境变量或 `backend/.env` 注入（该文件不入库）：

| 变量 | 说明 |
|---|---|
| `JWT_SECRET` | 会话令牌密钥，生产环境必须替换默认值 |
| `EDU_API_BASE_URL` / `EDU_API_TOKEN` | 教务开放接口地址与凭证，留空则走降级适配器 |
| `LLM_API_KEY` | 大模型调用凭证 |
| `DB_URL` | 默认 `sqlite:///backend/campus_agent.db` |

## 七、当前进度

- [x] 设计文档集：行业总览、业务域流程拆解、阶段一完整设计、边界矩阵、技术架构、风控评测、技术选型
- [x] 后端骨架：配置 / 缓存 / 存储 / 安全 / 适配器 / `timetable_query` 工具
- [x] 后端工具补全：`grade_query`、`borrow_query`、续借写操作（[`backend/app/tools/`](./backend/app/tools/) 6 工具齐备）
- [x] 会话存储层：`SessionStore` + `conversation_session` / `message` 两张表 + 历史压缩（任务设计文档 [`docs/项目文档/01-会话存储层设计.md`](./docs/项目文档/01-会话存储层设计.md)）
- [x] 提醒引擎（调度、静默期、去重聚合、日频上限、降级链；真实通道重推编排属后续阶段，09 §1.3 已声明阶段一只落表结构与状态机设计，`claimed_at`/`is_degraded`/终态集齐备）
  - [x] 总体设计与三决策点裁决：D1 进程内 asyncio 心跳（否决 APScheduler）/ D2 静默期跳过标 skipped_quiet（`:quiet` 命名空间，次晨窗口自然重放）/ D3 唯一约束 claim-first + CAS 认领（否决分布式锁）（任务设计文档 [`docs/项目文档/09-提醒引擎设计.md`](./docs/项目文档/09-提醒引擎设计.md)）
  - [x] R1 到期生成（纯函数）：`(订阅, 数据源快照, now) → 候选`——明天课表（节次锚定）+ 借阅 N 天内到期（按日聚合）、dedup_key 规则（判别位 + `:quiet` 命名空间）、日频计数；零 IO/零调度/零推送，30 项单测（[candidates.py](./backend/app/reminder/candidates.py)｜[test_reminder_candidates.py](./backend/tests/test_reminder_candidates.py)）
  - [x] R2 推送通道适配器：`PushAdapter` Protocol（send → `PushReceipt` 回执）+ 开发桩（degraded 回执，不冒充真实触达）/ 企微 webhook（errcode 语义）+ 配置门控工厂；完全对齐 edu/lib 模式（DI、`PushNotConfiguredError` 惰性校验、aclose 幂等），写路径不重试，降级回执直接映射 `dispatch.status`；15 项单测全桩零网络（[push.py](./backend/app/adapters/push.py)｜[test_push_adapter.py](./backend/tests/test_push_adapter.py)）
  - [x] R3 心跳 + 求值 + 调试面：`ReminderEngine`（start/stop 幂等、±10% 抖动、scan_once 两层异常捕获永不抛出）→ 双求值器接线（新鲜度裁决 stale/unavailable 零候选、CAMPUS_TZ 固定 +8、快照日按订阅 timing 最大提前量）→ `POST /agent/reminders/scan` 手动触发（ScanStats 透传）（实施设计 [`docs/项目文档/10-提醒引擎R3a-心跳骨架与接线设计.md`](./docs/项目文档/10-提醒引擎R3a-心跳骨架与接线设计.md)｜[11-求值器接线](./docs/项目文档/11-提醒引擎R3b-求值器接线设计.md)｜[12-手动触发调试面](./docs/项目文档/12-提醒引擎R3c-手动触发调试面设计.md)；[engine.py](./backend/app/reminder/engine.py)｜[evaluator.py](./backend/app/reminder/evaluator.py)）
  - [x] R4 渲染 + 四闸 + 下发闭环：渲染纯函数（借阅聚合/课程文案，`is_changed` 高亮【调停课】）→ 静默门（`CAMPUS_TZ` 跨午夜，P0 穿透）→ claim（INSERT + SAVEPOINT，IntegrityError 先 CAS 认领自愈再让路）→ 频控（`daily_dispatch_count` 纯函数零第二份逻辑，P0 不计数）→ 聚合（非 P0 合并【提醒汇总】）→ 推送 → 终态单语句回写（实施设计 [`docs/项目文档/13-提醒引擎R4a-渲染纯函数设计.md`](./docs/项目文档/13-提醒引擎R4a-渲染纯函数设计.md)｜[14-四闸全序与下发闭环](./docs/项目文档/14-提醒引擎R4b-四闸全序与下发闭环设计.md)；[render.py](./backend/app/reminder/render.py)｜[gate.py](./backend/app/reminder/gate.py)）
  - [x] R5 效果回流：契约层（`ReminderFeedbackAction` 单向状态机词表 + 无 `student_id` 请求体，L4）→ `POST /agent/reminders/feedback`（学生 JWT + 行归属校验 404；重复/乱序幂等 no-op + 200，否决 409）→ 统计口径（`loss_avoidance_stats` 纯函数：分母 = sent 且非重发行；`GET /agent/reminders/stats` 调试面，G6/AC-12 可演示）→ 4 组 12 项测试（归属/open 幂等/状态机/口径闭环）（实施设计 [`docs/项目文档/15-提醒引擎R5-效果回流设计.md`](./docs/项目文档/15-提醒引擎R5-效果回流设计.md)；[feedback.py](./backend/app/reminder/feedback.py)｜[stats.py](./backend/app/reminder/stats.py)｜[test_api_reminder_feedback.py](./backend/tests/test_api_reminder_feedback.py)）
- [x] 编排层与 SSE 流式对话接口
  - [x] 编排核心 `Orchestrator`：对话循环（会话准备/红线拦截/历史压缩/工具路由/迭代熔断/写门禁）+ 事件流与 `LLMClient` 协议（任务设计文档 [`docs/项目文档/03-编排核心Orchestrator设计.md`](./docs/项目文档/03-编排核心Orchestrator设计.md)）
  - [x] LLM 适配器 `ArkLLMClient`：火山方舟（豆包）OpenAI 兼容流式接入、tool_calls 分片聚合、thinking 三态可配（默认不发厂商私有参数，任何兼容端点零改动切换）、`--live` 真机联调（任务设计文档 [`docs/项目文档/05-LLM适配器设计.md`](./docs/项目文档/05-LLM适配器设计.md)）
  - [x] SSE 端点 `POST /agent/chat`：六类事件 → SSE 帧流式对话接口、依赖注入装配（`get_llm`/`get_orchestrator`）、断线清理、配置门控 CORS、首个 API 级测试基建（httpx ASGITransport），真机联调打字机效果确认（任务设计文档 [`docs/项目文档/07-SSE端点设计.md`](./docs/项目文档/07-SSE端点设计.md)）
- [x] 工程化基线：lint（ruff，含 TID251 禁用清单）+ 分层导入契约（import-linter 两契约，AC-16b 负向验证通过）+ CI（GitHub Actions）——238 项测试、09 D1 裁决与 12 分层架构由机器强制（任务设计 [`docs/项目文档/16-工程化基线设计.md`](./docs/项目文档/16-工程化基线设计.md)，AC-16a/b 本地达成；AC-16c Actions 首跑 / AC-16d 分支保护待 push 后在仓库设置验证）
- [x] 评测黄金集与端到端联调：20 条起步用例（Pydantic 建模 + 受控词表校验）→ run_eval 两档运行器（fake 脚本档 CI 可跑 / --live 真机档手动留档）→ score 评分器（D3 红线零容忍 + baseline 不回退门禁 + 退出码 0/1/2），CI 在 pytest 后追加评测门禁；fake 档 20/20，live 档首跑 16/20（4 条失败定性为用例/桩错配并修正：桩补真实在借、quiet-hours 期望改如实能力边界、2 条标 fake_only），AC-17c 实弹演习通过（任务设计 [`docs/项目文档/17-评测黄金集设计.md`](./docs/项目文档/17-评测黄金集设计.md)；[cases.py](./backend/eval/cases.py)｜[run_eval.py](./backend/eval/run_eval.py)｜[score.py](./backend/eval/score.py)）
- [x] 加固与重构收尾（P3）：会话身份层专属测试 8 项（无令牌/篡改/过期/伪造身份/越权访问，全走 httpx ASGITransport 模式）+ `ToolSpec.parameters` 导出层剥离 `student_id`（约定③ 补齐：模型在导出 Schema 中看不到该参数，与编排层覆盖回填互为兜底）+ `orchestrator.py` 拆包（857 行 → `app/orchestrator/` 包 events / guardrail_assets / summarize / loop 四模块，`__init__.py` 重导出保持公共 API 不变）+ 文档收尾（15 §7 工程化约定、docs 索引补 16/17）；日常门禁命令速查见 [`docs/15-阶段一-核心设计任务实施规范.md` §7](./docs/15-阶段一-核心设计任务实施规范.md)
- [x] 知识库检索（RAG，实施设计 [`docs/项目文档/18-知识库检索RAG设计.md`](./docs/项目文档/18-知识库检索RAG设计.md)）
  - [x] K1 数据契约与切块：三策略纯函数（条款/标题/FAQ + 行感知滑窗回退，≤500 字不丢正文）+ `KbChunk` 表 + Alembic 0005（FTS5-trigram 虚表 + 三触发器）
  - [x] K2 检索内核：`EmbeddingClient` 协议 + `FakeEmbedder` 确定性桩 + `HybridRetriever`（FTS5-trigram + numpy 余弦 → RRF → 阈值门，四态模式，同查询必同结果）
  - [x] K4 `kb_search` 工具接入：registry 门控注册（kb_enabled=False 不进工具表）+ C4 降级链 + 提示词 v2（PROMPT_VERSION 2026-11-08.1）+ 黄金集 kb 类 4 条（fake 档 24/24）
  - [x] K5 入库管线 CLI：`python -m app.kb.ingest`（--seed/--dry-run/--fixture，博达正文提取 + 单事务落库 + 幂等铁证 AC-18e）+ 首批种子 15 篇（真机落库待方舟 embedding 接入点开通后执行，见 18 验收状态）
  - [x] K6 收尾：handoff→FAQ 只读导出回流线 `python -m app.kb.faq_export`（聚类纯函数 LLM 零参与，人审核兜底，[文档 11 §4.4](./docs/11-阶段一-AI可执行与人工兜底边界矩阵.md)）+ live 评测 v1/v2 提示词分数对比留档（[live-2026-11-09.json](./backend/eval/results/live-2026-11-09.json)，18/19）
- [x] MCP 服务暴露（实施设计 [`docs/项目文档/19-MCP服务暴露设计.md`](./docs/项目文档/19-MCP服务暴露设计.md)）
  - [x] M1 设计先行：D1~D4 裁决（身份传输层 JWT 注入 / 只直暴 write=False 且 boundary=AI 读工具 / Streamable HTTP 挂现有 FastAPI + stdio 演示双入口 / `mcp_enabled=False` 门控）+ 附录 A 暴露词表与排除理由
  - [x] M2 桥接与挂载：`app/mcp/`（identity 中间件按 /mcp 前缀强制 Bearer JWT + contextvar 注入、bridge 属性过滤 + 期望集冻结断言 fail fast、每调用独立 db 会话经 registry.dispatch 统一审计 channel="mcp"）；HTTP 档 mount /mcp + 父 lifespan 内驱动 session manager（python-sdk#1367 坑）、stdio 入口 `python -m app.mcp` 双门控（MCP_DEMO_STUDENT_ID，dev-only，channel="mcp-stdio"）
  - [x] M2 chat 通道：`campus_agent_chat` 整体包装 `Orchestrator.run()`（事件流收口为 `{session_id, reply, blocked}`）——外部客户端获得完整护栏（红线 F2 / 写门禁 F4b / 熔断 F5）的唯一通道，写工具永不直暴；`app.mcp` 进 import-linter layers（main 之下、orchestrator 之上）
- [x] 可观测性与运维栈（工程闭环，实施设计 [`docs/项目文档/20-可观测性工程闭环设计.md`](./docs/项目文档/20-可观测性工程闭环设计.md)）
  - [x] M1 设计先行：D1~D5 裁决（Prometheus 拉模式 /metrics 门控 / OTel 阶段二缓行仅留端点占位 / locust 负载评测 dev-only / compose 三服务运维栈）+ 依赖钉版（prometheus-client 运行时 / locust dev）+ compose 扩三服务（prometheus / grafana / postgres:16，配置挂载 `ops/`）+ config 四字段（metrics_enabled / otlp_endpoint / db_pool_size / db_max_overflow）
  - [x] O1 指标模块 + /metrics 门控端点 + 埋点接线（编排层与 registry.dispatch 收口；`app.obs` 底层包，词表见文档 20 §3.1 v1.1）
  - [x] O2 面板与告警：Grafana dashboard-as-code（provisioning JSON 六面板版本化）+ 告警词表五条（红线突增 / llm_unavailable 比例 / 单工具降级 / kb 零命中率 / 首字 P99 超 8s SLO，见文档 20 §3.4 v1.2）+ promtool 确定性单测进 CI（ops job）+ Alertmanager → 企微应用消息（wechat_configs 真送达；v1.5 D7 修订：上游无 wecom_configs、群机器人 webhook 形态原生发不了，真实三件套在本地覆盖文件 `alertmanager.local.yml` 不入库）
  - [x] O3 负载评测与性能基线：`perf/`（fake LLM 流式桩 + locust 两场景 + MCP 独立 asyncio 脚本 + 心跳抖动解析）——首跑校准 50 并发 5 分钟 **19,962 请求 0 失败 / 查询轮首字 P99 1.9s / 整轮 P99 2.2s / 心跳 279 tick 连续无饿死（负载期 scan 膨胀 +75% 根因 SQLite 争用）**，回归线固化 [`docs/performance-baseline.md`](./docs/performance-baseline.md)，压测不进 CI（15 §7.6 手动重跑纪律）
  - [x] O4 连接池消费 + postgres:16 生产对齐验证：kb 全文检索改**应用层 BM25 纯函数**（D6：FTS5 全套 SQLite 专有物退役，检索内核 SQLite/PG 一条代码路径，统一语料键 `(MAX(corpus_version), MAX(id), COUNT(*))`）+ 0006 清理迁移 + `make_engine` 池参数透传（pool_pre_ping 断连自愈）+ `TEST_DB=pg` 双方言测试矩阵（CI test-pg job）——**黄金集 24/24 跑 PG 零回退、混沌重启 PG 验证 5xx=0 + 降级链触发、心跳负载 P99 漂移 +75.3% → +45.7%**（`performance-baseline.md` §七）
- [x] 前端 Web 测试端（实施设计 [`docs/项目文档/21-前端设计.md`](./docs/项目文档/21-前端设计.md)，骨架见 52ad467）
  - [x] O1~O4 全局基建与三视图：Vue3 + Quasar（dark auto + 设计令牌双主题）｜Login（dev 签发）/ Chat（SSE 流式 + 过程事件行 + markdown 渲染）/ Reminders（订阅 + 下发记录 + 效果统计）——八裁决 D1~D8（会话状态收口 Pinia store 否决 keep-alive、SSE fetch 手工解析判别联合、markdown 零依赖先转义后拼装、图标全 SVG 化删字体请求、token 50ms 节流 + 回合级缓存、IME Enter 过滤 / 401 收口 / 双超时 / 过期守卫安全投影四件套）
  - [x] O5 工程化收口：eslint9 flat + prettier + vue-tsc 三件套 32 项测试全绿 + **CI frontend job（npm ci + lint + typecheck + test）**——前端零机器强制时代结束；AC-21a~f 全达成
- [x] 前端会话恢复（实施设计 [`docs/项目文档/22-前端会话恢复设计.md`](./docs/项目文档/22-前端会话恢复设计.md)，含 D1~D8 八裁决与 AC-22a~f 六验收）
  - [x] 后端只读端点：`GET /agent/sessions`（相关标量子查询单 SQL 派生 preview/message_count）+ `GET /agent/sessions/{id}/messages`（RestoredMessage 只回放 user/assistant，compressed 会话级布尔）——归属入查询作用域、反枚举 404、零 touch 零续期、显示口径过期修正
  - [x] 前端恢复链路：chat store `loadSession` 状态机（流中禁切 / fetch 失败保现场 / expired 置 null 走静默新建）+ ChatView 历史会话面板 + D8 登出收口（handleAuthFailure 与守卫过期分支补 `chat.reset()`）
- [x] 上下文工程（实施设计 [`docs/项目文档/23-上下文工程设计.md`](./docs/项目文档/23-上下文工程设计.md)，含 D1~D5 五裁决与 AC-23a~f 六验收，§1.2/1.3 演进见修订记录 v1.1）
  - [x] 历史工具结果压缩：度量 + 预算制压缩纯函数（[context.py](./backend/app/orchestrator/context.py)：`measure_messages` / `compact_tool_content`——历史轮次 tool 行超预算时重写为 archived 骨架（result_id/count/meta 逐字段保留 + preview 前 1~2 条逐级收缩）；kb_search 豁免；失败文案不压）；`orchestrator_tool_result_mode`（full\|compact）默认 full 零行为变化；压缩只作用于 LLM 组装视图，存储/审计/写门禁查证不动（D3）；`trim_orphan_tool_messages` 孤立 tool 消息协议守卫（尾部窗口不看角色导致的潜在 400，测试确认复现后修复）
  - [x] token 账本：`LLMChunk.usage` 协议加法（D4）+ adapter usage 尾块并入终块 + `turn_complete` 审计 usage 累计（未计量不冒充 0）+ eval `token_ledger`（组装尺寸按角色分桶 / usage 累计 / tool_calls 路由汇总；score 缺账本判格式错误）——live 对照留档 [live-2026-12-14.json](./backend/eval/results/live-2026-12-14.json)（A/B 结论含 qwen-flash 路由漂移说明，见文档 23 修订记录 v1.0）

---

*阶段一交付 ｜ 文档版本 v1.4（2026-11-12）*
