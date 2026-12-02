// parseFrames 纯函数单测（与后端 SSE 帧格式对齐：event:/data: 两行，\n\n 分帧）

import { describe, expect, it } from 'vitest';

import { parseFrames } from './sse';

describe('parseFrames', () => {
  it('解析单个完整帧', () => {
    const r = parseFrames('event: token\ndata: {"delta":"你好"}\n\n');
    expect(r.rest).toBe('');
    expect(r.events).toEqual([{ type: 'token', data: { delta: '你好' } }]);
  });

  it('多帧连续解析', () => {
    const buf =
      'event: thinking\ndata: {"phase":"session_ready"}\n\nevent: token\ndata: {"delta":"A"}\n\n';
    const r = parseFrames(buf);
    expect(r.rest).toBe('');
    expect(r.events).toHaveLength(2);
    expect(r.events[0]).toEqual({ type: 'thinking', data: { phase: 'session_ready' } });
    expect(r.events[1]).toEqual({ type: 'token', data: { delta: 'A' } });
  });

  it('半截帧留在 rest 等待下个 chunk', () => {
    const r = parseFrames('event: token\ndata: {"delta":"A"}\n\nevent: tok');
    expect(r.events).toHaveLength(1);
    expect(r.rest).toBe('event: tok');
  });

  it('CRLF 行尾归一化', () => {
    const r = parseFrames('event: token\r\ndata: {"delta":"A"}\r\n\r\n');
    expect(r.events).toEqual([{ type: 'token', data: { delta: 'A' } }]);
    expect(r.rest).toBe('');
  });

  it('data 不是合法 JSON 时降级为空对象不抛出', () => {
    const r = parseFrames('event: error\ndata: not-json\n\n');
    expect(r.events).toEqual([{ type: 'error', data: {} }]);
  });

  it('多行 data 以换行拼接后整体解析', () => {
    const r = parseFrames('event: token\ndata: {"a":\ndata: 1}\n\n');
    expect(r.events).toEqual([{ type: 'token', data: { a: 1 } }]);
  });

  it('空输入返回空事件', () => {
    expect(parseFrames('')).toEqual({ events: [], rest: '' });
  });
});
