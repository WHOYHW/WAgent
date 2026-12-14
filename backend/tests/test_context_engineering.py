"""上下文工程纯函数测试（文档 23 §1.2 TDD）：度量与长结果压缩。

measure_messages / compact_tool_content 只依赖标准库（json + dataclasses），
输入输出均为 dict/str——天然通过 import-linter，单测零 IO。
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime

import pytest

from app.orchestrator.context import (
    COMPACT_EXEMPT_TOOLS,
    TOOL_RESULT_MODE_COMPACT,
    TOOL_RESULT_MODE_FULL,
    ContextStats,
    compact_tool_content,
    measure_messages,
    normalize_tool_result_mode,
    tool_name_index,
    trim_orphan_tool_messages,
)

# ---- measure_messages：组装视图度量 ----


def test_measure_empty_list():
    assert measure_messages([]) == ContextStats(
        messages=0, chars=0, tool_chars=0, max_message_chars=0
    )


def test_measure_system_only():
    msgs = [{"role": "system", "content": "abcd" * 10}]  # 40 字
    assert measure_messages(msgs) == ContextStats(
        messages=1, chars=40, tool_chars=0, max_message_chars=40
    )


def test_measure_tool_rows_counted_separately():
    msgs = [
        {"role": "system", "content": "sys-prompt"},          # 10
        {"role": "user", "content": "问题"},                   # 2
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "x" * 500},
        {"role": "assistant", "content": "回答"},              # 2
    ]
    stats = measure_messages(msgs)
    assert stats.messages == 5
    assert stats.chars == 10 + 2 + 0 + 500 + 2
    assert stats.tool_chars == 500
    assert stats.max_message_chars == 500


def test_measure_missing_content_counts_zero():
    msgs = [{"role": "assistant", "tool_calls": [{"id": "c1"}]}]
    stats = measure_messages(msgs)
    assert stats.chars == 0
    assert stats.max_message_chars == 0


def test_measure_order_independent():
    """同集合不同顺序：总量/tool 行量/最大单条完全相等。"""
    a = [
        {"role": "system", "content": "s" * 30},
        {"role": "user", "content": "u" * 10},
        {"role": "tool", "content": "t" * 100},
        {"role": "assistant", "content": "a" * 5},
    ]
    b = list(reversed(a))
    assert measure_messages(a) == measure_messages(b)


def test_context_stats_is_frozen():
    stats = measure_messages([{"role": "user", "content": "x"}])
    with pytest.raises(dataclasses.FrozenInstanceError):
        stats.chars = 99  # type: ignore[misc]


# ---- compact_tool_content：长结果存档化 ----


_META = {"is_stale": False, "degrade_status": "live_ok", "synced_at": "2026-12-14T00:00:00Z"}


def _dump(items: list, meta: dict | None = _META) -> str:
    return json.dumps({"meta": meta, "items": items}, ensure_ascii=False)


def test_short_result_verbatim():
    content = _dump(["条目"])
    assert compact_tool_content(content, result_id="m1", keep_chars=10_000) == content


def test_boundary_length_equal_keep_chars_verbatim():
    """≤ keep_chars 原样返回的边界：恰好等于预算也原样。"""
    content = _dump(["条目"])
    assert compact_tool_content(content, result_id="m1", keep_chars=len(content)) == content


def test_long_result_archived_with_two_item_preview():
    items = [f"明细条目{i}" * 20 for i in range(5)]
    content = _dump(items)
    out = compact_tool_content(content, result_id="m42", keep_chars=500)
    parsed = json.loads(out)
    assert parsed["archived"] is True
    assert parsed["result_id"] == "m42"
    assert parsed["count"] == 5
    assert parsed["meta"] == _META  # meta 逐字段保留（D2）
    assert parsed["preview"] == items[:2]  # 前 1~2 条
    assert len(out) <= 500  # 压缩产物在预算内
    assert len(out) < len(content)  # 确实比原 payload 小


def test_non_json_failure_text_verbatim():
    """失败文案（非 JSON）不压缩——熔断/失败语义载体原样保留。"""
    content = "调用失败：图书馆系统超时" + "细节" * 500
    assert compact_tool_content(content, result_id="m1", keep_chars=100) == content


def test_reject_text_verbatim():
    content = "未执行：已达单轮工具调用上限（6 次）" * 10
    assert compact_tool_content(content, result_id="m1", keep_chars=50) == content


def test_json_without_detail_keys_verbatim():
    """可解析但无 items/results 字段 → 原样返回（保守：不重写未知形状）。"""
    content = json.dumps({"ok": True, "note": "n" * 500}, ensure_ascii=False)
    assert compact_tool_content(content, result_id="m1", keep_chars=100) == content


def test_json_array_verbatim():
    """非 dict 的合法 JSON（数组）原样返回。"""
    content = json.dumps(["x" * 100, "y" * 100], ensure_ascii=False)
    assert compact_tool_content(content, result_id="m1", keep_chars=50) == content


def test_preview_shrinks_to_one_item():
    """2 条 preview 超预算 → 收缩到 1 条。"""
    items = [f"长条目{i}" * 50 for i in range(6)]
    content = _dump(items)
    two_item = {
        "archived": True, "result_id": "m7", "count": 6,
        "meta": _META, "preview": items[:2],
    }
    one_item = {**two_item, "preview": items[:1]}
    two_len = len(json.dumps(two_item, ensure_ascii=False))
    one_len = len(json.dumps(one_item, ensure_ascii=False))
    assert one_len < two_len
    keep = two_len - 1  # 两条超预算（差 1 字符）、一条放得下
    parsed = json.loads(compact_tool_content(content, result_id="m7", keep_chars=keep))
    assert parsed["preview"] == items[:1]
    assert parsed["count"] == 6 and parsed["meta"] == _META
    assert len(json.dumps(parsed, ensure_ascii=False)) <= keep


def test_preview_shrinks_to_empty():
    """连 1 条都放不下 → preview 收缩到 []，骨架（count/meta）仍在。"""
    items = ["很长很长" * 100 for _ in range(3)]
    content = _dump(items)
    skeleton = {
        "archived": True, "result_id": "m9", "count": 3,
        "meta": _META, "preview": [],
    }
    skeleton_len = len(json.dumps(skeleton, ensure_ascii=False))
    keep = skeleton_len  # 仅骨架放得下
    parsed = json.loads(compact_tool_content(content, result_id="m9", keep_chars=keep))
    assert parsed["preview"] == []
    assert parsed["count"] == 3 and parsed["meta"] == _META
    assert parsed["archived"] is True


def test_results_key_also_archived():
    """results 键（kb_search 形状）同样被压缩计数。"""
    content = json.dumps(
        {"meta": _META, "results": [f"条款{i}" * 30 for i in range(4)]},
        ensure_ascii=False,
    )
    parsed = json.loads(compact_tool_content(content, result_id="m3", keep_chars=400))
    assert parsed["count"] == 4
    assert parsed["preview"][0].startswith("条款0")
    assert len(json.dumps(parsed, ensure_ascii=False)) <= 400


def test_input_content_not_mutated():
    content = _dump(["条目"] * 100)
    before = content
    compact_tool_content(content, result_id="m1", keep_chars=100)
    assert content == before  # str 不可变，防御性断言


# ---- trim_orphan_tool_messages：孤立 tool 行协议守卫（23 §1.3）----


def _m(role: str, content: str = "", seq: int = 1) -> dict:
    return {"role": role, "content": content}


def test_trim_drops_leading_tool_rows_only():
    msgs = [
        _m("tool", "孤立1"), _m("tool", "孤立2"),
        _m("assistant", ""), _m("tool", "配对行"), _m("user", "q"),
    ]
    out = trim_orphan_tool_messages(msgs)
    assert out[0]["role"] == "assistant"
    assert len(out) == 3  # 只丢开头连续的 tool 行，中间配对 tool 行不动


def test_trim_noop_when_window_normal():
    msgs = [_m("user", "q"), _m("tool", "t")]
    assert trim_orphan_tool_messages(msgs) == msgs


def test_trim_all_tool_rows_returns_empty():
    assert trim_orphan_tool_messages([_m("tool"), _m("tool")]) == []


# ---- normalize / tool_name_index（23 D2/D5）----


def test_normalize_tool_result_mode():
    assert normalize_tool_result_mode(TOOL_RESULT_MODE_FULL) == TOOL_RESULT_MODE_FULL
    assert normalize_tool_result_mode(TOOL_RESULT_MODE_COMPACT) == TOOL_RESULT_MODE_COMPACT
    assert normalize_tool_result_mode(None) == TOOL_RESULT_MODE_FULL
    assert normalize_tool_result_mode("bogus") == TOOL_RESULT_MODE_FULL
    assert normalize_tool_result_mode("COMPACT") == TOOL_RESULT_MODE_FULL  # 大小写敏感，非法回退


def _msg(role: str, content: str = "", *, tool_calls=None, tool_call_id=None, seq=1):
    from app.schemas.conversation import Message

    return Message(
        role=role,  # type: ignore[arg-type]
        content=content,
        tool_calls=tool_calls,
        tool_call_id=tool_call_id,
        id=seq, session_id="s", seq=seq,
        created_at=datetime.now(UTC),
    )


def test_tool_name_index_pairs_assistant_calls():
    history = [
        _msg("assistant", "", tool_calls=[
            {"id": "c1", "function": {"name": "timetable_query"}},
            {"id": "k1", "function": {"name": "kb_search"}},
        ], seq=1),
        _msg("tool", tool_call_id="c1", seq=2),
        _msg("tool", tool_call_id="k1", seq=3),
    ]
    index = tool_name_index(history)
    assert index == {"c1": "timetable_query", "k1": "kb_search"}
    assert "k1" in index and "kb_search" in COMPACT_EXEMPT_TOOLS  # 豁免配对成立


def test_tool_name_index_ignores_non_assistant_and_malformed():
    history = [
        _msg("tool", tool_call_id="x1", seq=1),  # tool 行自身不产映射
        _msg("assistant", "", tool_calls=[
            {"id": "", "function": {"name": "no_id"}},   # 无 id 跳过
            {"id": "c2"},                                 # 无 function 跳过
        ], seq=2),
        _msg("user", "q", seq=3),
    ]
    assert tool_name_index(history) == {}
