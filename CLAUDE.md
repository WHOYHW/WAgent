# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# WAgent · 校园智能体（湖南理工大学）

面向高校真实业务场景的 Agent 项目。后端 Python/FastAPI（`backend/`），前端 Vue 3 + Quasar（`frontend/`，进行中）。设计文档驱动开发：**每个功能切片先有实施设计文档（`docs/项目文档/`，编号顺延、当前至 22），落地后在 `README.md` §七勾选进度**。文档、commit message、代码注释均用中文。根目录 `main.py`（PyCharm 模板残留）与 `projects/`、`output/`（个人资料：简历/PPT）不属于产品代码。

## 常用命令

### 后端（一律在 `backend/` 目录下执行）

```bash
# 三道本地门禁（CI 同款，push 前必须全绿）
ruff check .
lint-imports
python -m pytest

# 单测单个文件 / 单条用例
python -m pytest tests/test_reminder_gate.py
python -m pytest tests/test_tools.py -k "renew"

# 评测黄金集（CI 门禁第 4 步；fake 档不触网不耗 token）
python -m eval.run_eval && python -m eval.score
# live 真机档（需 LLM_API_KEY，手动留档；自动跳过 fake_only 用例）
python -m eval.run_eval --live && python -m eval.score --mode live
# 有意的行为变更才允许更新基线，commit 说明须写明改动用例
python -m eval.score --update-baseline

# 启动后端（前端 dev proxy 指向 localhost:8000）
uvicorn app.main:app --reload

# 双方言测试矩阵（CI test-pg job 同款；本机需 PG 库 wagent_test）
TEST_DB=pg python -m pytest

# Alembic 迁移（连接串读 DB_URL_SYNC；dev 态 SQLite 由 lifespan 自动建表，生产走迁移）
alembic upgrade head
alembic downgrade -1
alembic revision -m "..."

# 知识库语料入库（K5：--dry-run 先验 / --fixture 零网络 / 正式档需 KB_ENABLED=true）
python -m app.kb.ingest --seed kb_seed/jwc_seed.yaml --dry-run
```

**pytest 必须在 `backend/` 下跑**：`pytest.ini`（asyncio 配置）在那里，换目录会收集到测试但 async 用例全部假失败。

### 前端（`frontend/` 目录下）

```bash
npm run dev          # vite dev server（/agent /dev /health 同源 proxy 到 localhost:8000）
npm run lint         # eslint src
npm run typecheck    # vue-tsc --noEmit
npm run test         # vitest run（单文件：npx vitest run src/utils/markdown.spec.ts）
npm run build        # vue-tsc --noEmit && vite build
npm run format:check # prettier --check src（format 为写入版）
```

前端有 **CI frontend job**（ci.yml：test / test-pg / ops / frontend 四 job）——npm ci + lint + typecheck + test 三件套机器强制，push 前仍建议本地先跑。

### 运维栈 / 压测

- `docker compose up -d`：dev/联调栈（Redis / Prometheus / Grafana / Alertmanager / PostgreSQL 16）。后端本体仍宿主机裸起，由 Prometheus 抓 `/metrics`。不是生产部署方案。
- 压测**不进 CI**（`.github/workflows/ci.yml` 是 test / test-pg / ops / frontend 四 job，无 perf job）。纪律：动 perf 敏感代码（编排/SSE/DB/会话）后按 `docs/15-阶段一-核心设计任务实施规范.md` §7.6 手动重跑，与 `docs/performance-baseline.md` 回归线对比。工具在 `perf/`（fake LLM 桩 + locust + 心跳抖动解析）。

### 环境

- Python 3.13；依赖唯一事实源是 `backend/requirements.txt`（根目录 requirements.txt 仅伞形引用；dev 依赖在 `backend/requirements-dev.txt`）。
- 配置经环境变量或 `backend/.env`（不入库）：`JWT_SECRET`、`LLM_API_BASE/KEY/MODEL`、`DB_URL`（默认 SQLite，PG 用 `postgresql+asyncpg://...`）、`CORS_ALLOW_ORIGINS`。
- 开发机是 Windows（zh-CN/GBK locale）——配置文件含非 ASCII 时注意编码坑（先例：`alembic.ini` 保持 ASCII-only）。
- 本地没有教务系统时，可用个人开发桩 `backend/dev_mock_edu.py`（未入库，非生产代码）：起 FastAPI mock（默认 8300 端口，数据 `mock_edu_data.json` 每请求重读、改完即生效），`.env` 配 `EDU_API_BASE_URL=http://127.0.0.1:8300`。

