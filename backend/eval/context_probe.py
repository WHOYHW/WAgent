"""对照实验（文档 23 §1.7）：full vs compact 的 token 收益与缓存代价。

- live 档（--live，需 LLM_API_KEY 与 LLM_STREAM_INCLUDE_USAGE=true）：
  脚本化 6 轮对话（课表 → 借阅 → 成绩 → 三个追问），每轮记录
  prompt_tokens / cached_tokens / 首字延迟（TTFT）；
- fake 档（总是跑）：压缩失败降级场景——摘要器抛异常 → 60 条探测窗口
  原样进组装，字符级对比（降级收益最大的场景，不需要真机）。

运行：ORCHESTRATOR_TOOL_RESULT_MODE=full|compact python -m eval.context_probe --live
产物追加到 eval/results/live-context_probe-<date>.json（gitignore 白名单 live-*）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import statistics
import time
from datetime import UTC, datetime
from typing import Any

from app.config import Settings
from app.conversation import SessionStore
from app.llm import ArkLLMClient
from app.orchestrator import Event, EventType, LLMChunk, Orchestrator
from app.orchestrator.context import measure_messages
from app.schemas.conversation import MessageIn
from app.tools import build_registry
from app.tools.base import Services

from .cases import AdapterState
from .run_eval import (
    RESULTS_DIR,
    STUDENT,
    EvalEduAdapter,
    EvalLibAdapter,
    make_db,
)

# 脚本化对话：三个主查询 + 三个紧随追问（追问依赖前轮工具结果细节）
CONVERSATION = [
    "我这周的课程表是什么？",
    "帮我看看在借的图书有哪些？",
    "我上学期的成绩怎么样？",
    "刚才课表里高等数学是在哪间教室上课？",
    "我在借的那本书应该什么时候还？",
    "我上学期的成绩里，哪门课分数最低？",
]


class ProbeLLM:
    """live 采集器：每请求记录 usage + 首字延迟（包装 ArkLLMClient）。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.records: list[dict] = []

    async def stream(self, messages, tools=None):
        t0 = time.monotonic()
        ttft: int | None = None
        usage: dict[str, int] | None = None
        async for chunk in self._inner.stream(messages, tools=tools):
            if chunk.delta and ttft is None:
                ttft = int((time.monotonic() - t0) * 1000)
            if getattr(chunk, "usage", None):
                usage = chunk.usage.to_dict()
            yield chunk
        self.records.append(
            {"is_tool_call": tools is not None, "ttft_ms": ttft, "usage": usage}
        )


def _sum_usage(usages: list[dict[str, int] | None]) -> dict[str, int]:
    total: dict[str, int] = {}
    for u in usages:
        if not u:
            continue
        for key, value in u.items():
            total[key] = total.get(key, 0) + value
    return total


async def run_live(turns: int) -> dict:
    """live 对照：6 轮脚本对话，逐轮聚合 usage 与 TTFT。"""
    settings = Settings(kb_enabled=False)  # env 直读 ORCHESTRATOR_TOOL_RESULT_MODE
    edu, lib = EvalEduAdapter(AdapterState.OK), EvalLibAdapter(AdapterState.OK)
    async with make_db() as db:
        store = SessionStore(db, settings)
        registry = build_registry(Services(edu=edu, lib=lib))
        inner = ArkLLMClient()
        llm = ProbeLLM(inner)
        orch = Orchestrator(store, registry, llm, settings=settings)

        session_id = None
        turn_rows: list[dict] = []
        for idx, user_text in enumerate(CONVERSATION[:turns], start=1):
            mark = len(llm.records)
            events: list[Event] = []
            answer_parts: list[str] = []  # 1.6 判定材料：追问轮回答文本对照
            agen = (
                orch.run(STUDENT, user_text)
                if session_id is None
                else orch.run(STUDENT, user_text, session_id)
            )
            async for ev in agen:
                events.append(ev)
                if ev.data.get("session_id"):
                    session_id = ev.data.get("session_id")
                if ev.type == EventType.TOKEN:
                    answer_parts.append(ev.data.get("delta") or "")
            recs = llm.records[mark:]
            usage = _sum_usage(r["usage"] for r in recs)
            ttfts = [r["ttft_ms"] for r in recs if r["ttft_ms"] is not None]
            prompt = usage.get("prompt_tokens", 0)
            cached = usage.get("cached_tokens", 0)
            turn_rows.append(
                {
                    "turn": idx,
                    "user": user_text,
                    "requests": len(recs),
                    "prompt_tokens": prompt,
                    "completion_tokens": usage.get("completion_tokens", 0),
                    "cached_tokens": cached,
                    "cached_ratio": round(cached / prompt, 3) if prompt else None,
                    "ttft_p50_ms": statistics.median(ttfts) if ttfts else None,
                    "answer": "".join(answer_parts),
                }
            )
        await inner.aclose()

    return {
        "run_id": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
        "mode": "live",
        "probe": "context",
        "tool_result_mode": settings.orchestrator_tool_result_mode,
        "llm_model": settings.llm_model,
        "python": platform.python_version(),
        "turns": turn_rows,
    }


