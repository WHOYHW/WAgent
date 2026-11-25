// SSE 流式对话消费（POST /agent/chat，07 设计 §4.2 难点 1）。
// 浏览器 EventSource 只支持 GET，必须 fetch + ReadableStream 手工解析：
//   - 按 \n\n 切帧，帧内读 event:/data: 两行（容忍 \r\n）
//   - TextDecoder streaming 模式：中文多字节序列跨 chunk 切半也能正确拼接
//   - token 帧是增量 delta，全文由调用方逐帧拼接
// 401/422 在流开始前返回（普通 JSON 错误）；流开始后 HTTP 恒 200，
// 一切失败以 error 帧表达，done/error 为终态。

import { extractDetail, handleAuthFailure } from './client';
import { useAuthStore } from '@/stores/auth';
import type { SSEEvent } from '@/types/agent';

/** 握手（响应头）超时：后端挂起时不再无限等待；长流式回复不设整体墙钟上限。 */
const HANDSHAKE_TIMEOUT_MS = 15_000;

/** 解析单帧原文（event:/data: 各取一行，data 按 JSON 解析）。 */
function parseFrame(raw: string): SSEEvent | null {
  let type = '';
  const dataLines: string[] = [];
  for (const line of raw.split('\n')) {
    const l = line.endsWith('\r') ? line.slice(0, -1) : line;
    if (l.startsWith('event:')) {
      type = l.slice(6).trim();
    } else if (l.startsWith('data:')) {
      dataLines.push(l.slice(5).trimStart());
    }
  }
  if (!type && dataLines.length === 0) return null;
  try {
    // 网络边界唯一裸转换点：JSON 形状信任后端契约，错误形态（data 非法）降级空对象
    return { type, data: dataLines.length ? JSON.parse(dataLines.join('\n')) : {} } as SSEEvent;
  } catch {
    return { type, data: {} } as SSEEvent;
  }
}

/**
 * 从缓冲区切出所有完整帧（纯函数，单测锚点）。
 * rest = 最后一个 \n\n 之后的残段（可能是被网络切成半截的帧，留待下个 chunk）。
 */
export function parseFrames(buffer: string): { events: SSEEvent[]; rest: string } {
  const events: SSEEvent[] = [];
  // 规范行尾是 \n\n；\r\n\r\n 先归一化（残段尾部的孤立 \r 不受影响，会保留在 rest）
  let buf = buffer.replace(/\r\n/g, '\n');
  for (;;) {
    const i = buf.indexOf('\n\n');
    if (i === -1) break;
    const ev = parseFrame(buf.slice(0, i));
    if (ev) events.push(ev);
    buf = buf.slice(i + 2);
  }
  return { events, rest: buf };
}

export interface StreamChatBody {
  session_id: string | null; // null/失效/他人会话 → 后端静默新建，done 帧回传新 id
  content: string;
}

/**
 * 发起对话并流式回调每个 SSE 帧。
 *
 * 超时语义：仅对握手（收到响应头）设 15s 上限；响应头到手即拆除，
 * 之后的长流式回复由 done/error 帧或用户中止控制，不做整体墙钟截断。
 *
 * @throws 流前错误（401/422/网络/握手超时）：Error(message=后端中文 detail)；
 *         调用方 abort 时抛出 DOMException(AbortError)，自行区分处理。
 */
export async function streamChat(
  body: StreamChatBody,
  onEvent: (ev: SSEEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const auth = useAuthStore();

  // 手动合并超时与用户中止（AbortSignal.any 浏览器覆盖面不足）：
  // 握手超时 / 用户 abort 都转发到同一 controller，响应头到手后拆除超时监听。
  const controller = new AbortController();
  const handshakeTimeout = AbortSignal.timeout(HANDSHAKE_TIMEOUT_MS);
  const onTimeout = (): void =>
    controller.abort(new DOMException('连接超时，请稍后重试', 'TimeoutError'));
  handshakeTimeout.addEventListener('abort', onTimeout, { once: true });
  if (signal) {
    if (signal.aborted) controller.abort(signal.reason);
    else signal.addEventListener('abort', () => controller.abort(signal.reason), { once: true });
  }

  let resp: Response;
  try {
    resp = await fetch('/agent/chat', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(auth.token ? { Authorization: `Bearer ${auth.token}` } : {}),
      },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
  } finally {
    handshakeTimeout.removeEventListener('abort', onTimeout);
  }

  if (!resp.ok || !resp.body) {
    if (resp.status === 401) await handleAuthFailure();
    throw new Error(await extractDetail(resp));
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const { events, rest } = parseFrames(buffer);
      buffer = rest;
      for (const ev of events) onEvent(ev);
    }
    // flush：decoder 内部残留字节 + 缓冲区残段（服务端正常以 \n\n 结帧，此处兜底）
    buffer += decoder.decode();
    const { events } = parseFrames(buffer);
    for (const ev of events) onEvent(ev);
  } finally {
    reader.releaseLock();
  }
}