## 架构

### 分层（机器强制，`backend/pyproject.toml` 的 importlinter 三契约）

改完 import 必须跑 `lint-imports`（3 kept, 0 broken）：

1. **主链路分层单向**（layers）：`app.main`（唯一允许 import 一切）→ `devapi` → `mcp` → `llm` → `orchestrator` → `reminder` → `tools` → `kb` → `conversation` → `adapters` → guardrail/stale/degrade/logging_util → db/security/cache → orm/schemas/config/cache_redis/prompts → `obs`（最底层，不 import 任何 app 模块）。
2. **提醒引擎与编排层互不依赖**（independence）：`app.reminder` ⟂ `app.orchestrator`。
3. **kb 内核不感知编排/LLM 层**：`app.kb` 不得 import `app.orchestrator` / `app.llm`。

### 对话主链路

`POST /agent/chat`（SSE，`app/main.py`）→ `Orchestrator.run()`（`app/orchestrator/loop.py`，唯一合法入口）：会话准备（SessionStore 加载/压缩历史）→ 红线门（`guardrail.py`，确定性代码非 LLM 判断）→ Agent Loop（LLMClient Protocol → 工具路由 → 迭代熔断/写门禁）→ 六类 Event 流 → SSE 帧。测试经 FastAPI `dependency_overrides` 替换 `get_orchestrator`/`get_llm`，零 monkeypatch；LLM 用 `FakeLLM` 脚本桩，全测试零网络。

### 工具层（`app/tools/`）

6 个常驻工具（timetable/grade/loans/renew/reminder_subscribe/handoff）+ `kb_search` 门控注册（`kb_enabled=False` 时根本不进注册表）。每次 dispatch 落审计行（`audit_log`，黄金集的工具轨迹即读它）。唯一写操作是图书续借（`confirmed` 二次确认 + 幂等键）。

### 数据适配与降级（`app/adapters/`）

EduAdapter/LibAdapter 三级接入（开放接口 > 共建适配器 > 个人授权），tenacity 指数退避重试 → TTL 缓存（`cache.py`，可切 Redis）→ 陈旧降级 → 开发桩。降级文案模板在 `app/templates/degrade.yaml`，降级语义统一（`degrade.py` + `stale.py`）。**缺配置不阻止启动**，只 warn + 走降级路径。

### 提醒引擎（`app/reminder/`，独立于编排层）

进程内 asyncio 心跳（`engine.py`，默认 `REMINDER_ENABLED=false` 本地裸起不扫描）→ 求值器（课程/借阅快照）→ 候选生成纯函数（`candidates.py`）→ 四闸全序（静默门 → claim-first CAS 认领 → 日频控 → 聚合，`gate.py`）→ 渲染纯函数 → PushAdapter（企微 webhook 或开发桩）。`POST /agent/reminders/scan` 是心跳之外唯一手动触发通道。

### 知识库 RAG（`app/kb/`）

切块三策略纯函数 → `HybridRetriever`（**应用层 BM25 纯函数**（D6 裁决，SQLite/PG 一条代码路径，FTS5 已退役）+ 向量余弦 → RRF 融合 → 阈值门）→ `kb_search` 工具。入库 `python -m app.kb.ingest`（幂等，content_hash 判重）；handoff→FAQ 回流 `python -m app.kb.faq_export`（只导出，人工审核）。

### MCP 暴露（`app/mcp/`）

`MCP_ENABLED=true` 时挂 `/mcp`（Streamable HTTP；mount 不跑子应用 lifespan，session manager 在父 lifespan 内手动驱动——python-sdk#1367 坑）。identity 中间件按前缀强制 Bearer JWT → contextvar 注入；bridge 只直暴 `write=False 且 boundary=AI` 的读工具（期望集冻结断言 fail fast）；`campus_agent_chat` 工具整体包装 `Orchestrator.run()`——外部客户端获得完整护栏的唯一通道。

