// 会话恢复的端点封装（22 D1；类型全部来自 @/types/agent，镜像 reminders.ts 薄封装）。

import { get } from './client';
import type { SessionDetail, SessionSummary } from '@/types/agent';

export const listSessions = (limit = 20) =>
  get<{ items: SessionSummary[] }>(`/agent/sessions?limit=${limit}`);

export const fetchSessionMessages = (sessionId: string) =>
  get<SessionDetail>(`/agent/sessions/${sessionId}/messages`);
