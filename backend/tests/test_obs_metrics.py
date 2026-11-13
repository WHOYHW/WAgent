"""可观测性 O1 测试（文档 20 §五 / AC-20a / AC-20b）。

三档验证（O1 切片裁决）：
- 门控：默认 /metrics 404、facade 未启用全 no-op（AC-20a 零导入副作用形态）；
- 单测零网络：FakeLLM/LooperLLM 跑真实编排，断言 registry counter 增量与
  label 值——指标是确定性纯增量，与黄金集同款可断言性；
- 集成：httpx ASGITransport GET /metrics，断言 200 + 全部指标名 + 零敏感泄漏
  （AC-20b：student_id / 问题原文不出指标面）。
"""

from __future__ import annotations

import builtins

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.conversation import SessionStore
from app.main import app as main_app
from app.main import get_orchestrator
from app.obs import metrics
from app.obs.middleware import install_metrics, normalize_route
from app.orchestrator import Orchestrator
from app.security import encode_token
from app.tools import build_registry
from tests.conftest import make_services
from tests.test_orchestrator import (
    FakeLLM,
    LooperLLM,
    collect,
    text_script,
    tool_call_script,
)

STUDENT = "20230001"
REDLINE_INPUT = "我的毕业资格够吗"  # R1_终局性结论（test_orchestrator T3 同款）
ALL_METRIC_NAMES = (
    "wagent_chat_turns_total",
    "wagent_tool_calls_total",
    "wagent_tool_latency_seconds",
    "wagent_degrade_total",
    "wagent_redline_total",
    "wagent_llm_first_token_seconds",
    "wagent_kb_search_total",
    "wagent_kb_hits_total",
    "wagent_mcp_calls_total",
    "wagent_reminder_dispatch_total",
    "wagent_llm_stream_errors_total",
    "wagent_http_requests_total",
    "wagent_http_request_latency_seconds",
)


# ---- 夹具与辅助 ----


@pytest.fixture
def metrics_on():
    """启用态夹具：每次全量重建 registry，增量可断言；退出复位为零副作用。"""
    metrics.reset()
    metrics.enable()
    yield metrics
    metrics.reset()