### 装配（`app/main.py`）

进程级单例（共享缓存/适配器/kb 检索器/LLM/推送/提醒引擎）在模块顶部构造，请求级资源（db 会话、Services、registry、SessionStore）经 FastAPI 依赖装配。可观测性：`obs/` 指标埋点 + `METRICS_ENABLED=true` 才挂 `/metrics`；Grafana 面板 / 告警规则版本化在 `ops/`（dashboard-as-code，改看板必须回填仓库）。

### 前端（`frontend/src/`，进行中）

Vue 3 + Quasar + Pinia + vue-router，TypeScript。三视图 Login/Chat/Reminders（`views/`）；`stores/auth.ts` 管 JWT 会话（API 层 401 统一 `handleAuthFailure` 清会话）、`stores/chat.ts` 消费 SSE 事件流并承载会话恢复；回复渲染走 `utils/markdown.ts`。三个读多个文件才能悟出的点：

- **SSE 用 fetch + ReadableStream 手工解析**（`api/sse.ts`）：浏览器 EventSource 只支持 GET，吃不下 `POST /agent/chat`。按 `\n\n` 切帧读 event:/data: 两行（容忍 `\r\n`），TextDecoder streaming 模式防中文多字节跨 chunk 切半；流开始后 HTTP 恒 200，一切失败以 error 帧表达，done/error 是终态。
- **dev 走 vite 同源 proxy 而非开 CORS**：后端 CORS 中间件只放行 POST/OPTIONS（`main.py`），跨域 GET（如 `/agent/reminders/stats`）会卡预检——proxy 同源转发后端零配置改动。
- **会话恢复是显式状态机而非一次 fetch**（`stores/chat.ts` `loadSession` + `api/sessions.ts` + 后端只读端点 `GET /agent/sessions`）：流中禁切、`restoring` in-flight 守卫（快速连点只放行首个 fetch）、fetch 失败保现场、expired 置 null 走**静默新建**——「静默新建」是贯穿 store/视图/后端过期语义的约定；登出侧由 `handleAuthFailure` 与路由守卫过期分支的 `chat.reset()` 收口（D8，防换学号串会话）。

vitest 跑 node 环境（配置在 `vite.config.ts` 的 `test` 段），spec 与源码同目录。

## 关键不变量（改动前必读）

1. **`student_id` 永不出现在请求体/查询参数/导出的工具 Schema 里**——一律由 JWT 经会话身份层注入（`security.py` 的 `get_current_student`），编排层再对 LLM 生成的工具参数做身份/授权/幂等字段剥离回填。这是根除越权的架构性约定。
2. **能力门控默认全关**：`kb_enabled` / `mcp_enabled` / `metrics_enabled` / `reminder_enabled` 默认 False——合并代码零行为变化，能力上线是运营决策（.env 显式开闸）。新能力照此模式。
3. **禁用导入**（ruff TID251，`pyproject.toml`）：`apscheduler`（心跳用进程内 asyncio，D1 裁决）、`requests`（HTTP 统一 httpx）。
4. **评测门禁**：红线用例零容忍 + `eval/baseline.json` 不回退，任一失败退出码非 0。
5. **确定性优先**：红线拦截、熔断、压缩触发、写确认放行全是确定性代码路径；业务逻辑尽量写成纯函数（candidates/render/stats/BM25 都是），单测零 IO。
6. **`--live` 真机档是显式 opt-in**：CI 与默认测试一律不触网、不烧 LLM 配额。

## 提交约定

- commit message：`feat:` / `fix:` / `refactor:` / `chore:` / `docs:` / `test:` 前缀 + 中文正文（改了什么、为什么）。
- 本地三道门禁 + 评测门禁全绿再 push；push 后用 `git ls-remote origin dev` 独立核对远程哈希判定成功。
- 新功能切片的工作流：先在 `docs/项目文档/` 写实施设计（编号顺延，含裁决 D# 与验收 AC-#），实现后 README §七 勾选并链接设计文档与关键文件。
