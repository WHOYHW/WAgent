// SSE 流式对话消费（POST /agent/chat，07 设计 §4.2 难点 1）。
// 浏览器 EventSource 只支持 GET，必须 fetch + ReadableStream 手工解析：
//   - 按 \n\n 切帧，帧内读 event:/data: 两行（容忍 \r\n）
//   - TextDecoder streaming 模式：中文多字节序列跨 chunk 切半也能正确拼接
//   - token 帧是增量 delta，全文由调用方逐帧拼接
// 401/422 在流开始前返回（普通 JSON 错误）；流开始后 HTTP 恒 200，
// 一切失败以 error 帧表达，done/error 为终态。

import { useAuthStore } from '@/stores/auth'
import type { SSEEvent } from '@/types/agent'

/** 解析单帧原文（event:/data: 各取一行，data 按 JSON 解析）。 */
function parseFrame(raw: string): SSEEvent | null {
  let type = ''
  const dataLines: string[] = []
  for (const line of raw.split('\n')) {
    const l = line.endsWith('\r') ? line.slice(0, -1) : line
    if (l.startsWith('event:')) {
      type = l.slice(6).trim()
    } else if (l.startsWith('data:')) {
      dataLines.push(l.slice(5).trimStart())
    }
  }
  if (!type && dataLines.length === 0) return null
  try {
    return { type: type as SSEEvent['type'], data: dataLines.length ? JSON.parse(dataLines.join('\n')) : {} }
  } catch {
    return { type: type as SSEEvent['type'], data: {} }
  }
}

/**
 * 从缓冲区切出所有完整帧（纯函数，单测锚点）。
 * rest = 最后一个 \n\n 之后的残段（可能是被网络切成半截的帧，留待下个 chunk）。
 */
export function parseFrames(buffer: string): { events: SSEEvent[]; rest: string } {
  const events: SSEEvent[] = []
  // 规范行尾是 \n\n；\r\n\r\n 先归一化（残段尾部的孤立 \r 不受影响，会保留在 rest）
  let buf = buffer.replace(/\r\n/g, '\n')
  for (;;) {
    const i = buf.indexOf('\n\n')
    if (i === -1) break
    const ev = parseFrame(buf.slice(0, i))
    if (ev) events.push(ev)
    buf = buf.slice(i + 2)
  }
  return { events, rest: buf }
}

export interface StreamChatBody {
  session_id: string | null // null/失效/他人会话 → 后端静默新建，done 帧回传新 id
  content: string
}

/**
 * 发起对话并流式回调每个 SSE 帧。
 *
 * @throws 流前错误（401/422/网络）：Error(message=后端中文 detail)；
 *         调用方 abort 时抛出 DOMException(AbortError)，自行区分处理。
 */
export async function streamChat(
  body: StreamChatBody,
  onEvent: (ev: SSEEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const auth = useAuthStore()
  const resp = await fetch('/agent/chat', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(auth.token ? { Authorization: `Bearer ${auth.token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
  })

  if (!resp.ok || !resp.body) {
    if (resp.status === 401) {
      auth.logout()
      await import('@/router')
        .then(({ default: router }) => router.push('/login'))
        .catch(() => {})
    }
    let msg = `请求失败（HTTP ${resp.status}）`
    try {
      const b = await resp.json()
      if (typeof b?.detail === 'string') msg = b.detail
    } catch {
      /* keep default */
    }
    throw new Error(msg)
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const { events, rest } = parseFrames(buffer)
      buffer = rest
      for (const ev of events) onEvent(ev)
    }
    // flush：decoder 内部残留字节 + 缓冲区残段（服务端正常以 \n\n 结帧，此处兜底）
    buffer += decoder.decode()
    const { events } = parseFrames(buffer)
    for (const ev of events) onEvent(ev)
  } finally {
    reader.releaseLock()
  }
}
