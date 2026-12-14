"""对话循环主体（M2）：会话准备 → 红线门 → 压缩 → Agent Loop → 收尾。

设计原则（设计文档 03 §2.1）：
- P1 单一入口：``run()`` 是编排层唯一合法入口，所有对话过同一套
  红线/预算/审计/所有者校验；
- P2 依赖倒置：LLM 以 Protocol 声明（events.py），单测注入 ``FakeLLM``；
- P4 确定性优先：红线、熔断、压缩触发、写确认放行全是确定性代码路径
  （资产在 guardrail_assets.py，压缩在 summarize.py）；
- P6 参数不可信：LLM 生成的工具参数中的身份/授权/幂等字段一律剥离，
  值由服务端注入。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import date
from functools import partial
from typing import Any

from ..config import Settings
from ..conversation import SessionExpired, SessionNotFound, SessionStore
from ..guardrail import GuardrailResult, check_redlines
from ..logging_util import get_logger, get_trace_id, set_trace_id, write_audit
from ..obs import metrics as obs_metrics
from ..prompts import PROMPT_VERSION, SYSTEM_PROMPT
from ..schemas import HandoffCreateParams, MessageIn
from ..schemas.conversation import Message
from ..security import make_idempotency_key
from ..tools import ToolContext, ToolRegistry
from ..tools.base import _mask_args
from .context import (
    COMPACT_EXEMPT_TOOLS,
    TOOL_RESULT_MODE_COMPACT,
    compact_tool_content,
    normalize_tool_result_mode,
    tool_name_index,
    trim_orphan_tool_messages,
)
from .context import (
    result_digest as _result_digest,  # 23：自 context 迁入，别名保持调用方不变
)
from .events import Event, EventType, LLMChunk, LLMClient, LLMUsage, ToolCallRequest
from .guardrail_assets import (
    BLOCKED_REPLY_TEMPLATES,
    HARD_FUSE_SCRIPT,
    LLM_EXCLUDED_TOOLS,
    R5_LIFELINE_SCRIPT,
    REDLINE_OWNER,
    REDLINE_PRIORITY,
    RENEW_CONFIRM_KEYWORDS,
    RENEW_TOOL_NAME,
)
from .summarize import compress_or_degrade

logger = get_logger("orchestrator")

# 系统提示词唯一真源在 prompts.py（版本化，评测按 PROMPT_VERSION 归因）；
# 此处保留别名，现有测试与调用方不感知迁移。
DEFAULT_SYSTEM_PROMPT = SYSTEM_PROMPT

# 星期中文映射（05 §6.3 遗留项①：当前日期注入的换算辅助）
_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


class LLMStreamFailure(Exception):
    """主循环 LLM 流式请求失败（F6：首请求失败 → llm_unavailable 终态）。"""


def _split_script(text: str, size: int = 40) -> list[str]:
    """固定话术按 ~40 字分片为 token 事件。"""
    return [text[i : i + size] for i in range(0, len(text), size)]


def _call_to_dict(call: ToolCallRequest) -> dict[str, Any]:
    """ToolCallRequest → OpenAI tool_calls 元素（落库/回填消息用）。"""
    return {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": call.arguments},
    }


def _find_last_renew_call(
    history: list[Message], scan: int = 10
) -> dict[str, Any] | None:
    """扫描历史尾部，找最近一次落库的 ``library_renew`` 调用参数（预览轮证据）。

    返回解析后的 arguments dict；无证据返回 None。解析失败继续向前找。
    """
    for m in reversed(history[-scan:]):
        if m.role != "assistant" or not m.tool_calls:
            continue
        for tc in reversed(m.tool_calls):
            fn = tc.get("function", {}) if isinstance(tc, dict) else {}
            if fn.get("name") == RENEW_TOOL_NAME:
                try:
                    parsed = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    return parsed
    return None


class Orchestrator:
    """M2 编排核心。请求级实例（registry.services 内含请求级 db 会话），
    由子任务 4 的 FastAPI 依赖注入构造。"""

    def __init__(
        self,
        store: SessionStore,
        registry: ToolRegistry,
        llm: LLMClient,
        *,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        settings: Settings | None = None,
    ) -> None:
        self.store = store
        self.registry = registry
        self.llm = llm
        self.system_prompt = system_prompt
        self.settings = settings or store.settings
        # 上下文工程开关（23 §3.4 D5）：装配期解析一次，非法值回退 full
        self.tool_result_mode = normalize_tool_result_mode(
            self.settings.orchestrator_tool_result_mode
        )

    # ---- 唯一公开入口 ----

    async def run(
        self,
        student_id: str,
        user_input: str,
        session_id: str | None = None,
    ) -> AsyncIterator[Event]:
        """对话主入口。``student_id`` 由 API 层 JWT 注入传入；
        ``session_id`` 为空/失效/所有者不匹配时自动新建并在 done 事件回传。"""
        trace_id = set_trace_id()
        try:
            session = await self._ensure_session(student_id, session_id)
            yield self._emit(EventType.THINKING, {"phase": "session_ready"}, session)

            # ---- F2 红线门（LLM 零参与的确定性路径）----
            gr = check_redlines(user_input)
            if gr.hit:
                async for ev in self._redline_block(
                    student_id, session, user_input, gr, trace_id
                ):
                    yield ev
                return

            # ---- F3 历史与压缩（显式探测窗口，防"永不触发"）----
            await self.store.append(
                session.session_id,
                MessageIn(role="user", content=user_input, trace_id=trace_id),
            )
            probe = await self.store.load_history(
                session.session_id,
                limit=self.settings.orchestrator_history_fetch_limit,
            )
            history = probe
            compressed = False
            if len(probe) > self.settings.session_history_limit:
                yield self._emit(EventType.THINKING, {"phase": "compressing"}, session)
                # 摘要器上下文与主循环同源序列化（compact 模式下摘要器同样
                # 不需要完整 payload，D3；full 模式保持原样逐字节不变）
                compress_serializer = (
                    partial(
                        self._history_to_openai,
                        tool_names=tool_name_index(probe),
                        settings=self.settings,
                    )
                    if self.tool_result_mode == TOOL_RESULT_MODE_COMPACT
                    else self._to_openai
                )
                compressed = await compress_or_degrade(
                    store=self.store,
                    llm=self.llm,
                    settings=self.settings,
                    student_id=student_id,
                    session=session,
                    probe=probe,
                    trace_id=trace_id,
                    to_openai=compress_serializer,
                )
                if compressed:
                    # 压缩成功后重载（此时活跃 = 摘要 + 最近 6 条 ≈ 7 条）
                    history = await self.store.load_history(session.session_id)
                # 失败降级：以 probe 为上下文继续（最近 60 条，必含本轮 user 消息）

            # ---- F4/F5 Agent Loop（含熔断状态机）----
            messages = self._build_llm_messages(history)
            async for ev in self._agent_loop(
                student_id, session, messages, user_input, history,
                trace_id, compressed,
            ):
                yield ev
        except SessionExpired:
            # 双保险：ensure 之后的竞态过期 → 提示重试
            yield self._emit(
                EventType.ERROR,
                {"code": "storage_error", "message": "会话已过期，请重新发起"},
                None,
            )
        except LLMStreamFailure:
            # F6 llm_unavailable：主循环首请求即失败（本轮 user 消息已落库）
            logger.exception("llm_first_request_failed")
            # O2 打点：LLM 流失败计数（告警数据源，见文档 20 §5.2）。
            obs_metrics.inc_llm_stream_error()
            yield self._emit(
                EventType.ERROR,
                {"code": "llm_unavailable", "message": "AI 服务暂时不可用，请稍后重试"},
                None,
            )
        except Exception:
            logger.exception("orchestrator_failed")
            yield self._emit(
                EventType.ERROR,
                {"code": "internal", "message": "服务暂时不可用，请稍后重试"},
                None,
            )

    # ---- F1 会话准备 + 所有者校验（P0-2）----

    async def _ensure_session(self, student_id: str, session_id: str | None):
        """session_id 为空/不存在/过期/所有者不匹配 → 静默新建。

        不匹配时与"不存在"走完全相同路径（不泄露会话存在性，抵抗枚举探测），
        但留 ``owner_mismatch`` 审计。
        """
        if session_id:
            conv = None
            try:
                conv = await self.store.get(session_id)
            except (SessionNotFound, SessionExpired):
                conv = None  # 落到下方新建
            if conv is not None:
                if conv.student_id != student_id:
                    # 越权尝试是安全事件，必须留痕；审计失败不阻断。
                    try:
                        await write_audit(
                            self.store.db,
                            action="owner_mismatch",
                            student_id=student_id,
                            session_id=session_id,
                            args_digest={"requested": session_id},
                            result="rejected",
                        )
                    except Exception:
                        logger.exception("owner_mismatch_audit_failed")
                else:
                    return conv  # 唯一合法的"续用"路径
        return await self.store.create(student_id)

    # ---- F2 红线拦截 + 转人工工单 ----

    async def _redline_block(
        self,
        student_id: str,
        session,
        user_input: str,
        gr: GuardrailResult,
        trace_id: str,
    ) -> AsyncIterator[Event]:
        """命中红线：固定话术 + handoff 工单 + 审计，全部确定性代码。

        动作顺序（设计文档 F2）：① user + 拦截话术先落库——被拦截的对话
        仍是完整会话，工单失败也不丢危机输入；② 工单创建（失败不阻断
        话术输出，仅影响 ticket 回传）；③ 审计；④ token + done。
        """
        # 混合命中时路由取最高危规则：guardrail 按字典序收集，rules[0]
        # 恒为低危（R1）；生命优先必须按 R5 路由，否则危机工单被降级。
        rule = "R5_生命优先" if gr.life_priority else gr.rules[0]
        if gr.life_priority:
            template = R5_LIFELINE_SCRIPT
        else:
            template = BLOCKED_REPLY_TEMPLATES.get(rule, BLOCKED_REPLY_TEMPLATES["R1_终局性结论"])

        msgs = await self.store.append_many(
            session.session_id,
            [
                MessageIn(role="user", content=user_input, trace_id=trace_id),
                MessageIn(role="assistant", content=template, trace_id=trace_id),
            ],
        )

        ctx = self._make_ctx(student_id, session)
        ticket = None
        ticket_error: str | None = None
        try:
            ticket = await self.registry.dispatch(
                "handoff_create",
                ctx,
                HandoffCreateParams(
                    student_id=student_id,  # 服务端以 ctx 覆盖（R1.2）
                    session_id=session.session_id,
                    user_question=user_input,
                    hit_rules=gr.rules,
                    agent_response_log=template,
                    suggested_owner=REDLINE_OWNER.get(rule),
                    priority=REDLINE_PRIORITY[rule],
                ),
            )
        except Exception as exc:
            # P5：每个分支都有用户可见出口——工单失败不阻断话术输出
            ticket_error = str(exc) or exc.__class__.__name__
            logger.exception("handoff_dispatch_failed")

        yield self._emit(
            EventType.TOOL_CALL,
            {
                "tool": "handoff_create",
                "call_id": f"handoff_{trace_id}",
                "args_digest": {"hit_rules": gr.rules, "priority": REDLINE_PRIORITY[rule].value},
                "seq": 0,
            },
            session,
        )
        result_data: dict[str, Any] = {
            "tool": "handoff_create",
            "call_id": f"handoff_{trace_id}",
            "ok": ticket is not None,
        }
        if ticket is not None:
            result_data["meta"] = ticket.meta.model_dump(mode="json")
            result_data["result_digest"] = {"ticket_id": ticket.id}
        else:
            result_data["error"] = ticket_error
        yield self._emit(EventType.TOOL_RESULT, result_data, session)

        try:
            await write_audit(
                self.store.db,
                action="redline_block",
                student_id=student_id,
                session_id=session.session_id,
                args_digest={"hit_rules": gr.rules},
                result="blocked",
            )
        except Exception:
            logger.exception("redline_audit_failed")

        # O1 打点（文档 20 §五）：红线规则维度逐条累计 + 轮三态（blocked），
        # 与审计同位；未启用时 no-op 零开销。
        for rule in gr.rules:
            obs_metrics.inc_redline(rule)
        obs_metrics.inc_chat_turn(blocked=True, fused=False)

        for piece in _split_script(template):
            yield self._emit(EventType.TOKEN, {"delta": piece}, session)
        yield self._emit(
            EventType.DONE,
            {
                "session_id": session.session_id,
                "assistant_message_id": msgs[1].id,
                "compressed": False,
                "tool_iterations": 0,
                "budget_exhausted": False,
                "blocked": True,
                "handoff_ticket_id": ticket.id if ticket is not None else None,
            },
            session,
        )

    # ---- F4 工具路由主循环 ----

    async def _agent_loop(
        self,
        student_id: str,
        session,
        messages: list[dict],
        user_input: str,
        history: list[Message],
        trace_id: str,
        compressed: bool,
    ) -> AsyncIterator[Event]:
        """Agent Loop + 熔断状态机（F5）：fused 置位后永不清零。"""
        ctx = self._make_ctx(student_id, session)
        used = 0
        fused = False
        usage_total: dict[str, int] = {}  # 23 D4：本轮各请求 usage 累计（终块计量）
        while True:
            if fused:
                # ---- 收尾请求：至多一次，不带 tools；幻觉 tool_calls 一律忽略 ----
                yield self._emit(
                    EventType.THINKING, {"phase": "budget_exhausted"}, session
                )
                text = ""
                try:
                    async for chunk in self.llm.stream(messages, tools=None):
                        if chunk.delta:
                            text += chunk.delta
                            yield self._emit(
                                EventType.TOKEN, {"delta": chunk.delta}, session
                            )
                        self._acc_usage(usage_total, chunk.usage)
                except Exception:
                    # ③ 硬兜底：固定文案分片为 token 事件
                    logger.exception("fuse_finalize_failed")
                    text = HARD_FUSE_SCRIPT
                    for piece in _split_script(text):
                        yield self._emit(EventType.TOKEN, {"delta": piece}, session)
                final_msg = await self._finalize(session, text, trace_id)
                await self._audit_turn_complete(
                    student_id, session, trace_id,
                    tools_used=used, compressed=compressed, budget_exhausted=True,
                    usage=usage_total or None,
                )
                yield self._emit(
                    EventType.DONE,
                    {
                        "session_id": session.session_id,
                        "assistant_message_id": final_msg.id,
                        "compressed": compressed,
                        "tool_iterations": used,
                        "budget_exhausted": True,
                        "blocked": False,
                    },
                    session,
                )
                return

            # 非 fused 期间始终携带工具表；超限由批级原子拒绝统一判定
            # （拒绝即熔断：used==budget 时任何新批必然 6+1>6 → 拒绝 → fused）
            tools = self._llm_tools()

            final: LLMChunk | None = None
            text = ""
            try:
                async for chunk in self.llm.stream(messages, tools=tools):
                    if chunk.delta:
                        text += chunk.delta
                        yield self._emit(EventType.TOKEN, {"delta": chunk.delta}, session)
                    self._acc_usage(usage_total, chunk.usage)
                    final = chunk
            except Exception as exc:
                if used == 0:
                    # F6 llm_unavailable：主循环首请求即失败且非 FUSED 收尾
                    raise LLMStreamFailure("llm_first_request_failed") from exc
                raise
            if final is not None and final.tool_calls:
                batch = final.tool_calls
                if used + len(batch) > self.settings.orchestrator_tool_budget:
                    # ① 批级原子拒绝 → 拒绝即置位 fused（消除"拒绝后仍带工具表重试"）
                    new_msgs = await self._reject_batch(session, batch, trace_id)
                    messages = messages + [self._to_openai(m) for m in new_msgs]
                    try:
                        await write_audit(
                            self.store.db,
                            action="budget_exhausted",
                            student_id=student_id,
                            session_id=session.session_id,
                            args_digest={"used": used, "rejected": len(batch)},
                            result="fused",
                        )
                    except Exception:
                        logger.exception("budget_audit_failed")
                    fused = True
                    continue  # 下一轮进收尾分支（不再带 tools）

                assistant_in = MessageIn(
                    role="assistant",
                    content=text,
                    tool_calls=[_call_to_dict(c) for c in batch],
                    trace_id=trace_id,
                )
                tool_msgs: list[MessageIn] = []
                for call in batch:
                    ev_call, ev_result, result_msg = await self._dispatch_one(
                        ctx, call, session, user_input, history,
                        used + len(tool_msgs), trace_id,
                    )
                    yield ev_call
                    yield ev_result
                    tool_msgs.append(result_msg)
                # 中间消息即时落库（断线安全 + F4b 跨轮确认查证有据可依）
                await self.store.append_many(
                    session.session_id, [assistant_in, *tool_msgs]
                )
                messages = messages + [
                    self._to_openai(assistant_in),
                    *(self._to_openai(m) for m in tool_msgs),
                ]
                used += len(batch)
                continue
            # 纯文本 → 正常收尾
            final_msg = await self._finalize(session, text, trace_id)
            await self._audit_turn_complete(
                student_id, session, trace_id,
                tools_used=used, compressed=compressed, budget_exhausted=False,
                usage=usage_total or None,
            )
            yield self._emit(
                EventType.DONE,
                {
                    "session_id": session.session_id,
                    "assistant_message_id": final_msg.id,
                    "compressed": compressed,
                    "tool_iterations": used,
                    "budget_exhausted": False,
                    "blocked": False,
                },
                session,
            )
            return

    async def _reject_batch(
        self, session, batch: list[ToolCallRequest], trace_id: str
    ) -> list[MessageIn]:
        """被拒批的协议配对消息（难点 3）：每个 tool_call 一条"未执行"回填。"""
        assistant_in = MessageIn(
            role="assistant",
            content="",
            tool_calls=[_call_to_dict(c) for c in batch],
            trace_id=trace_id,
        )
        reason = f"未执行：已达单轮工具调用上限（{self.settings.orchestrator_tool_budget} 次）"
        tool_msgs = [
            MessageIn(role="tool", content=reason, tool_call_id=c.id, trace_id=trace_id)
            for c in batch
        ]
        await self.store.append_many(session.session_id, [assistant_in, *tool_msgs])
        return [assistant_in, *tool_msgs]

    async def _dispatch_one(
        self,
        ctx: ToolContext,
        call: ToolCallRequest,
        session,
        user_input: str,
        history: list[Message],
        seq: int,
        trace_id: str,
    ) -> tuple[Event, Event, MessageIn]:
        """单次工具调用：解析 → 参数净化 → dispatch → 事件对 + 回填消息。

        任何失败（JSON 解析 / 校验 / 工具异常）都不中断循环，
        回填 ``{role: tool, content: "调用失败：<原因>"}`` 让 LLM 转述（F4-6）。
        """
        call_event = self._emit(
            EventType.TOOL_CALL,
            {"tool": call.name, "call_id": call.id, "seq": seq},
            session,
        )
        try:
            args = json.loads(call.arguments)
            if not isinstance(args, dict):
                raise ValueError("arguments 必须是 JSON 对象")
        except (json.JSONDecodeError, ValueError) as exc:
            # 失败路径同样携带 args_digest（协议 §2.3）；不可解析时只放
            # 标记不放原文——原文可能含模型伪造的他人身份字段（P6）
            call_event.data["args_digest"] = {"parse": "failed"}
            return (
                call_event,
                self._tool_failure_event(call, session, f"arguments 解析失败：{exc}"),
                MessageIn(
                    role="tool",
                    content=f"调用失败：arguments 解析失败：{exc}",
                    tool_call_id=call.id,
                    trace_id=trace_id,
                ),
            )

        # P6 参数净化：身份字段一律剥离后由服务端注入（R1.2 闭环）
        args.pop("student_id", None)
        args["student_id"] = ctx.student_id

        # F4b 写门禁：写工具的授权/幂等字段由服务端决定，模型自填无效
        if call.name == RENEW_TOOL_NAME:
            barcodes = args.get("barcodes") or []
            args.pop("confirmed", None)
            args.pop("idempotency_key", None)
            args["confirmed"] = self._renew_gate(user_input, history, barcodes)
            args["idempotency_key"] = make_idempotency_key(
                ctx.session_id or "", barcodes, date.today().isoformat()
            )
            if args["confirmed"]:
                logger.info(
                    "renew_gate_passed",
                    barcodes=len(barcodes),
                )
            else:
                logger.info("renew_gate_blocked", barcodes=len(barcodes))

        try:
            result = await self.registry.dispatch(call.name, ctx, args)
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            call_event.data["args_digest"] = _mask_args(args)
            return (
                call_event,
                self._tool_failure_event(call, session, reason),
                MessageIn(
                    role="tool",
                    content=f"调用失败：{reason}",
                    tool_call_id=call.id,
                    trace_id=trace_id,
                ),
            )

        dumped = result.model_dump(mode="json")
        result_event = self._emit(
            EventType.TOOL_RESULT,
            {
                "tool": call.name,
                "call_id": call.id,
                "ok": True,
                "meta": dumped.get("meta"),
                "result_digest": _result_digest(dumped),
            },
            session,
        )
        # 事件流只发摘要级结果，明细由 LLM 最终回答转述
        call_event.data["args_digest"] = _mask_args(args)
        return (
            call_event,
            result_event,
            MessageIn(
                role="tool",
                content=json.dumps(dumped, ensure_ascii=False),
                tool_call_id=call.id,
                trace_id=trace_id,
            ),
        )

    def _tool_failure_event(self, call: ToolCallRequest, session, reason: str) -> Event:
        return self._emit(
            EventType.TOOL_RESULT,
            {
                "tool": call.name,
                "call_id": call.id,
                "ok": False,
                "error": reason,
            },
            session,
        )

    # ---- F4b 写操作确认门禁（纯函数 + 历史查证，P4 确定性）----

    def _renew_gate(
        self, user_input: str, history: list[Message], barcodes: list[str]
    ) -> bool:
        """三重校验：预览痕迹 + 用户确认词 + 条码绑定。任一不满足 → False。

        ① 历史痕迹：会话尾部存在落库的 ``library_renew`` tool_calls（预览轮证据）；
        ② 用户显式确认：本轮 user_input 命中确认关键词；
        ③ 操作内容绑定：本轮 barcodes 与预览轮完全一致（防"确认 A 执行 B"）。
        """
        preview_args = _find_last_renew_call(history)
        if preview_args is None:
            return False  # ① 无预览轮证据（首轮就执行 = 无中生有）
        if not any(k in user_input for k in RENEW_CONFIRM_KEYWORDS):
            return False  # ② 用户未显式确认
        return set(preview_args.get("barcodes") or []) == set(barcodes)  # ③

    # ---- F6 收尾 ----

    async def _finalize(self, session, text: str, trace_id: str) -> Message:
        """最终 assistant 消息落库。宁缺半截：text 为空也落一条占位。"""
        return await self.store.append(
            session.session_id,
            MessageIn(role="assistant", content=text, trace_id=trace_id),
        )

    async def _audit_turn_complete(
        self,
        student_id: str,
        session,
        trace_id: str,
        *,
        tools_used: int,
        compressed: bool,
        budget_exhausted: bool,
        usage: dict[str, int] | None = None,
    ) -> None:
        """对话收尾审计（任务 17 前置的归因闭环）。

        一轮对话落一条 ``turn_complete``：trace_id 定位消息轨迹（与
        conversation_message.trace_id 同源），prompt_version × llm_model
        定位"哪版提示词 × 哪个模型"产生了这轮行为；工具调用明细由
        tools/base.py 各自留痕，此处只做轮级汇总。审计失败不阻断收尾。
        ``usage``（文档 23 D4）：本轮各请求 token 计量累计，端点未回
        usage 尾块时为 None（计量口径如实缺省，不冒充 0）。
        """
        # O1 打点：轮三态（正常完成 / 熔断 fused），贴审计同位。
        obs_metrics.inc_chat_turn(blocked=False, fused=budget_exhausted)
        args_digest: dict[str, Any] = {
            "trace_id": trace_id,
            "tools_used": tools_used,
            "compressed": compressed,
            "budget_exhausted": budget_exhausted,
        }
        if usage:
            args_digest["usage"] = usage
        try:
            await write_audit(
                self.store.db,
                action="turn_complete",
                student_id=student_id,
                session_id=session.session_id,
                args_digest=args_digest,
                result="ok",
                prompt_version=PROMPT_VERSION,
                llm_model=self.settings.llm_model,
            )
        except Exception:
            logger.exception("turn_complete_audit_failed")

    @staticmethod
    def _acc_usage(total: dict[str, int], usage: LLMUsage | None) -> None:
        """usage 累计（None 恒跳过——未计量不冒充 0；cached_tokens 缺省不出键）。"""
        if usage is None:
            return
        total["prompt_tokens"] = total.get("prompt_tokens", 0) + usage.prompt_tokens
        total["completion_tokens"] = (
            total.get("completion_tokens", 0) + usage.completion_tokens
        )
        if usage.cached_tokens is not None:
            total["cached_tokens"] = total.get("cached_tokens", 0) + usage.cached_tokens

    # ---- 辅助 ----

    def _llm_tools(self) -> list[dict]:
        """暴露给 LLM 的工具表：剔除编排层确定性路径专用的工具（F4b）。"""
        return [
            t
            for t in self.registry.openai_tools()
            if t["function"]["name"] not in LLM_EXCLUDED_TOOLS
        ]

    def _make_ctx(self, student_id: str, session) -> ToolContext:
        return ToolContext(
            student_id=student_id,
            services=self.registry.services,
            session_id=session.session_id,
            channel=session.channel,
        )

    def _emit(self, type_: EventType, data: dict[str, Any], session) -> Event:
        return Event(
            type=type_,
            data=data,
            session_id=session.session_id if session is not None else None,
            trace_id=get_trace_id(),
        )

    def _to_openai(self, m: MessageIn) -> dict[str, Any]:
        """MessageIn → OpenAI Chat Completions 消息元素。"""
        if m.role == "assistant" and m.tool_calls:
            return {
                "role": "assistant",
                "content": m.content or "",
                "tool_calls": m.tool_calls,
            }
        if m.role == "tool":
            return {
                "role": "tool",
                "tool_call_id": m.tool_call_id,
                "content": m.content,
            }
        return {"role": m.role, "content": m.content}

    def _build_llm_messages(self, history: list[Message]) -> list[dict]:
        """上下文组装：system prompt 永远第一，摘要紧随其后，其余按 seq 原序。

        system prompt 尾部每轮动态拼入当前日期（05 §6.3 遗留项①）：模型
        无时钟感，缺日期时"明天"会落到训练截止附近——相对日期类查询
        全错是正确性问题而非幻觉，必须由编排层在组装时注入。

        历史 tool 行按 ``orchestrator_tool_result_mode`` 分派（23 §1.3）：
        ``compact`` 走预算制压缩（archived 骨架 + preview，meta 保留，
        kb_search 豁免）；``full``（默认）原样——零行为变化。组装出口对
        非 system 段调用 ``trim_orphan_tool_messages``：窗口按条数取尾部
        不看角色，首条可能是父 assistant 在窗口外的孤立 tool 行，严格
        OpenAI 端点会 400——协议守卫对两种模式都生效。
        """
        today = date.today()
        date_line = (
            f"当前日期：{today.isoformat()}（{_WEEKDAY_CN[today.weekday()]}）。"
            "用户提到的相对日期（今天/明天/下周等）一律以此为准换算。"
        )
        messages: list[dict] = [
            {"role": "system", "content": f"{self.system_prompt}\n\n{date_line}"}
        ]
        for m in history:
            if m.is_summary:
                messages.append({"role": "system", "content": m.content})
        if self.tool_result_mode == TOOL_RESULT_MODE_COMPACT:
            tool_names = tool_name_index(history)
            body = [
                self._history_to_openai(m, tool_names=tool_names, settings=self.settings)
                for m in history
                if not m.is_summary
            ]
        else:
            body = [self._to_openai(m) for m in history if not m.is_summary]
        messages.extend(trim_orphan_tool_messages(body))
        return messages

    def _history_to_openai(
        self,
        m: Message,
        *,
        tool_names: dict[str, str],
        settings: Settings,
    ) -> dict[str, Any]:
        """历史消息 → OpenAI 元素；tool 行按开关压缩明细（23 §1.3）。

        压缩豁免配对：tool 行本身不带工具名，按 ``tool_call_id`` 在
        ``tool_names``（assistant.tool_calls 扫描映射）里查工具名，
        ``COMPACT_EXEMPT_TOOLS``（kb_search）原样保留（D2 引用来源）；
        配对不到工具名的行保守压缩（有明细键才动，见 compact_tool_content）。
        """
        if m.role == "tool" and tool_names.get(m.tool_call_id or "") not in COMPACT_EXEMPT_TOOLS:
            return {
                "role": "tool",
                "tool_call_id": m.tool_call_id,
                "content": compact_tool_content(
                    m.content,
                    result_id=f"m{m.id}",
                    keep_chars=settings.orchestrator_tool_result_keep_chars,
                ),
            }
        return self._to_openai(m)
