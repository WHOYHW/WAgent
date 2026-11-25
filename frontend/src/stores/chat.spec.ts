// 对话回合状态机测试：reduceEvent 纯 reducer + chat store send 生命周期（mock SSE）
// 覆盖：token 缓冲拼接、done 回填 session_id/blocked/工单号、abort 中断、error 终态、
// loadSession 历史恢复（22 D2/D5/D6/D7）。

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';

import { fetchSessionMessages } from '@/api/sessions';
import { streamChat } from '@/api/sse';
import type { ChatTurn, SessionDetail, ToolMeta } from '@/types/agent';

import { reduceEvent, useChatStore } from './chat';

vi.mock('@/api/sse', () => ({ streamChat: vi.fn() }));
vi.mock('@/api/sessions', () => ({ fetchSessionMessages: vi.fn(), listSessions: vi.fn() }));

const mockStream = vi.mocked(streamChat);
const mockFetchMessages = vi.mocked(fetchSessionMessages);

function blankTurn(): ChatTurn {
  return { role: 'assistant', content: '', events: [], blocked: false, seq: 0 };
}

function makeCtx() {
  let buffered = '';
  const log: string[] = [];
  return {
    log,
    ctx: {
      buffer: (delta: string) => {
        buffered += delta;
        log.push(`buffer:${delta}`);
      },
      flush: () => log.push(`flush:${buffered}`),
    },
  };
}

describe('reduceEvent（纯状态机，零 IO）', () => {
  it('token 走缓冲，不直接写正文', () => {
    const turn = blankTurn();
    const { ctx, log } = makeCtx();
    expect(reduceEvent(turn, { type: 'token', data: { delta: '你' } }, ctx)).toBeUndefined();
    expect(log).toEqual(['buffer:你']);
    expect(turn.content).toBe('');
  });

  it('thinking / tool_call 记录过程事件', () => {
    const turn = blankTurn();
    const { ctx } = makeCtx();
    reduceEvent(turn, { type: 'thinking', data: { phase: 'compressing' } }, ctx);
    reduceEvent(
      turn,
      { type: 'tool_call', data: { tool: 'get_grades', call_id: 'c1', seq: 1 } },
      ctx,
    );
    expect(turn.events).toEqual([
      { kind: 'thinking', phase: 'compressing' },
      { kind: 'tool_call', tool: 'get_grades', callId: 'c1' },
    ]);
  });

  it('tool_result 按 call_id 合并进对应 tool_call（一行展示）', () => {
    const turn = blankTurn();
    const { ctx } = makeCtx();
    const meta: ToolMeta = {
      source: 'edu_system',
      synced_at: '2026-11-18T08:00:00Z',
      degrade_status: 'stale_cache',
      is_stale: true,
    };
    reduceEvent(
      turn,
      { type: 'tool_call', data: { tool: 'get_grades', call_id: 'c1', seq: 1 } },
      ctx,
    );
    reduceEvent(
      turn,
      { type: 'tool_result', data: { tool: 'get_grades', call_id: 'c1', ok: true, meta } },
      ctx,
    );
    expect(turn.events).toHaveLength(1);
    expect(turn.events[0]).toEqual({
      kind: 'tool_call',
      tool: 'get_grades',
      callId: 'c1',
      ok: true,
      meta,
    });
  });

  it('无配对 tool_call 的 tool_result 兜底独立成行', () => {
    const turn = blankTurn();
    const { ctx } = makeCtx();
    reduceEvent(
      turn,
      {
        type: 'tool_result',
        data: { tool: 'get_grades', call_id: 'c9', ok: false, error: '超时' },
      },
      ctx,
    );
    expect(turn.events).toEqual([
      { kind: 'tool_result', tool: 'get_grades', ok: false, error: '超时' },
    ]);
  });

  it('done：blocked + 工单号回填，session_id 经返回值交出', () => {
    const turn = blankTurn();
    const { ctx } = makeCtx();
    const sid = reduceEvent(
      turn,
      {
        type: 'done',
        data: {
          session_id: 's-1',
          assistant_message_id: 1,
          compressed: false,
          tool_iterations: 0,
          budget_exhausted: false,
          blocked: true,
          handoff_ticket_id: 7,
        },
      },
      ctx,
    );
    expect(sid).toBe('s-1');
    expect(turn.blocked).toBe(true);
    expect(turn.handoffTicketId).toBe(7);
  });

  it('done：正常路径 blocked=false', () => {
    const turn = blankTurn();
    const { ctx } = makeCtx();
    const sid = reduceEvent(
      turn,
      {
        type: 'done',
        data: {
          session_id: 's-2',
          assistant_message_id: 2,
          compressed: false,
          tool_iterations: 1,
          budget_exhausted: false,
          blocked: false,
        },
      },
      ctx,
    );
    expect(sid).toBe('s-2');
    expect(turn.blocked).toBe(false);
    expect(turn.handoffTicketId).toBeUndefined();
  });

  it('error：终态文案落 turn.error', () => {
    const turn = blankTurn();
    const { ctx } = makeCtx();
    expect(
      reduceEvent(
        turn,
        { type: 'error', data: { code: 'llm_unavailable', message: '模型暂不可用' } },
        ctx,
      ),
    ).toBeUndefined();
    expect(turn.error).toBe('模型暂不可用');
  });
});

