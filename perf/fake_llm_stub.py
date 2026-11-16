"""OpenAI 兼容流式 LLM 桩（文档 20 §3.5 D3 落地，O3 负载评测专用）。

压真链路 + LLM 本地桩：LLM_API_BASE 指向本桩（http://127.0.0.1:8901/v1），
后端全链路（SSE/编排/工具/审计/DB）照常受压，不烧方舟配额、结果可复现。

**两段式脚本**（保真度关键）：复刻真实对话「工具调用 → 结果回填 → 转述」
的两轮 LLM 形态——
- 请求带 ``tools`` 且对话中还没有 tool 消息 → 吐 ``timetable_query``
  的 tool_call 分片（id 分片 + arguments 分片，对齐 adapter 聚合协议）；
- 末条消息 ``role=tool``（工具结果已回填）→ 吐文本 token 流。

延迟三参数（env 可调，模拟真实首字与逐字节奏）：
- ``STUB_FIRST_TOKEN_MS``：请求开始 → 首个 chunk 的延迟（默认 50ms）
- ``STUB_TOKEN_INTERVAL_MS``：相邻 chunk 间隔（默认 10ms）
- ``STUB_TOKEN_COUNT``：文本流 chunk 数（默认 20）

启动（perf 目录下）：``python -m uvicorn fake_llm_stub:app --port 8901``
"""

from __future__ import annotations

import asyncio
import json
import os
import time

from fastapi import FastAPI
from fastapi.responses import StreamingResponse

app = FastAPI(title="wagent fake llm stub")

MODEL = os.getenv("STUB_MODEL", "stub-model")
FIRST_TOKEN_MS = float(os.getenv("STUB_FIRST_TOKEN_MS", "50"))
TOKEN_INTERVAL_MS = float(os.getenv("STUB_TOKEN_INTERVAL_MS", "10"))
TOKEN_COUNT = int(os.getenv("STUB_TOKEN_COUNT", "20"))

# 与编排层约定一致的脚本文本（黄金集同款课表转述形态）
REPLY_TEXT = "明天有 2 节课：高等数学与大学物理。"
TOOL_ARGS = {"start_date": "2026-11-13", "end_date": "2026-11-13"}

# 工具相位触发词：编排层每轮请求都带 tools 定义（模型自选），桩无法从
# 协议层区分「查询意图」与「寒暄」——按末条 user 话术关键词分流：
# 查询类（课/借/考试/…）→ tool_call 两段式；寒暄类 → 纯文本流。
TOOL_TRIGGER_WORDS = tuple(
    w for w in os.getenv("STUB_TOOL_TRIGGER", "课,借,考试,卡,余额,成绩").split(",") if w
)

_text_pieces = [REPLY_TEXT[i:i + 2] for i in range(0, len(REPLY_TEXT), 2)]


def _chunk(delta: dict, finish: str | None = None) -> str:
    """OpenAI chat.completion.chunk 帧序列化（纯函数，测试断言面）。"""
    payload = {
        "id": "chatcmpl-stub",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": MODEL,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _sse_done() -> str:
    return "data: [DONE]\n\n"


def plan_script(body: dict) -> list[tuple[str, dict | None, str | None]]:
    """请求体 → chunk 脚本（纯函数，单测断言面）。

    返回 [(role 标记, delta, finish_reason)]；role 仅作测试可读性标记，
    实际 delta 与 finish_reason 是 SSE 负载。
    """
    messages = body.get("messages", [])
    saw_tool_result = any(m.get("role") == "tool" for m in messages)
    last_user = next(
        (m.get("content") or "" for m in reversed(messages) if m.get("role") == "user"), ""
    )
    wants_tool = bool(body.get("tools")) and any(w in last_user for w in TOOL_TRIGGER_WORDS)
    if wants_tool and not saw_tool_result:
        # 第一轮：tool_call 分片（首片 id+name，次片 arguments，终块 finish）
        return [
            ("tool_call_id", {"tool_calls": [{
                "index": 0, "id": "call_stub_0", "type": "function",
                "function": {"name": "timetable_query", "arguments": ""},
            }]}, None),
            ("tool_call_args", {"tool_calls": [{
                "index": 0,
                "function": {"arguments": json.dumps(TOOL_ARGS)},
            }]}, None),
            ("finish", {}, "tool_calls"),
        ]
    # 第二轮（或无工具直答）：文本 token 流
    script: list[tuple[str, dict | None, str | None]] = [
        ("text", {"content": piece}, None) for piece in _text_pieces
    ]
    script.append(("finish", {}, "stop"))
    return script


async def _stream(body: dict):
    """脚本按时序吐 SSE：首块延迟 + 相邻间隔，复刻真实流节奏。"""
    await asyncio.sleep(FIRST_TOKEN_MS / 1000)
    script = plan_script(body)
    for _role, delta, finish in script:
        yield _chunk(delta, finish)
        if finish is None:
            await asyncio.sleep(TOKEN_INTERVAL_MS / 1000)
    yield _sse_done()


@app.post("/v1/chat/completions")
@app.post("/chat/completions")
async def chat_completions(body: dict):
    return StreamingResponse(
        _stream(body),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "stub": MODEL}
