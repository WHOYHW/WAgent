"""指标注册表（文档 20 D1 / O1，实施切片见 §五）。

设计约定（AC-20a / AC-20b）：
- **零导入副作用**：本模块 import 不触 prometheus_client——门控关（默认）或
  未装包的环境全量测试照常跑（AC-20a）；``enable()`` 由 /metrics 装配点
  （``obs.middleware.install_metrics``）调用，懒导入 + fail fast。
- **打点位 no-op 化**：埋点函数（``inc_*`` / ``observe_*``）在未启用时是
  零开销 no-op——埋点调用方（tools/orchestrator/kb/mcp/reminder/main）无需
  自行判门控，与「审计失败不阻断主流程」同哲学。
- **registry 隔离**：自建 ``CollectorRegistry``，不污染全局默认 registry；
  进程/平台 collector 注册失败静默跳过（Windows 无 C 扩展时无样本，不影响）。
- **零敏感数据**（AC-20b）：标签值域全部来自既有受控词表（工具名、channel、
  outcome、mode、status、rule 编号、归一化路由），无 student_id / 问题文本 /
  工具参数——合规红线（13）在指标面的投影。

指标词表（wagent_ 前缀，Counter 名不带 _total 后缀——prometheus_client
导出时自动追加；O1 切片裁决版，文档 20 §3.1 已按此回写）：

=============================  =============================================
指标                          语义
=============================  =============================================
wagent_chat_turns_total       对话轮计数 {blocked, fused}（DONE 三态）
wagent_tool_calls_total       工具调用计数 {tool, result}（审计同源）
wagent_tool_latency_seconds   工具延迟直方图 {tool}（审计延迟同源）
wagent_degrade_total          降级状态计数 {tool, status}（ToolMeta 同源）
wagent_redline_total          红线拦截计数 {rule}（F2 门）
wagent_llm_first_token_secs   SSE 首字延迟直方图（流式体验核心）
wagent_kb_search_total        kb 检索计数 {mode}
wagent_kb_hits_total          kb 命中块累计 {mode}（零命中率=语料缺口）
wagent_mcp_calls_total        MCP 工具调用计数 {tool, channel}
wagent_reminder_dispatch_total 提醒下发终态计数 {status}
wagent_llm_stream_errors_total LLM 流失败计数（F6 llm_unavailable 出口）
wagent_http_requests_total    HTTP 请求计数 {method, route, status}
wagent_http_request_latency_seconds HTTP 延迟直方图 {route}
=============================  =============================================
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

# 启用态与 collector 单一容器：enable() 后填充，reset() 清空（测试隔离用）。
_STATE: dict[str, Any] = {"enabled": False}


def enabled() -> bool:
    """指标面是否已启用（enable() 后 True）。"""
    return _STATE["enabled"]


def enable() -> None:
    """启用指标面：懒导入 prometheus_client 并构建隔离 registry。

    仅 /metrics 装配点（metrics_enabled=True）调用；未装包即 fail fast
    （RuntimeError），绝不静默降级——门控开了却没数据比没端点更糟。
    """
    if _STATE["enabled"]:
        return
    try:
        from prometheus_client import (
            CollectorRegistry,
            Counter,
            Histogram,
            PlatformCollector,
            ProcessCollector,
        )
    except ImportError as exc:  # pragma: no cover - 环境错误路径
        raise RuntimeError(
            "metrics_enabled=True 但 prometheus-client 未安装"
            "（backend/requirements.txt 已钉版，pip install 即可）"
        ) from exc

    registry = CollectorRegistry(auto_describe=True)
    for cls in (ProcessCollector, PlatformCollector):
        # Windows 无 C 扩展时可能无样本，注册失败跳过即可（进程指标非核心，不阻断）
        with suppress(Exception):
            registry.register(cls())

    labels_chat = ["blocked", "fused"]
    counters = {
        "chat_turns": Counter(
            "wagent_chat_turns", "Chat turns by DONE outcome",
            labels_chat, registry=registry,
        ),
        "tool_calls": Counter(
            "wagent_tool_calls", "Tool calls by outcome",
            ["tool", "result"], registry=registry,
        ),
        "degrade": Counter(
            "wagent_degrade", "Tool result degrade status",
            ["tool", "status"], registry=registry,
        ),
        "redline": Counter(
            "wagent_redline", "Redline blocks by rule",
            ["rule"], registry=registry,
        ),
        "kb_search": Counter(
            "wagent_kb_search", "kb_search calls by retrieval mode",
            ["mode"], registry=registry,
        ),
        "kb_hits": Counter(
            "wagent_kb_hits", "kb_search hit chunks by retrieval mode",
            ["mode"], registry=registry,
        ),
        "mcp_calls": Counter(
            "wagent_mcp_calls", "MCP tool calls",
            ["tool", "channel"], registry=registry,
        ),
        "llm_errors": Counter(
            "wagent_llm_stream_errors",
            "LLM stream failures surfaced as llm_unavailable",
            registry=registry,
        ),
        "reminder_dispatch": Counter(
            "wagent_reminder_dispatch", "Reminder dispatch terminal status",
            ["status"], registry=registry,
        ),
        "http_requests": Counter(
            "wagent_http_requests", "HTTP requests",
            ["method", "route", "status"], registry=registry,
        ),
    }
    histograms = {
        "tool_latency": Histogram(
            "wagent_tool_latency_seconds", "Tool execution latency",
            ["tool"], registry=registry,
        ),
        "first_token": Histogram(
            "wagent_llm_first_token_seconds",
            "SSE first token latency (request start -> first TOKEN event)",
            registry=registry,
        ),
        "http_latency": Histogram(
            "wagent_http_request_latency_seconds", "HTTP request latency",
            ["route"], registry=registry,
        ),
    }

    _STATE.update(
        enabled=True,
        registry=registry,
        render=lambda: _generate_latest(registry),
        content_type=_CONTENT_TYPE,
        **counters,
        **histograms,
    )


def reset() -> None:
    """复位到未启用态（仅测试隔离用：registry 全量重建保证增量可断言）。"""
    _STATE.clear()
    _STATE["enabled"] = False


def render() -> bytes:
    """Prometheus 文本格式输出（未启用时为空——装配点已保证只在启用后挂载）。"""
    if not _STATE["enabled"]:
        return b""
    return _STATE["render"]()


def content_type() -> str:
    return _STATE.get("content_type", _CONTENT_TYPE)


# ---- 埋点 facade（未启用一律 no-op，调用方零门控判断）----


def _bool_label(value: bool) -> str:
    return "true" if value else "false"


def _mode_label(mode: Any) -> str:
    """mode 标签统一词表化：枚举取 .value，字符串原样（防止 str(enum) 漂移）。"""
    return mode.value if hasattr(mode, "value") else str(mode)


def inc_chat_turn(*, blocked: bool, fused: bool) -> None:
    """对话轮计数（DONE 三态：正常 / 熔断 fused / 红线 blocked）。"""
    if _STATE["enabled"]:
        _STATE["chat_turns"].labels(
            blocked=_bool_label(blocked), fused=_bool_label(fused)
        ).inc()


def inc_tool_call(tool: str, result: str) -> None:
    """工具调用计数（result=ok/error，与 audit_log.result 同源）。"""
    if _STATE["enabled"]:
        _STATE["tool_calls"].labels(tool=tool, result=result).inc()


def observe_tool_latency(tool: str, seconds: float) -> None:
    """工具执行延迟（与审计 latency_ms 同源，秒制直方图）。"""
    if _STATE["enabled"]:
        _STATE["tool_latency"].labels(tool=tool).observe(seconds)


def inc_degrade(tool: str, status: str) -> None:
    """降级状态计数（ToolMeta.degrade_status，fresh/live_ok/degraded/...）。"""
    if _STATE["enabled"]:
        _STATE["degrade"].labels(tool=tool, status=_mode_label(status)).inc()


def inc_redline(rule: str) -> None:
    """红线拦截计数（规则编号，F2 门逐条累计）。"""
    if _STATE["enabled"]:
        _STATE["redline"].labels(rule=rule).inc()


def observe_first_token(seconds: float) -> None:
    """SSE 首字延迟（请求开始到首个 TOKEN 事件）。"""
    if _STATE["enabled"]:
        _STATE["first_token"].observe(seconds)


def inc_kb_search(mode: Any, hits: int) -> None:
    """kb_search 计数 + 命中块累计（mode=ftsonly/vector/hybrid）。"""
    if not _STATE["enabled"]:
        return
    label = _mode_label(mode)
    _STATE["kb_search"].labels(mode=label).inc()
    if hits > 0:
        _STATE["kb_hits"].labels(mode=label).inc(hits)


def inc_mcp_call(tool: str, channel: str) -> None:
    """MCP 工具调用计数（tool + channel=mcp/mcp-stdio）。"""
    if _STATE["enabled"]:
        _STATE["mcp_calls"].labels(tool=tool, channel=channel).inc()


def inc_llm_stream_error() -> None:
    """LLM 流失败计数（F6 llm_unavailable 出口，O2 告警数据源）。"""
    if _STATE["enabled"]:
        _STATE["llm_errors"].inc()


def inc_reminder_dispatch(status: str, amount: int = 1) -> None:
    """提醒下发终态计数（sent/degraded/failed...，按行累计）。"""
    if _STATE["enabled"]:
        _STATE["reminder_dispatch"].labels(status=str(status)).inc(amount)


def inc_http_request(method: str, route: str, status: int) -> None:
    """HTTP 请求计数（route 为归一化模板，防高基数）。"""
    if _STATE["enabled"]:
        _STATE["http_requests"].labels(
            method=method, route=route, status=str(status)
        ).inc()


def observe_http_latency(route: str, seconds: float) -> None:
    """HTTP 请求延迟。"""
    if _STATE["enabled"]:
        _STATE["http_latency"].labels(route=route).observe(seconds)


# ---- 懒加载私有锚（模块级不 import prometheus_client）----

_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _generate_latest(registry) -> bytes:
    from prometheus_client import generate_latest

    return generate_latest(registry)
