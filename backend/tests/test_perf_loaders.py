"""O3 负载工具单测（文档 20 §3.5）。

perf/ 脚本的确定性部分直接进后端测试套件（三步流程第 3 步）：
- fake_llm_stub：chunk 格式与 adapter 聚合协议对齐（id/arguments 分片、
  finish_reason 终块、[DONE] 哨兵）+ ASGI 端到端 SSE 流；
- parse_heartbeat：时间戳提取（排除 _manual/_failed 变体）、间隔、漂移判定。

locustfile / mcp_load 的并发行为不走单测（locust 场景由真机校准跑验证），
但其依赖的 SSE 帧解析契约由本文件的桩流断言覆盖。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

_PERF = str(Path(__file__).resolve().parent.parent.parent / "perf")
if _PERF not in sys.path:
    sys.path.insert(0, _PERF)

os.environ.setdefault("STUB_FIRST_TOKEN_MS", "0")
os.environ.setdefault("STUB_TOKEN_INTERVAL_MS", "0")

import fake_llm_stub  # noqa: E402  ← perf 目录 sys.path 注入先于导入
from parse_heartbeat import (  # noqa: E402
    extract_scan_timestamps,
    intervals_seconds,
    report,
)

# ---- fake_llm_stub：脚本计划（纯函数）----


def test_plan_script_tool_phase():
    """首轮（带 tools、无 tool 消息）→ timetable_query 分片脚本。"""
    body = {"tools": [{"type": "function"}], "messages": [{"role": "user", "content": "课"}]}
    script = fake_llm_stub.plan_script(body)
    assert [role for role, _, _ in script] == [
        "tool_call_id", "tool_call_args", "finish",
    ]
    id_delta = script[0][1]["tool_calls"][0]
    assert id_delta["id"] == "call_stub_0"
    assert id_delta["function"]["name"] == "timetable_query"
    args_delta = script[1][1]["tool_calls"][0]
    assert json.loads(args_delta["function"]["arguments"])["start_date"]
    assert script[2][2] == "tool_calls"


def test_plan_script_text_phase_after_tool_result():
    """见 role=tool 消息（工具结果已回填）→ 文本 token 流 + stop 终块。"""
    body = {"messages": [
        {"role": "user", "content": "课"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_stub_0"}]},
        {"role": "tool", "content": "调用失败：源系统未配置"},
    ]}
    script = fake_llm_stub.plan_script(body)
    assert all(delta.get("content") for role, delta, _ in script[:-1] if role == "text")
    assert script[-1][2] == "stop"


def test_plan_script_plain_text_without_tools():
    """无 tools 参数（场景②「你好」）→ 直接文本流。"""
    script = fake_llm_stub.plan_script({"messages": [{"role": "user", "content": "你好"}]})
    assert script[-1][2] == "stop"
    assert any(role == "text" and delta["content"] for role, delta, _ in script)


def test_plan_script_greeting_with_tools_stays_text():
    """带 tools 但末条 user 话术是寒暄（无触发词）→ 纯文本流，不走工具相位。"""
    body = {"tools": [{"type": "function"}],
            "messages": [{"role": "user", "content": "你好"}]}
    script = fake_llm_stub.plan_script(body)
    assert script[-1][2] == "stop"
    assert not any(role.startswith("tool_call") for role, _, _ in script)


def test_chunk_shape_matches_openai_stream_protocol():
    """chunk 帧形状：OpenAI chat.completion.chunk 必备字段齐全。"""
    frame = fake_llm_stub._chunk({"content": "x"}, None)
    assert frame.startswith("data: ") and frame.endswith("\n\n")
    payload = json.loads(frame[len("data: "):])
    assert payload["object"] == "chat.completion.chunk"
    choice = payload["choices"][0]
    assert choice["index"] == 0 and choice["finish_reason"] is None
    assert choice["delta"] == {"content": "x"}


# ---- fake_llm_stub：ASGI 端到端 SSE 流 ----


@pytest.mark.asyncio
async def test_stub_stream_end_to_end():
    """POST /v1/chat/completions → SSE 全流可解析，末帧 [DONE]，分片协议完整。"""
    transport = httpx.ASGITransport(app=fake_llm_stub.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://stub") as client:
        resp = await client.post("/v1/chat/completions", json={
            "tools": [{"type": "function"}],
            "messages": [{"role": "user", "content": "我明天有什么课"}],
        })
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    assert resp.text.endswith("data: [DONE]\n\n")  # 末帧是 [DONE] 哨兵（含流结束空行）
    lines = resp.text.splitlines()
    payloads = [
        json.loads(line[len("data: "):])
        for line in lines
        if line.startswith("data: ") and line != "data: [DONE]"
    ]
    deltas = [p["choices"][0]["delta"] for p in payloads]
    finishes = [p["choices"][0]["finish_reason"] for p in payloads]
    # id 分片在前、arguments 分片在后、终块 finish_reason=tool_calls 且 delta 为空
    assert deltas[0]["tool_calls"][0]["id"] == "call_stub_0"
    assert deltas[1]["tool_calls"][0]["function"]["arguments"]
    assert finishes == [None, None, "tool_calls"]
    assert deltas[-1] == {}


# ---- parse_heartbeat：打戳日志解析 ----


_STAMP = datetime(2026, 11, 12, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))


def _stamped(seconds: float, event: str = "reminder_scan") -> str:
    ts = (_STAMP + timedelta(seconds=seconds)).isoformat()
    return f"{ts} [info ] {event}: subscriptions=0 candidates=0 duration_ms=1"


def test_extract_scan_timestamps_excludes_variants():
    """只取独立 reminder_scan 事件；_manual/_failed 变体与无戳行不进样本。"""
    lines = [
        _stamped(0),
        _stamped(1, "reminder_scan_manual"),   # R3c 调试面，不是心跳
        _stamped(2, "reminder_scan_failed"),   # 异常路径，同样不是正常 tick
        "2026-11-12T10:00:03+08:00 no timestamp event here",  # 无 reminder_scan
        "reminder_scan without timestamp",     # 有事件无戳 → 跳过
        _stamped(4),
    ]
    stamps = extract_scan_timestamps(lines)
    assert stamps == [
        _STAMP,
        _STAMP + timedelta(seconds=4),
    ]


def test_intervals_and_report_pass_fail():
    """间隔计算 + 漂移判定：±20% 内 PASS，超限 FAIL，空样本 FAIL。"""
    stamps = [
        _STAMP,
        _STAMP + timedelta(seconds=2.1),
        _STAMP + timedelta(seconds=4.2),
    ]
    xs = intervals_seconds(stamps)
    assert xs == pytest.approx([2.1, 2.1])

    ok = report(xs, interval=2.0, threshold=0.2)
    assert ok["verdict"] == "PASS"
    assert ok["samples"] == 2 and ok["max_abs_drift"] == pytest.approx(0.05)

    bad = report([3.0], interval=2.0, threshold=0.2)
    assert bad["verdict"] == "FAIL" and bad["max_abs_drift"] == pytest.approx(0.5)
    assert report([], interval=2.0, threshold=0.2)["verdict"].startswith("FAIL")
