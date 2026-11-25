// 提醒面板的端点封装（类型全部来自 @/types/agent）。

import { get, post } from './client';
import type {
  DispatchItem,
  FeedbackAction,
  FeedbackResult,
  ReminderStats,
  ScanStats,
  SubscribeRequest,
  SubscribeResult,
} from '@/types/agent';

export const subscribe = (body: SubscribeRequest) =>
  post<SubscribeResult>('/agent/reminder/subscribe', body);

export const scanNow = () => post<ScanStats>('/agent/reminders/scan', {});

export const fetchStats = () => get<ReminderStats>('/agent/reminders/stats');

export const sendFeedback = (dispatchId: number, action: FeedbackAction) =>
  post<FeedbackResult>('/agent/reminders/feedback', {
    dispatch_id: dispatchId,
    action,
  });

export const listDispatches = (limit = 20) =>
  get<{ items: DispatchItem[] }>(`/dev/dispatches?limit=${limit}`);
