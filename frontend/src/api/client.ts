// fetch 封装：Bearer 注入 / 401 自动登出 / 后端中文 detail 提取。
// 后端错误统一 {detail:"<中文消息>"}（FastAPI 默认），无结构化 code。

import { useAuthStore } from '@/stores/auth'

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message)
  }
}

/** 从错误响应提取中文消息（导出供单测）。 */
export async function extractDetail(resp: Response): Promise<string> {
  try {
    const body = await resp.json()
    if (typeof body?.detail === 'string') return body.detail
  } catch {
    /* 非 JSON 响应走兜底文案 */
  }
  return `请求失败（HTTP ${resp.status}）`
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const auth = useAuthStore()
  const headers = new Headers(init.headers)
  headers.set('Content-Type', 'application/json')
  if (auth.token) headers.set('Authorization', `Bearer ${auth.token}`)

  const resp = await fetch(path, { ...init, headers })

  if (resp.status === 401) {
    auth.logout()
    // 动态 import 防 views ↔ client 循环引用；失败不阻塞错误抛出
    await import('@/router')
      .then(({ default: router }) => router.push('/login'))
      .catch(() => {})
    throw new ApiError(401, '登录已过期，请重新登录')
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, await extractDetail(resp))
  }
  return (await resp.json()) as T
}

export const get = <T>(path: string) => request<T>(path)

export const post = <T>(path: string, body: unknown) =>
  request<T>(path, { method: 'POST', body: JSON.stringify(body) })