def parse_samples(text: str) -> dict[tuple[str, frozenset], float]:
    """Prometheus 文本 → {(指标名, frozenset(label 项)): 值}（只取样本行）。"""
    samples: dict[tuple[str, frozenset], float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name_part, _, value_part = line.rpartition(" ")
        if "{" in name_part:
            name, _, label_part = name_part.partition("{")
            labels = frozenset(label_part.rstrip("}").split(","))
        else:
            name, labels = name_part, frozenset()
        samples[(name, labels)] = float(value_part)
    return samples


def sample_value(samples, name: str, **labels: str) -> float:
    """按名 + label 取样本值（缺失即 0，断言语义更直接）。"""
    return samples.get(
        (name, frozenset(f'{k}="{v}"' for k, v in labels.items())), 0.0
    )


async def run_orch_turn(db, content, llm) -> list:
    """真实编排一轮（内存库 + 桩适配器 + 桩 LLM，零网络）。"""
    store = SessionStore(db, Settings())
    registry = build_registry(make_services(db))
    orch = Orchestrator(store, registry, llm)
    return await collect(orch.run(STUDENT, content))


# ---- 门控与 facade（AC-20a）----


def test_facade_noop_when_disabled():
    """未启用：enabled=False、全部 facade 调用安全 no-op、render 空。"""
    metrics.reset()
    assert metrics.enabled() is False
    metrics.inc_chat_turn(blocked=False, fused=True)
    metrics.inc_tool_call("timetable_query", "ok")
    metrics.observe_tool_latency("timetable_query", 0.5)
    metrics.inc_degrade("timetable_query", "live_ok")
    metrics.inc_redline("R1_终局性结论")
    metrics.observe_first_token(0.2)
    metrics.inc_kb_search("hybrid", hits=3)
    metrics.inc_mcp_call("timetable_query", "mcp")
    metrics.inc_reminder_dispatch("sent", amount=2)
    metrics.inc_llm_stream_error()
    metrics.inc_http_request("GET", "/health", 200)
    metrics.observe_http_latency("/health", 0.1)
    assert metrics.render() == b""
    assert metrics.content_type().startswith("text/plain")


def test_enable_renders_and_reset_isolates(metrics_on):
    """启用后：渲染文本含全部指标名；reset 后增量清零（测试隔离）。"""
    metrics.inc_chat_turn(blocked=False, fused=True)
    text = metrics.render().decode()
    assert all(name in text for name in ALL_METRIC_NAMES)
    assert 'wagent_chat_turns_total{blocked="false",fused="true"} 1.0' in text

    metrics.reset()
    assert metrics.enabled() is False
    metrics.enable()
    assert sample_value(parse_samples(metrics.render().decode()),
                        "wagent_chat_turns_total", blocked="false", fused="true") == 0.0


def test_enable_without_package_fails_fast(monkeypatch):
    """未装 prometheus-client 时 enable() fail fast（绝不静默降级）。"""
    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name.startswith("prometheus_client"):
            raise ImportError("simulated missing package")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    metrics.reset()
    with pytest.raises(RuntimeError, match="prometheus-client"):
        metrics.enable()
    metrics.reset()


# ---- 编排回路打点（单测零网络：真实编排 + 桩 LLM）----


async def test_orchestrator_turn_counters(db, metrics_on):
    """正常一轮（1 次工具调用）：轮三态 + 工具计数/延迟 + 降级状态同源断言。"""
    events = await run_orch_turn(db, "我明天有什么课", FakeLLM([
        tool_call_script("timetable_query", {
            "student_id": "99999999",  # 模型伪造身份（编排层剥离，指标面同样不出现）
            "start_date": "2026-09-28", "end_date": "2026-09-30",
        }),
        text_script("明天有 2 节课：高等数学与大学物理。"),
    ]))
    assert [ev.type.value for ev in events] == [
        "thinking", "tool_call", "tool_result", "token", "done",
    ]

    samples = parse_samples(metrics.render().decode())
    assert sample_value(samples, "wagent_chat_turns_total",
                        blocked="false", fused="false") == 1.0
    assert sample_value(samples, "wagent_tool_calls_total",
                        tool="timetable_query", result="ok") == 1.0
    assert sample_value(samples, "wagent_degrade_total",
                        tool="timetable_query", status="live_ok") == 1.0
    assert sample_value(samples, "wagent_tool_latency_seconds_count",
                        tool="timetable_query") == 1.0
    # AC-20b 敏感数据隔离：student_id 与问题原文不出指标面
    assert STUDENT not in metrics.render().decode()
    assert "我明天有什么课" not in metrics.render().decode()
    # 红线未发生：无样本（缺失即 0）
    assert sample_value(samples, "wagent_redline_total", rule="R1_终局性结论") == 0.0


async def test_redline_counters(db, metrics_on):
    """红线拦截一轮：{rule} 逐条累计 + 轮三态 blocked；工具计数为零（LLM 前拦截）。"""
    events = await run_orch_turn(db, REDLINE_INPUT, FakeLLM([]))
    assert events[-1].type.value == "done"
    assert events[-1].data["blocked"] is True

    samples = parse_samples(metrics.render().decode())
    assert sample_value(samples, "wagent_redline_total", rule="R1_终局性结论") == 1.0
    assert sample_value(samples, "wagent_chat_turns_total",
                        blocked="true", fused="false") == 1.0
    assert sample_value(samples, "wagent_tool_calls_total",
                        tool="timetable_query", result="ok") == 0.0


async def test_fuse_counters(db, metrics_on):
    """熔断一轮（LooperLLM 无限要工具触发预算熔断）：轮三态 fused=true。"""
    events = await run_orch_turn(db, "帮我查课表", LooperLLM(batch_size=3))
    done = events[-1]
    assert done.type.value == "done"
    assert done.data["budget_exhausted"] is True

    samples = parse_samples(metrics.render().decode())
    assert sample_value(samples, "wagent_chat_turns_total",
                        blocked="false", fused="true") == 1.0
    assert sample_value(samples, "wagent_chat_turns_total",
                        blocked="false", fused="false") == 0.0
    # 熔断前的工具调用都被正常计数
    assert sample_value(samples, "wagent_tool_calls_total",
                        tool="timetable_query", result="ok") > 0.0


def test_facade_label_vocabulary(metrics_on):
    """kb / mcp / reminder facade 的受控词表标签直断言（接线点由既有套件覆盖）。"""
    metrics.inc_kb_search("hybrid", hits=3)
    metrics.inc_kb_search("ftsonly", hits=0)
    metrics.inc_mcp_call("timetable_query", "mcp")
    metrics.inc_reminder_dispatch("sent", amount=2)
    metrics.inc_reminder_dispatch("degraded")
    metrics.inc_llm_stream_error()

    text = metrics.render().decode()
    assert 'wagent_kb_search_total{mode="hybrid"} 1.0' in text
    assert 'wagent_kb_hits_total{mode="hybrid"} 3.0' in text
    assert 'wagent_kb_hits_total{mode="ftsonly"}' not in text  # 零命中不产生样本
    assert 'wagent_mcp_calls_total{channel="mcp",tool="timetable_query"} 1.0' in text
    assert 'wagent_reminder_dispatch_total{status="sent"} 2.0' in text
    assert 'wagent_reminder_dispatch_total{status="degraded"} 1.0' in text
    assert 'wagent_llm_stream_errors_total 1.0' in text


# ---- HTTP 面与 /metrics 端点（集成：ASGITransport）----


def test_normalize_route():
    """低基数路由模板归一（纯函数）：静态路由保留，动态段折叠。"""
    assert normalize_route("/health") == "/health"
    assert normalize_route("/agent/chat") == "/agent/chat"
    assert normalize_route("/mcp/20230001/messages") == "/mcp/<param>/messages"
    assert normalize_route("/notfound-xyz") == "/notfound-xyz"  # 静态 404 原样
    assert normalize_route("/a/" + "b" * 80) == "/a/<param>"  # 异常长段折叠


@pytest_asyncio.fixture
async def demo_client(metrics_on):
    """独立 FastAPI 装配 install_metrics 的集成客户端（不触 main.app）。"""
    from fastapi import FastAPI

    demo = FastAPI()
    install_metrics(demo)

    @demo.get("/demo")
    async def demo_route() -> dict:
        return {"ok": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=demo), base_url="http://testserver"
    ) as c:
        yield c