describe('chat store send 生命周期（mock SSE）', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    mockStream.mockReset();
  });

  it('token 缓冲在终态 flush 合并；abort 中断追加停止文案', async () => {
    mockStream.mockImplementation(async (_body, onEvent) => {
      onEvent({ type: 'token', data: { delta: '你' } });
      onEvent({ type: 'token', data: { delta: '好' } });
      throw new DOMException('The operation was aborted.', 'AbortError');
    });
    const chat = useChatStore();
    await chat.send('hi');
    expect(chat.messages).toHaveLength(2);
    expect(chat.messages[0].role).toBe('user');
    expect(chat.messages[1].content).toBe('你好\n（已停止生成）');
    expect(chat.streaming).toBe(false);
  });

  it('done 帧回填 session_id / blocked / 工单号', async () => {
    mockStream.mockImplementation(async (_body, onEvent) => {
      onEvent({
        type: 'done',
        data: {
          session_id: 's-1',
          assistant_message_id: 1,
          compressed: false,
          tool_iterations: 0,
          budget_exhausted: false,
          blocked: true,
          handoff_ticket_id: 7,
        },
      });
    });
    const chat = useChatStore();
    await chat.send('hi');
    expect(chat.sessionId).toBe('s-1');
    expect(chat.messages[1].blocked).toBe(true);
    expect(chat.messages[1].handoffTicketId).toBe(7);
  });

  it('error 帧落终态文案，streaming 复位', async () => {
    mockStream.mockImplementation(async (_body, onEvent) => {
      onEvent({ type: 'error', data: { code: 'llm_unavailable', message: '模型暂不可用' } });
    });
    const chat = useChatStore();
    await chat.send('hi');
    expect(chat.messages[1].error).toBe('模型暂不可用');
    expect(chat.streaming).toBe(false);
  });

  it('流前异常（非 abort）落错误文案', async () => {
    mockStream.mockRejectedValue(new Error('请求失败（HTTP 500）'));
    const chat = useChatStore();
    await chat.send('hi');
    expect(chat.messages[1].error).toBe('请求失败（HTTP 500）');
  });
});

