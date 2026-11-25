// fetch 封装：Bearer 注入 / 401 自动登出 / 后端中文 detail 提取 / 统一超时。
// 后端错误统一 {detail:"<中文消息>"}（FastAPI 默认），无结构化 code。

import { useAuthStore } from '@/stores/auth';

/** REST 请求统一超时：后端挂起时 loading 不再永不结束（SSE 见 sse.ts 握手超时）。 */
const REST_TIMEOUT_MS = 15_000;

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

/** 从错误响应提取中文消息（导出供单测）。FastAPI 422 的 detail 是数组，取首条 msg。 */
export async function extractDetail(resp: Response): Promise<string> {
  try {
    const body = await resp.json()
    if (typeof body?.detail === 'string') return body.detail
    if (Array.isArray(body?.detail) && body.detail.length > 0) {
      const first = body.detail[0]?.msg
      if (typeof first === 'string') return first // 422 校验错误：如 "String should have at most 20 characters"
    }
  } catch {
    /* 非 JSON 响应走兜底文案 */
  }
  return `请求失败（HTTP ${resp.status}）`
}

/**
 * 401 统一处置：登出 + 清空对话 + 跳登录（动态 import 防 views ↔ client 循环引用）。
 * REST（request）与 SSE（streamChat）共用，避免行为漂移。
 */
export async function handleAuthFailure(): Promise<void> {
  useAuthStore().logout();
  // D8：对话状态一并清空（中止流 + 会话置空），防换学号串会话；
  // 动态 import 镜像下方 router 的防循环写法
  await import('@/stores/chat')
    .then(({ useChatStore }) => useChatStore().reset())
    .catch(() => {});
  await import('@/router').then(({ default: router }) => router.push('/login')).catch(() => {});
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const auth = useAuthStore();
  const headers = new Headers(init.headers);
  if (init.body) headers.set('Content-Type', 'application/json'); // GET 不设 Content-Type
  if (auth.token) headers.set('Authorization', `Bearer ${auth.token}`);

  const resp = await fetch(path, {
    ...init,
    headers,
    // 调用方自带 signal 时以其为准，否则统一 15s 超时
    signal: init.signal ?? AbortSignal.timeout(REST_TIMEOUT_MS),
  });

  if (resp.status === 401) {
    await handleAuthFailure();
    throw new ApiError(401, '登录已过期，请重新登录');
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, await extractDetail(resp));
  }
  return (await resp.json()) as T;
}

export const get = <T>(path: string) => request<T>(path);

export const post = <T>(path: string, body: unknown) =>
  request<T>(path, { method: 'POST', body: JSON.stringify(body) });