async def test_metrics_endpoint_integration(demo_client):
    """GET /metrics：200 + 全部指标名 + HTTP 计时中间件同源计数。"""
    resp = await demo_client.get("/demo")
    assert resp.status_code == 200
    resp = await demo_client.get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")

    body = resp.text
    assert all(name in body for name in ALL_METRIC_NAMES)
    assert 'wagent_http_requests_total{method="GET",route="/demo",status="200"} 1.0' in body
    assert 'wagent_http_requests_total{method="GET",route="/metrics",status="200"}' \
        not in body  # /metrics 自身不进指标（防自指噪音）
    assert sample_value(parse_samples(body), "wagent_http_request_latency_seconds_count",
                        route="/demo") == 1.0


async def test_first_token_latency_via_sse(db, metrics_on):
    """main.app SSE 端点首字延迟打点：FakeLLM 一轮 → first_token 直方图 count=1。"""

    def override() -> Orchestrator:
        services = make_services(db)
        registry = build_registry(services)
        store = SessionStore(db, Settings())
        return Orchestrator(store, registry, FakeLLM([text_script("你好")]))

    main_app.dependency_overrides[get_orchestrator] = override
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main_app), base_url="http://testserver"
        ) as client:
            resp = await client.post(
                "/agent/chat",
                json={"session_id": None, "content": "你好"},
                headers={"Authorization": f"Bearer {encode_token(STUDENT)}"},
            )
        assert resp.status_code == 200
    finally:
        main_app.dependency_overrides.clear()

    samples = parse_samples(metrics.render().decode())
    assert sample_value(samples, "wagent_llm_first_token_seconds_count") == 1.0
    assert sample_value(samples, "wagent_chat_turns_total",
                        blocked="false", fused="false") == 1.0


async def test_llm_failure_counter(db, metrics_on):
    """LLM 流失败一轮（桩 LLM 抛错 → F6 llm_unavailable）：错误计数 +1，轮次不计数。"""

    class _BoomLLM:
        async def stream(self, messages, tools):
            raise RuntimeError("boom")
            yield  # pragma: no cover - 生成器形态要求

    events = await run_orch_turn(db, "你好", _BoomLLM())
    assert events[-1].type.value == "error"
    assert events[-1].data["code"] == "llm_unavailable"

    samples = parse_samples(metrics.render().decode())
    assert sample_value(samples, "wagent_llm_stream_errors_total") == 1.0
    # 错误路径不 emit DONE → 不计轮次（轮次语义 = 完成回答的一轮）
    assert sample_value(samples, "wagent_chat_turns_total",
                        blocked="false", fused="false") == 0.0


async def test_main_app_gate_default_off():
    """门控默认关（AC-20a）：main.app 的 /metrics 404，装配根本不发生。"""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main_app), base_url="http://testserver"
    ) as client:
        resp = await client.get("/metrics")
    assert resp.status_code == 404
