// 对话会话状态（Pinia）：解决「路由切换即销毁整场对话」与「流不随组件卸载中止」。
// - messages/sessionId/streaming 全部收口在 store：切到提醒页再回来，会话与流式进度原样保留；
// - 流的生命周期挂在 store 而非组件：卸载 ChatView 不产生泄漏（回调只触达 store 中的回合对象）；
// - token 帧按 ~50ms 批量 flush：逐帧 turn.content += delta 会让流式渲染 O(n²)，缓冲后合并。

import { ref, watch } from 'vue';
import { defineStore } from 'pinia';

import { fetchSessionMessages } from '@/api/sessions';
import { streamChat } from '@/api/sse';
import type { ChatTurn, SSEEvent, ThinkingData } from '@/types/agent';

const FLUSH_INTERVAL_MS = 50;
// 刷新断链保护：done 帧回传的 session_id 存 sessionStorage，
// 刷新后下一句话仍续上同一后端会话（关闭浏览器后的历史恢复走 22 号 /agent/sessions）
const SESSION_KEY = 'wagent.chat.sessionId';

// 回合自增稳定 id（v-for :key 用，避免依赖数组下标）
let seqCounter = 0;

const SOURCE_LABELS: Record<string, string> = {
  edu_system: '教务系统',
  library_ils: '图书馆',
  card_system: '一卡通',
  cache: '缓存',
  internal: '内部',
};

/** 流式 flush 上下文：token 走缓冲，终态前调用方负责 flush。 */
export interface EventCtx {
  buffer: (delta: string) => void;
  flush: () => void;
}

/**
 * 纯 reducer：SSE 帧 → 回合状态（token 拼接、blocked/工单号、error 终态）。
 * 副作用隔离：done 帧的 session_id 经返回值交由调用方落盘，本函数零 IO、可直接单测。
 * 返回 undefined 表示无会话 id 更新。
 */
export function reduceEvent(turn: ChatTurn, ev: SSEEvent, ctx: EventCtx): string | undefined {
  switch (ev.type) {
    case 'thinking': {
      turn.events.push({ kind: 'thinking', phase: ev.data.phase });
      return undefined;
    }
    case 'tool_call': {
      turn.events.push({ kind: 'tool_call', tool: ev.data.tool, callId: ev.data.call_id });
      return undefined;
    }
    case 'tool_result': {
      // 按 call_id 配对合并进对应 tool_call（同一次调用不再渲染两行）
      const d = ev.data;
      const pending = [...turn.events]
        .reverse()
        .find((e) => e.kind === 'tool_call' && e.callId === d.call_id);
      if (pending) {
        pending.ok = d.ok;
        pending.meta = d.meta;
        pending.error = d.error;
        return undefined;
      }
      turn.events.push({
        kind: 'tool_result',
        tool: d.tool,
        ok: d.ok,
        meta: d.meta,
        error: d.error,
      });
      return undefined;
    }
    case 'token': {
      ctx.buffer(ev.data.delta);
      return undefined;
    }
    case 'done': {
      turn.blocked = ev.data.blocked;
      if (ev.data.handoff_ticket_id) turn.handoffTicketId = ev.data.handoff_ticket_id;
      return ev.data.session_id;
    }
    case 'error': {
      turn.error = ev.data.message;
      return undefined;
    }
  }
}

const TOOL_NAMES: Record<string, string> = {
  get_timetable: '查课表',
  get_grades: '查成绩',
  get_loans: '查借阅',
  renew_loan: '续借图书',
  get_card_balance: '查一卡通',
  kb_search: '检索知识库',
  reminder_subscribe: '订阅提醒',
};

const THINKING_LABELS: Record<ThinkingData['phase'], string> = {
  session_ready: '会话就绪',
  compressing: '压缩历史对话中',
  budget_exhausted: '预算耗尽，硬兜底回答',
};

export function describeEvent(ev: ChatTurn['events'][number]): string {
  if (ev.kind === 'thinking') return THINKING_LABELS[ev.phase ?? 'session_ready'];
  const name = TOOL_NAMES[ev.tool ?? ''] ?? ev.tool;
  if (ev.ok === undefined) return `调用工具：${name}…`;
  if (ev.error) return `工具失败：${name}（${ev.error}）`;
  return `工具完成：${name}${ev.ok ? '' : '（失败）'}`;
}

export function sourceLabel(source: string): string {
  return SOURCE_LABELS[source] ?? source;
}