describe('chat store loadSession（22 历史恢复）', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    mockStream.mockReset();
    mockFetchMessages.mockReset();
  });

  function makeDetail(overrides: Partial<SessionDetail> = {}): SessionDetail {
    return {
      session_id: 's-9',
      status: 'active',
      expires_at: '2026-11-25T18:00:00Z',
      compressed: false,
      messages: [
        { role: 'user', content: '第一问', seq: 1, created_at: '2026-11-25T17:00:00Z' },
        { role: 'assistant', content: '第一答', seq: 2, created_at: '2026-11-25T17:00:01Z' },
      ],
      ...overrides,
    };
  }

  it('active 恢复：消息按序映射为回放回合，sessionId 接管', async () => {
    mockFetchMessages.mockResolvedValue(makeDetail());
    const chat = useChatStore();
    await chat.loadSession('s-9');
    expect(chat.sessionId).toBe('s-9');
    expect(chat.messages).toHaveLength(2);
    expect(chat.messages[0]).toMatchObject({
      role: 'user',
      content: '第一问',
      events: [],
      blocked: false,
    });
    expect(chat.messages[1]).toMatchObject({
      role: 'assistant',
      content: '第一答',
      events: [],
      blocked: false,
    });
    // 前端自增 seq 稳定 id，与后端 seq 解耦（22 D5）
    expect(chat.messages[0].seq).not.toBe(chat.messages[1].seq);
    expect(chat.restoredNote).toBe('已恢复历史会话');
  });

  it('compressed → note 标注后端压缩截断', async () => {
    mockFetchMessages.mockResolvedValue(makeDetail({ compressed: true }));
    const chat = useChatStore();
    await chat.loadSession('s-9');
    expect(chat.restoredNote).toContain('压缩');
  });

  it('expired → sessionId 置 null（下一条消息走静默新建），note 提示', async () => {
    mockFetchMessages.mockResolvedValue(
      makeDetail({ session_id: 's-dead', status: 'expired' }),
    );
    const chat = useChatStore();
    await chat.loadSession('s-dead');
    expect(chat.sessionId).toBeNull();
    expect(chat.restoredNote).toContain('过期');
  });

  it('streaming 中 no-op：不发起 fetch，现场不动（22 D7）', async () => {
    const chat = useChatStore();
    chat.streaming = true;
    try {
      await chat.loadSession('s-9');
      expect(mockFetchMessages).not.toHaveBeenCalled();
      expect(chat.messages).toHaveLength(0);
      expect(chat.sessionId).toBeNull();
    } finally {
      chat.streaming = false;
    }
  });

  it('fetch 拒绝：异常上抛，现场不动（D2 失败不改现场）', async () => {
    mockFetchMessages.mockRejectedValue(new Error('请求失败（HTTP 404）'));
    const chat = useChatStore();
    chat.sessionId = 's-old';
    chat.messages = [{ role: 'user', content: '旧消息', events: [], blocked: false, seq: 1 }];
    await expect(chat.loadSession('s-x')).rejects.toThrow('HTTP 404');
    expect(chat.messages[0].content).toBe('旧消息');
    expect(chat.sessionId).toBe('s-old');
    expect(chat.restoredNote).toBeNull();
  });

  it('reset 清空 restoredNote 与会话（22 D8）', async () => {
    mockFetchMessages.mockResolvedValue(makeDetail());
    const chat = useChatStore();
    await chat.loadSession('s-9');
    expect(chat.restoredNote).not.toBeNull();
    chat.reset();
    expect(chat.restoredNote).toBeNull();
    expect(chat.messages).toHaveLength(0);
    expect(chat.sessionId).toBeNull();
  });

  it('restoring 守卫：in-flight 期间重复调用 no-op（22 v1.3 竞态保护）', async () => {
    let resolveFetch!: (d: SessionDetail) => void;
    mockFetchMessages.mockImplementation(
      () =>
        new Promise<SessionDetail>((resolve) => {
          resolveFetch = resolve;
        }),
    );
    const chat = useChatStore();
    const first = chat.loadSession('s-9');
    // 第二次点击（不同条目）：restoring in-flight，直接 return，不发第二个 fetch
    await chat.loadSession('s-x');
    expect(mockFetchMessages).toHaveBeenCalledTimes(1);
    resolveFetch(makeDetail());
    await first;
    // 「先发起者胜出」：sessionId 接管自第一个请求，且 finally 复位 restoring
    expect(chat.sessionId).toBe('s-9');
    expect(chat.messages).toHaveLength(2);
    expect(chat.restoring).toBe(false);
  });

  it('restoring 守卫：fetch 失败也复位（finally 语义）', async () => {
    mockFetchMessages.mockRejectedValue(new Error('请求失败（HTTP 404）'));
    const chat = useChatStore();
    await expect(chat.loadSession('s-x')).rejects.toThrow('HTTP 404');
    expect(chat.restoring).toBe(false);
    // 复位后可再次发起
    mockFetchMessages.mockResolvedValue(makeDetail());
    await chat.loadSession('s-9');
    expect(chat.sessionId).toBe('s-9');
  });
});