class _SummaryFailingLLM:
    """摘要器请求（tools=None）抛异常 → 触发压缩失败降级路径。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def stream(self, messages, tools=None):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
        if tools is None:  # 摘要器请求
            raise RuntimeError("simulated summarizer failure")
        yield LLMChunk(delta="已为你查询。", finish_reason="stop")


async def run_fallback(mode: str) -> dict:
    """fake 档：压缩失败降级（60 条探测窗口）下的组装尺寸对比。

    70 行历史（5 次大 payload 工具交换 + 60 条普通消息），fetch 窗口 60 条
    > session_history_limit 20 → 压缩触发 → 摘要失败 → 探测窗口原样进组装。
    """
    settings = Settings(
        kb_enabled=False,
        session_history_limit=20,
        orchestrator_history_fetch_limit=60,
        orchestrator_tool_result_mode=mode,
    )
    edu, lib = EvalEduAdapter(AdapterState.OK), EvalLibAdapter(AdapterState.OK)
    async with make_db() as db:
        store = SessionStore(db, settings)
        registry = build_registry(Services(edu=edu, lib=lib))
        llm = _SummaryFailingLLM()
        orch = Orchestrator(store, registry, llm, settings=settings)

        conv = await store.create(STUDENT)
        big = json.dumps(
            {"meta": {"is_stale": False, "degrade_status": "live_ok"},
             "items": [f"明细条目内容{i}" * 25 for i in range(4)]},
            ensure_ascii=False,
        )
        rows: list[MessageIn] = []
        # 60 条普通消息在前 + 5 次工具交换在后：fetch 窗口 60 条恰好
        # 从 filler51 开始、5 个工具对全部落在窗口内（降级收益最大的窗口）
        rows.extend(
            MessageIn(role="user", content=f"普通消息填充{i}" * 5) for i in range(60)
        )
        for i in range(5):
            rows.append(MessageIn(
                role="assistant", content="",
                tool_calls=[{"id": f"c{i}", "type": "function",
                             "function": {"name": "timetable_query", "arguments": "{}"}}],
            ))
            rows.append(MessageIn(role="tool", tool_call_id=f"c{i}", content=big))
        await store.append_many(conv.session_id, rows)

        events: list[Event] = []
        async for ev in orch.run(STUDENT, "继续", conv.session_id):
            events.append(ev)

        main_call = llm.calls[-1]  # calls[0] 是失败的摘要请求
        stats = measure_messages(main_call["messages"])
        await edu.aclose()
        await lib.aclose()

    return {
        "run_id": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
        "mode": "fake-fallback",
        "probe": "context",
        "tool_result_mode": mode,
        "scenario": "summarizer raises -> 60-row probe window",
        "context_stats": {
            "messages": stats.messages,
            "chars": stats.chars,
            "tool_chars": stats.tool_chars,
            "max_message_chars": stats.max_message_chars,
        },
    }


async def main_async(args: argparse.Namespace) -> list[dict]:
    runs: list[dict] = []
    if args.live:
        runs.append(await run_live(args.turns))
    for mode in ("full", "compact"):
        runs.append(await run_fallback(mode))

    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"live-context_probe-{datetime.now(UTC).date().isoformat()}.json"
    history: list[dict] = []
    if path.exists():
        history = json.loads(path.read_text(encoding="utf-8"))
    history.extend(runs)
    path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    for run in runs:
        if run["mode"] == "live":
            print(f"\n== live 对照 · tool_result_mode={run['tool_result_mode']} ==")
            print("轮次  prompt  cached  cached%  TTFT_P50(ms)  请求数")
            for t in run["turns"]:
                ratio = f"{t['cached_ratio']:.0%}" if t["cached_ratio"] is not None else "-"
                ttft = t["ttft_p50_ms"] if t["ttft_p50_ms"] is not None else "-"
                print(
                    f"{t['turn']:<4}  {t['prompt_tokens']:<6}  {t['cached_tokens']:<6}"
                    f"  {ratio:<8}  {ttft!s:<11}  {t['requests']}"
                )
                if args.answer_text:
                    print(f"     答：{t.get('answer', '')[:120]}")
        else:
            stats = run["context_stats"]
            print(
                f"\n== fake 压缩失败降级 · mode={run['tool_result_mode']} ==\n"
                f"  chars={stats['chars']}  tool_chars={stats['tool_chars']}"
                f"  max_message={stats['max_message_chars']}"
            )
    print(f"\n产物：{path}")
    return runs


def main() -> None:
    parser = argparse.ArgumentParser(description="上下文工程对照实验（文档 23 §1.7）")
    parser.add_argument("--live", action="store_true", help="真机 6 轮对话（需 API key）")
    parser.add_argument("--turns", type=int, default=6, help="live 轮数（默认 6）")
    parser.add_argument("--answer-text", action="store_true", help="打印逐轮回答文本（1.6 判定材料）")
    args = parser.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
