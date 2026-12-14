"""上下文工程测试（文档 23 · AC-23a 纯函数 / AC-23b 默认零变化 / AC-23c 降级生效）。

LLM 一律 FakeLLM 桩（P2 依赖倒置），不触网络；工具走真 build_registry +
conftest 桩适配器（STALE 态用本文件的 StaleEduAdapter 注入 meta.is_stale）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.config import Settings
from app.conversation import SessionStore
from app.orchestrator import (
    Event,
    LLMChunk,
    Orchestrator,
    ToolCallRequest,
)
from app.orchestrator.context import (
    DEGRADE_EXEMPT_TOOLS,
    TOOL_RESULT_MODE_DEGRADE,
    TOOL_RESULT_MODE_FULL,
    degrade_tool_messages,
    normalize_tool_result_mode,
    result_digest,
)
from app.orm import AuditLog
from app.orm import Message as MessageORM
from app.schemas.conversation import Message
from app.schemas.meta import AdapterResponse, DegradeStatus, ToolSource
from app.schemas.timetable import TimetableItem
from app.tools import build_registry
from tests.conftest import make_services

STUDENT = "20230001"
SESSION = "sess_ctx"


# ---- 纯函数夹具 ----


def msg(
    role: str,
    content: str,
    *,
    tool_call_id: str | None = None,
    tool_calls: list[dict] | None = None,
    seq: int = 1,
) -> Message:
    return Message(
        role=role,  # type: ignore[arg-type]
        content=content,
        tool_call_id=tool_call_id,
        tool_calls=tool_calls,
        id=seq,
        session_id=SESSION,
        seq=seq,
        is_summary=role == "system",
        created_at=datetime.now(UTC),
    )


def assistant_with_calls(calls: list[tuple[str, str]], seq: int = 0) -> Message:
    """assistant 行：calls = [(call_id, tool_name)]（落库 dict 形状）。"""
    return msg(
        "assistant",
        "",
        tool_calls=[
            {"id": cid, "type": "function", "function": {"name": name, "arguments": "{}"}}
            for cid, name in calls
        ],
        seq=seq,
    )


META_STALE = {
    "is_stale": True,
    "degrade_status": "stale_cache",
    "synced_at": "2026-12-14T06:00:00Z",
    "source": "edu_system",
}


def tool_dump(count: int = 3) -> str:
    return json.dumps(
        {"meta": META_STALE, "items": list(range(count))}, ensure_ascii=False
    )


# ---- AC-23a：降级规则三条 + 配对映射 + 零 mutation ----


def test_degrade_keeps_meta_drops_payload():
    """规则 1：含 meta 的 tool 行 → meta 逐字段保留 + degraded 标记 + 明细消失。"""
    assistant = assistant_with_calls([("c1", "timetable_query")], seq=1)
    tool_row = msg("tool", tool_dump(3), tool_call_id="c1", seq=2)
    user = msg("user", "明天有什么课", seq=3)

    out = degrade_tool_messages(
        [user, assistant, tool_row], exempt_tools=DEGRADE_EXEMPT_TOOLS
    )

    assert out[0] is user  # 非 tool 行原对象引用
    assert out[1] is assistant
    degraded = json.loads(out[2].content)
    assert degraded["degraded"] is True
    assert degraded["meta"] == META_STALE  # is_stale / degrade_status / synced_at 全保留
    assert degraded["result_digest"] == {"count": 3}
    assert "items" not in degraded  # 明细消失
    # 输入对象零 mutation
    assert json.loads(tool_row.content)["items"] == [0, 1, 2]


def test_kb_search_exempt_by_pairing():
    """规则 3：kb_search 结果原样保留（配对映射判定工具名）。"""
    assistant = assistant_with_calls([("k1", "kb_search"), ("c1", "timetable_query")], seq=1)
    kb_row = msg("tool", json.dumps({"meta": {}, "results": ["条款"]}), tool_call_id="k1", seq=2)
    tt_row = msg("tool", tool_dump(2), tool_call_id="c1", seq=3)

    out = degrade_tool_messages([assistant, kb_row, tt_row], exempt_tools=DEGRADE_EXEMPT_TOOLS)

    assert out[0] is assistant
    assert out[1] is kb_row  # kb 豁免：原对象引用，字节不变
    assert json.loads(out[2].content)["degraded"] is True  # 同批另一工具照常降级


def test_failure_and_reject_text_kept():
    """规则 2：解析失败的纯文本（失败文案 / 熔断拒绝文案）原样保留。"""
    fail_row = msg("tool", "调用失败：图书馆系统超时", tool_call_id="c1", seq=1)
    reject_row = msg("tool", "未执行：已达单轮工具调用上限（6 次）", tool_call_id="c2", seq=2)

    out = degrade_tool_messages([fail_row, reject_row], exempt_tools=DEGRADE_EXEMPT_TOOLS)

    assert out[0] is fail_row
    assert out[1] is reject_row


def test_dict_without_meta_kept():
    """规则外延：可解析成 dict 但不含 meta → 原样保留（只有规则 1 才重写）。"""
    row = msg("tool", json.dumps({"ok": True}), tool_call_id="c1", seq=1)
    (out,) = degrade_tool_messages([row], exempt_tools=DEGRADE_EXEMPT_TOOLS)
    assert out is row


def test_unpaired_tool_row_degrades_by_rule_1():
    """配对不到工具名的 tool 行按规则 1 处理（文档 23 §六.1 保守降级）。"""
    orphan = msg("tool", tool_dump(1), tool_call_id="ghost", seq=1)
    (out,) = degrade_tool_messages([orphan], exempt_tools=DEGRADE_EXEMPT_TOOLS)
    assert json.loads(out.content)["degraded"] is True


def test_multi_tool_batch_pairing_and_no_mutation():
    """多工具批：输入列表内容与对象均不被改写。"""
    assistant = assistant_with_calls([("c1", "timetable_query"), ("k1", "kb_search")], seq=1)
    tt_row = msg("tool", tool_dump(4), tool_call_id="c1", seq=2)
    kb_row = msg("tool", json.dumps({"meta": {}, "results": [1, 2]}), tool_call_id="k1", seq=3)
    history = [assistant, tt_row, kb_row]
    before = [m.model_dump(mode="json") for m in history]

    out = degrade_tool_messages(history, exempt_tools=DEGRADE_EXEMPT_TOOLS)

    assert [m.model_dump(mode="json") for m in history] == before  # 零 mutation
    assert out[1] is not tt_row and json.loads(out[1].content)["degraded"] is True
    assert out[2] is kb_row


def test_result_digest_counts_items_and_results():
    assert result_digest({"items": [1, 2, 3]}) == {"count": 3}
    assert result_digest({"results": ["a"]}) == {"count": 1}
    assert result_digest({"meta": {}}) == {}


def test_normalize_tool_result_mode():
    assert normalize_tool_result_mode(TOOL_RESULT_MODE_FULL) == TOOL_RESULT_MODE_FULL
    assert normalize_tool_result_mode(TOOL_RESULT_MODE_DEGRADE) == TOOL_RESULT_MODE_DEGRADE
    assert normalize_tool_result_mode(None) == TOOL_RESULT_MODE_FULL
    assert normalize_tool_result_mode("bogus") == TOOL_RESULT_MODE_FULL
    assert normalize_tool_result_mode("DEGRADE_HISTORY") == TOOL_RESULT_MODE_FULL  # 大小写敏感，非法回退


# ---- 集成夹具（FakeLLM + STALE 桩）----


class FakeLLM:
    """记录每次收到的 messages / tools 供断言（镜像 test_orchestrator 桩）。"""

    def __init__(self, script: list[list[LLMChunk]]) -> None:
        self.script = list(script)
        self.calls: list[dict] = []

    async def stream(self, messages, tools=None):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
        for chunk in self.script.pop(0):
            yield chunk


class StaleEduAdapter:
    """教务桩：恒返 STALE_CACHE（远超 TTL 的旧同步点 → meta.is_stale=True）。"""

    source = ToolSource.EDU_SYSTEM

    def __init__(self) -> None:
        self.calls = 0

    async def fetch_timetable(self, student_id, start_date, end_date, course_name=None):
        self.calls += 1
        item = TimetableItem(
            course_name="高等数学", course_code="MA101", teacher="张老师",
            location="一教-101", weekday=1, period_start=1, period_end=2,
            weeks="1-16 周",
        )
        return AdapterResponse(
            data=[item],
            degrade_status=DegradeStatus.STALE_CACHE,
            synced_at=datetime.now(UTC) - timedelta(hours=2),
            source=self.source,
        )

    async def fetch_grades(self, student_id, term=None, course_name=None):
        return AdapterResponse(
            data=[], degrade_status=DegradeStatus.LIVE_OK,
            synced_at=datetime.now(UTC), source=self.source,
        )

    async def aclose(self) -> None:
        return None


_TOOL_ARGS = {
    "timetable_query": {"start_date": "2026-12-14", "end_date": "2026-12-20"},
    "library_loans": {},
    "library_renew": {"barcodes": ["01020"]},
}


def tool_stream(name: str, call_id: str) -> list[LLMChunk]:
    return [
        LLMChunk(
            tool_calls=[
                ToolCallRequest(
                    id=call_id,
                    name=name,
                    arguments=json.dumps(_TOOL_ARGS.get(name, {})),
                )
            ],
            finish_reason="tool_calls",
        )
    ]


def text_stream(text: str) -> list[LLMChunk]:
    return [LLMChunk(delta=text, finish_reason="stop")]


def make_orch(db, script, *, edu=None, lib=None, llm=None, **cfg):
    settings = Settings(**cfg) if cfg else Settings()
    store = SessionStore(db, settings)
    services = make_services(db, edu=edu, lib=lib)
    registry = build_registry(services)
    client = llm or FakeLLM(script)
    orch = Orchestrator(store, registry, client, settings=settings)
    return orch, client, store, registry, services


async def collect(agen) -> list[Event]:
    return [ev async for ev in agen]


def session_id_of(events: list[Event]) -> str | None:
    return next(
        (ev.data.get("session_id") for ev in events if ev.data.get("session_id")),
        None,
    )


def tool_contents(captured: dict) -> list[str]:
    return [m["content"] for m in captured["messages"] if m["role"] == "tool"]


# ---- AC-23b：默认零行为变化 ----


def test_default_mode_is_full(db):
    """Settings 默认 full；装配解析后 Orchestrator.tool_result_mode == full。"""
    orch, *_ = make_orch(db, [])
    assert orch.tool_result_mode == TOOL_RESULT_MODE_FULL
    assert Settings().orchestrator_tool_result_mode == TOOL_RESULT_MODE_FULL


async def test_full_mode_history_tool_row_is_original_payload(db):
    """mode=full：第二轮组装的历史 tool 行仍是原始全量 payload（AC-23b）。"""
    script = [tool_stream("timetable_query", "c1"), text_stream("已为你查询完毕。")]
    orch, client, *_ = make_orch(db, script)
    first = await collect(orch.run(STUDENT, "这周有什么课"))
    await collect(orch.run(STUDENT, "那么明天呢", session_id_of(first)))
    # 第二轮首请求的组装视图
    second = client.calls[1]["messages"]
    tool_rows = [m for m in second if m["role"] == "tool"]
    assert tool_rows, "第二轮历史里应有第一轮的 tool 行"
    dumped = json.loads(tool_rows[0]["content"])
    assert "items" in dumped and "degraded" not in dumped  # 原样回放


# ---- AC-23c：历史降级生效且 meta 保留 ----


async def _run_two_turns(db, *, cfg: dict):
    """两轮会话（第一轮 timetable STALE 工具调用），返回 (client, store 相关行)。"""
    script = [
        tool_stream("timetable_query", "c1"),
        text_stream("已为你查询完毕。"),
        tool_stream("timetable_query", "c2"),
        text_stream("明天也有课。"),
    ]
    orch, client, store, _, _ = make_orch(
        db, script, edu=StaleEduAdapter(), **cfg
    )
    first = await collect(orch.run(STUDENT, "这周有什么课"))
    sid = session_id_of(first)
    await collect(orch.run(STUDENT, "那么明天呢", sid))
    return client, store, sid


async def test_degrade_mode_second_turn_history_degraded_current_full(db):
    """degrade_history：第二轮首请求历史 tool 行降级（meta.is_stale 保留），
    当前轮 tool 行全量（D1 当前轮不受影响）。"""
    client, _, _ = await _run_two_turns(
        db, cfg={"orchestrator_tool_result_mode": TOOL_RESULT_MODE_DEGRADE}
    )
    # 第二轮首请求（index 2）：历史 tool 行降级
    history_tools = tool_contents(client.calls[2])
    assert len(history_tools) == 1
    degraded = json.loads(history_tools[0])
    assert degraded["degraded"] is True
    assert degraded["meta"]["is_stale"] is True  # 提示词规则 2 触发依据仍在
    assert degraded["meta"]["degrade_status"] == "stale_cache"
    assert degraded["result_digest"] == {"count": 1}
    assert "items" not in degraded
    # 第二轮第二次请求（index 3）：当前轮 tool 行全量
    current_tools = tool_contents(client.calls[3])
    assert len(current_tools) == 2  # 历史（降级）+ 当前（全量）
    current = json.loads(current_tools[1])
    assert "items" in current and "degraded" not in current


async def test_degrade_mode_storage_rows_unchanged(db):
    """D3：降级只发生在组装时——messages 表 tool 行内容逐字节不变。"""
    client, store, sid = await _run_two_turns(
        db, cfg={"orchestrator_tool_result_mode": TOOL_RESULT_MODE_DEGRADE}
    )
    rows = list(
        (
            await store.db.execute(
                select(MessageORM)
                .where(MessageORM.session_id == sid)
                .where(MessageORM.role == "tool")
            )
        ).scalars().all()
    )
    assert len(rows) == 2
    for row in rows:
        dumped = json.loads(row.content)
        assert "items" in dumped and "degraded" not in dumped


def test_invalid_mode_falls_back_to_full(db):
    """非法 mode 值 → 装配期回退 full（D5：解析失败不阻断启动）。"""
    orch, client, *_ = make_orch(
        db,
        [tool_stream("timetable_query", "c1"), text_stream("完成。")],
        orchestrator_tool_result_mode="bogus",
    )
    assert orch.tool_result_mode == TOOL_RESULT_MODE_FULL


async def test_renew_gate_works_under_degrade(db):
    """续借写门禁在降级模式下不受影响：预览-确认-续借仍放行（AC-23c）。

    _renew_gate 扫 history（原始列表）的 assistant.tool_calls，降级不触碰
    assistant 行；此处用集成用例证明接口上不依赖这个巧合。
    """
    from tests.conftest import StubLibAdapter

    lib = StubLibAdapter()
    script = [
        # 第一轮：预览（loans → renew 预览被门禁拒）→ 请确认
        tool_stream("library_loans", "c1"),
        tool_stream("library_renew", "c2"),
        text_stream("请回复「确认续借」以完成办理。"),
        # 第二轮：确认 → 门禁放行 → 完成话术
        tool_stream("library_renew", "c3"),
        text_stream("已为你完成续借。"),
    ]
    orch, client, *_ = make_orch(
        db, script, lib=lib,
        orchestrator_tool_result_mode=TOOL_RESULT_MODE_DEGRADE,
    )
    first = await collect(orch.run(STUDENT, "把在借的书续借一下"))
    sid = session_id_of(first)
    await collect(orch.run(STUDENT, "确认续借", sid))

    assert lib.renew_calls == 1  # 预览轮零触达，确认轮放行（写门禁语义不变）
    assert lib.renew_args is not None
    # 降级确实生效（证明本用例真的跑在 degrade 模式下）
    history_tools = tool_contents(client.calls[3])
    assert json.loads(history_tools[0]).get("degraded") is True


async def test_compress_probe_window_not_degraded(db):
    """压缩探测窗口 probe 不降级（23 §3.2 纪律）：降级只作用于最终组装。"""
    # probe 窗口（orchestrator_history_fetch_limit）只用于压缩决策，
    # 本用例以 mode=degrade 且未触发压缩的常规路径覆盖"组装分派在压缩之后"
    # 的控制流顺序；压缩交互由既有 test_orchestrator T1 用例在 full 模式回归。
    client, _, _ = await _run_two_turns(
        db, cfg={"orchestrator_tool_result_mode": TOOL_RESULT_MODE_DEGRADE}
    )
    assert len(client.calls) == 4


async def test_usage_accumulated_in_turn_audit(db):
    """D4/S4：多请求 usage 逐终块累计进 turn_complete 审计（未计量不冒充 0）。

    脚本形状：一次 stream() = 一次 LLM 请求；工具调用流 + 文本收尾流
    共两次请求，usage 应跨请求求和。
    """
    script = [
        [
            LLMChunk(
                tool_calls=[
                    ToolCallRequest(
                        id="c1",
                        name="timetable_query",
                        arguments=json.dumps(_TOOL_ARGS["timetable_query"]),
                    )
                ],
                finish_reason="tool_calls",
                usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
            )
        ],
        [
            LLMChunk(
                delta="已为你查询完毕。",
                finish_reason="stop",
                usage={"prompt_tokens": 50, "completion_tokens": 5, "total_tokens": 55},
            )
        ],
    ]
    orch, *_ = make_orch(db, script, edu=StaleEduAdapter())
    await collect(orch.run(STUDENT, "你好"))

    rows = list(
        (
            await db.execute(select(AuditLog).where(AuditLog.action == "turn_complete"))
        ).scalars().all()
    )
    assert len(rows) == 1
    assert rows[0].args_digest["usage"] == {
        "prompt_tokens": 150,
        "completion_tokens": 15,
        "total_tokens": 165,
    }


async def test_usage_absent_keeps_audit_digest_without_usage_key(db):
    """端点未回 usage → 审计 digest 不含 usage 键（计量口径如实缺省）。"""
    script = [[LLMChunk(delta="你好", finish_reason="stop")]]
    orch, *_ = make_orch(db, script)
    await collect(orch.run(STUDENT, "你好"))

    rows = list(
        (
            await db.execute(select(AuditLog).where(AuditLog.action == "turn_complete"))
        ).scalars().all()
    )
    assert len(rows) == 1
    assert "usage" not in rows[0].args_digest
