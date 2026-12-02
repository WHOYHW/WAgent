// extractDetail 单测：后端错误统一 {detail:"<中文消息>"}，非 JSON 走兜底文案

import { describe, expect, it } from 'vitest';

import { extractDetail } from './client';

describe('extractDetail', () => {
  it('提取中文 detail', async () => {
    const resp = new Response(JSON.stringify({ detail: '学号不存在' }), { status: 404 });
    expect(await extractDetail(resp)).toBe('学号不存在');
  });

  it('detail 非字符串走兜底', async () => {
    const resp = new Response(JSON.stringify({ detail: { x: 1 } }), { status: 500 });
    expect(await extractDetail(resp)).toBe('请求失败（HTTP 500）');
  });

  it('FastAPI 422 校验数组取首条 msg', async () => {
    const resp = new Response(
      JSON.stringify({
        detail: [{ loc: ['body', 'student_id'], msg: 'String should have at most 20 characters', type: 'string_too_long' }],
      }),
      { status: 422 },
    );
    expect(await extractDetail(resp)).toBe('String should have at most 20 characters');
  });

  it('非 JSON 响应走兜底', async () => {
    const resp = new Response('Internal Server Error', { status: 500 });
    expect(await extractDetail(resp)).toBe('请求失败（HTTP 500）');
  });
});
