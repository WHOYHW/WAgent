"""上下文工程（文档 23）：历史工具结果降级纯函数 + 开关解析。

降级语义（D1/D2/D3 裁决）：
- **只降级历史轮次**：当前轮的工具回填发生在 _agent_loop 内存追加，天然
  不经过本函数——D1 由控制流保证；
- **meta 永远保留**：``is_stale`` / ``degrade_status`` / ``synced_at`` 是
  提示词规则 2/3 的触发依据；**kb_search 结果豁免**（kb 内容是引用出处，
  砍掉即丢失引用来源）；**失败文案不降级**（本身就很短，且是熔断/失败
  语义的载体）；
- **组装时降级，存储不动**：降级结果只喂 LLM 组装，messages 表逐字节不变
  ——审计完整、22 D5 恢复面不受影响、随时可关（回 full 即零行为变化）。

本模块与 loop.py 同层但被其导入，因此不得反向 import loop（保持单向）；
``result_digest`` 自 loop 迁入于此，loop 以别名引用保持既有调用方不变。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ..logging_util import get_logger
from ..schemas.conversation import Message

logger = get_logger("orchestrator")

# 开关取值（config.orchestrator_tool_result_mode；D5 默认 full）
TOOL_RESULT_MODE_FULL = "full"
TOOL_RESULT_MODE_DEGRADE = "degrade_history"
_TOOL_RESULT_MODES = (TOOL_RESULT_MODE_FULL, TOOL_RESULT_MODE_DEGRADE)

# kb_search 结果豁免降级（D2）：工具名真源在 tools/kb.py SPEC.name，
# 此处字面量镜像并注释锚定——orchestrator 不感知 kb 内核（分层契约 3）。
DEGRADE_EXEMPT_TOOLS = frozenset({"kb_search"})


def normalize_tool_result_mode(value: str | None) -> str:
    """开关解析：非法取值回退 full（D5：开关解析失败不阻断启动）。"""
    if value in _TOOL_RESULT_MODES:
        return value
    logger.warning(
        "invalid_tool_result_mode", value=value, fallback=TOOL_RESULT_MODE_FULL
    )
    return TOOL_RESULT_MODE_FULL


def result_digest(dumped: dict[str, Any]) -> dict[str, Any]:
    """tool_result 事件 / 降级摘要只放计数级结果，不搬运大 payload。"""
    digest: dict[str, Any] = {}
    for key in ("items", "results"):
        if isinstance(dumped.get(key), list):
            digest["count"] = len(dumped[key])
    return digest


# ---------------------------------------------------------------------------
# 度量与压缩纯函数（文档 23 §1.2）：只依赖标准库（json + dataclasses），
# 输入输出均为 dict/str——不感知 Message/ORM/配置，单测零 IO 零桩。
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ContextStats:
    """组装视图度量（token 账本的编排侧口径）。

    ``chars``：全部消息 content 字符总量；``tool_chars``：其中 tool 行占用量
    （降级/压缩的直接收益上界）；``max_message_chars``：最大单条（定位大头）。
    口径是字符不是 token（§六.3：不得把字符数冒充 token 数）。
    """

    messages: int
    chars: int
    tool_chars: int
    max_message_chars: int


def measure_messages(messages: list[dict]) -> ContextStats:
    """度量组装消息列表：总量 / tool 行占比 / 最大单条。只读，不改输入。

    与顺序无关（同集合不同顺序总量相等——纯聚合，无位置依赖）。
    """
    total = 0
    tool = 0
    longest = 0
    for m in messages:
        n = len(m.get("content") or "")
        total += n
        if m.get("role") == "tool":
            tool += n
        if n > longest:
            longest = n
    return ContextStats(
        messages=len(messages), chars=total, tool_chars=tool, max_message_chars=longest
    )


def compact_tool_content(content: str, *, result_id: str, keep_chars: int) -> str:
    """长工具结果存档化：明细列表 → ``{"archived": true, ...}`` 骨架 + preview。

    规则（文档 23 §1.2）：
    - ``len(content) <= keep_chars`` → 原样返回（短结果不值得动）；
    - 非 JSON（失败/拒绝文案）→ 原样返回（熔断/失败语义载体，D2 同源）；
    - 可解析但无 items/results 明细键（或非 dict JSON）→ 原样返回
      （保守：不重写未知形状）；
    - 长结果 → ``{"archived": true, "result_id": ..., "count": N,
      "meta": <逐字段保留>, "preview": [前 1~2 条]}``；preview 超预算时
      逐级收缩（2 条 → 1 条 → []），骨架（count/meta）无条件保留。

    ``result_id`` 由调用方传入（如 ``f"m{message.id}"``），本函数只负责嵌入。
    """
    if len(content) <= keep_chars:
        return content
    try:
        dumped = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return content
    if not isinstance(dumped, dict):
        return content
    items: list[Any] | None = next(
        (
            dumped[key]
            for key in ("items", "results")
            if isinstance(dumped.get(key), list)
        ),
        None,
    )
    if items is None:
        return content

    def _emit(preview: list[Any]) -> str:
        return json.dumps(
            {
                "archived": True,
                "result_id": result_id,
                "count": len(items),
                "meta": dumped.get("meta"),
                "preview": preview,
            },
            ensure_ascii=False,
        )

    if len(_emit(items[:2])) <= keep_chars:
        return _emit(items[:2])
    if len(_emit(items[:1])) <= keep_chars:
        return _emit(items[:1])
    return _emit([])


def _tool_call_name_index(history: list[Message]) -> dict[str, str]:
    """``tool_call_id → 工具名`` 映射（豁免判定用）。

    role="tool" 消息本身不带工具名，工具名在前一条
    ``assistant.tool_calls[].function.name``——配对假设的成立性论证见
    文档 23 §六.1（append_many 原子落库 + 压缩按轮软删）。
    """
    index: dict[str, str] = {}
    for m in history:
        if m.role != "assistant" or not m.tool_calls:
            continue
        for tc in m.tool_calls:
            if not isinstance(tc, dict):
                continue
            cid = tc.get("id")
            name = (tc.get("function") or {}).get("name")
            if cid and name:
                index[cid] = name
    return index


def degrade_tool_messages(
    history: list[Message], *, exempt_tools: frozenset[str] | set[str]
) -> list[Message]:
    """把历史轮次 tool 行降级为「meta + 摘要标记」，其余行原样引用。

    输入输出同形（均 list[Message]）；不改动入参对象——tool 行经
    ``model_copy`` 生成新对象，user/assistant/summary 行原对象直接引用。

    逐条规则（D2）：
    1. content 可解析为 dict 且含 ``meta`` → 重写为
       ``{"meta": ..., "result_digest": ..., "degraded": true}``；
    2. 解析失败（失败文案/拒绝文案等纯文本）→ 原样保留；
    3. 工具名在 ``exempt_tools``（kb_search）→ 原样保留。
       配对不到工具名的 tool 行按规则 1 处理（降级路径保守：有 meta 就降）。
    """
    names = _tool_call_name_index(history)
    out: list[Message] = []
    for m in history:
        if m.role != "tool":
            out.append(m)
            continue
        if (m.tool_call_id or "") in names and names[m.tool_call_id] in exempt_tools:
            out.append(m)
            continue
        try:
            dumped = json.loads(m.content)
        except (json.JSONDecodeError, TypeError):
            out.append(m)
            continue
        if not isinstance(dumped, dict) or "meta" not in dumped:
            out.append(m)
            continue
        degraded = {
            "meta": dumped["meta"],
            "result_digest": result_digest(dumped),
            "degraded": True,
        }
        out.append(
            m.model_copy(update={"content": json.dumps(degraded, ensure_ascii=False)})
        )
    return out