export const useChatStore = defineStore('chat', () => {
  const messages = ref<ChatTurn[]>([]);
  const savedSessionId = (() => {
    try {
      return sessionStorage.getItem(SESSION_KEY);
    } catch {
      return null; /* 隐私模式等场景禁写时当无保存 */
    }
  })();
  const sessionId = ref<string | null>(savedSessionId); // done 帧回传后替换本地会话 id
  const streaming = ref(false);

  // session_id 变化即持久化（含 reset 置空时移除）
  watch(sessionId, (v) => {
    try {
      if (v) sessionStorage.setItem(SESSION_KEY, v);
      else sessionStorage.removeItem(SESSION_KEY);
    } catch {
      /* 禁写时静默跳过 */
    }
  });

  let aborter: AbortController | null = null;

  // 历史恢复提示（loadSession 设置；send 首行清空；reset 清空）
  const restoredNote = ref<string | null>(null);
  // 恢复 in-flight 守卫（22 v1.3）：快速连点不同历史条目时只放行第一个 fetch，
  // 杜绝「最后完成者胜出」的载荷覆盖竞态；与 streaming 同型暴露给视图做加载态
  const restoring = ref(false);

  /** 登出/换人时清空本地会话并中止进行中的流。 */
  function reset(): void {
    aborter?.abort();
    aborter = null;
    messages.value = [];
    sessionId.value = null;
    streaming.value = false;
    restoredNote.value = null;
  }

  function abort(): void {
    aborter?.abort();
  }

  async function send(content: string): Promise<void> {
    if (streaming.value || !content.trim()) return;
    restoredNote.value = null;

    messages.value.push({ role: 'user', content, events: [], blocked: false, seq: ++seqCounter });
    // 推入 reactive 数组即被深代理；从数组重读拿到代理引用再持有（裸引用写入不触发视图）
    messages.value.push({
      role: 'assistant',
      content: '',
      events: [],
      blocked: false,
      seq: ++seqCounter,
    });
    const turn = messages.value[messages.value.length - 1];

    // token 缓冲：50ms 批量合并，避免逐帧全量重渲染
    let pending = '';
    let timer: ReturnType<typeof setTimeout> | null = null;
    const flush = (): void => {
      if (pending) {
        turn.content += pending;
        pending = '';
      }
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
    };
    const buffer = (delta: string): void => {
      pending += delta;
      if (!timer) timer = setTimeout(() => ((timer = null), flush()), FLUSH_INTERVAL_MS);
    };

    streaming.value = true;
    aborter = new AbortController();
    try {
      await streamChat(
        { session_id: sessionId.value, content },
        (ev) => {
          const sid = reduceEvent(turn, ev, { buffer, flush });
          if (sid) sessionId.value = sid;
        },
        aborter.signal,
      );
    } catch (e) {
      flush();
      if (e instanceof DOMException && e.name === 'AbortError') {
        turn.content += '\n（已停止生成）';
      } else {
        turn.error = e instanceof Error ? e.message : '请求失败';
      }
    } finally {
      flush();
      streaming.value = false;
      aborter = null;
    }
  }

  /**
   * 加载历史会话（22 D2/D6/D7）。关键点全在顺序上：
   * 流中禁切 → 先 fetch（失败向上抛，现场不动）→ fetch 回来后二次检查
   * streaming（等待期间用户可能开流）→ aborter 清理 → 灌入回放 → sessionId 接管/置空。
   */
  async function loadSession(id: string): Promise<void> {
    if (streaming.value || restoring.value) return;
    restoring.value = true;
    try {
      const detail = await fetchSessionMessages(id);
      if (streaming.value) return; // fetch 期间用户开流：丢弃载荷（finally 复位）
      aborter?.abort();
      aborter = null;
      messages.value = detail.messages.map((m) => ({
        role: m.role,
        content: m.content,
        events: [], // D5：tool 行不回放，过程事件不可重建
        blocked: false, // blocked 仅存在于 SSE done 帧，恢复态不回放
        seq: ++seqCounter, // 前端自增稳定 id，与后端 seq 解耦
      }));
      // D6：active 续用原 id；expired 置 null——下一条消息走后端静默新建语义
      sessionId.value = detail.status === 'active' ? detail.session_id : null;
      const parts: string[] = [];
      if (detail.compressed) parts.push('更早的历史已由后端压缩为摘要');
      if (detail.status !== 'active') parts.push('会话已过期，发送新消息将开启新会话');
      restoredNote.value = `已恢复历史会话${parts.length ? `（${parts.join('；')}）` : ''}`;
    } finally {
      restoring.value = false;
    }
  }

  return {
    messages,
    sessionId,
    streaming,
    restoring,
    restoredNote,
    send,
    abort,
    reset,
    loadSession,
  };
});
