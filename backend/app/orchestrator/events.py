"""事件流协议与 LLM 客户端契约（设计文档 03 §2.3/§2.4，已冻结）。

六类事件是编排层对外的唯一输出语言（SSE 端点逐帧透传）；
``LLMClient`` Protocol 是子任务 3 的实现契约——编排层只见块序列，
流式增量封装在适配器内。两个协议变更必须走设计文档修订。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol


class EventType(str, Enum):
    """六类事件（设计文档 §2.3）。"""

    THINKING = "thinking"        # 阶段信号（前端"正在…"状态）
    TOOL_CALL = "tool_call"      # LLM 决定调用某工具
    TOOL_RESULT = "tool_result"  # 工具执行结果摘要（含溯源 meta）
    TOKEN = "token"              # LLM 文本增量（真流式透传）
    DONE = "done"                # 终态：本轮对话完成
    ERROR = "error"              # 终态：编排层自身故障


@dataclass
class Event:
    """事件信封。``session_id`` 必回传（新会话/重建时前端需替换）。"""

    type: EventType
    data: dict[str, Any]
    session_id: str | None = None
    trace_id: str | None = None


@dataclass
class ToolCallRequest:
    """LLM 请求的一次工具调用（OpenAI tool_calls 元素的直译）。"""

    id: str
    name: str
    arguments: str  # JSON 字符串，原样保留，由编排层解析


@dataclass
class LLMUsage:
    """单次 LLM 请求的 token 计量（文档 23 v1.2）。

    ``cached_tokens``：命中缓存的 prompt tokens（方舟探针确认字段为
    ``usage.prompt_tokens_details.cached_tokens``，2026-12-14）；端点未回
    明细时为 None——未计量如实缺省，不冒充 0。
    """

    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int | None = None

    def to_dict(self) -> dict[str, int]:
        """审计/账本用的 JSON 形状：cached_tokens 缺省时不出键。"""
        out = {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
        }
        if self.cached_tokens is not None:
            out["cached_tokens"] = self.cached_tokens
        return out


@dataclass
class LLMChunk:
    """流式块。约定：delta 与 tool_calls 不同时出现；
    tool_calls（聚合完成态）只出现在流的最后一个块。

    ``usage``（文档 23 D4 协议加法）：token 计量，仅在适配器开启
    ``llm_stream_include_usage`` 且端点支持 usage 尾块时由**终块**携带；
    None = 未计量。消费方只读终块，中间块恒为 None。
    """

    delta: str | None = None
    tool_calls: list[ToolCallRequest] | None = None
    finish_reason: str | None = None  # "stop" | "tool_calls" | "length"
    usage: LLMUsage | None = None


class LLMClient(Protocol):
    """子任务 3 的实现契约：流式增量封装在适配器内，编排层只见块序列。"""

    def stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> AsyncIterator[LLMChunk]: ...
