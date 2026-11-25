// 后端契约的 TS 镜像（与 backend/app/schemas 及 orchestrator/events.py 同源，
// 字段名/枚举值勿自创——改动后端契约时同步这里）。

// ---- SSE 事件（六类，backend/app/orchestrator/events.py:16）----
// 按 type 判别的联合：switch(ev.type) 自动收窄 data，消费侧禁止 as 双重断言。
// 唯一的裸转换点在 sse.parseFrame（网络边界，JSON 解析结果手工标注）。

export type SSEEvent =
  | { type: 'thinking'; data: ThinkingData }
  | { type: 'tool_call'; data: ToolCallData }
  | { type: 'tool_result'; data: ToolResultData }
  | { type: 'token'; data: TokenData }
  | { type: 'done'; data: DoneData }
  | { type: 'error'; data: ErrorData };

export interface ThinkingData {
  phase: 'session_ready' | 'compressing' | 'budget_exhausted';
}

export interface ToolCallData {
  tool: string;
  call_id: string;
  seq: number;
  args_digest?: Record<string, unknown>;
}

export interface ToolResultData {
  tool: string;
  call_id: string;
  ok: boolean;
  meta?: ToolMeta;
  result_digest?: Record<string, unknown>;
  error?: string;
}

export interface TokenData {
  delta: string; // 增量：全文 = 逐帧拼接，无最终全文帧
}

export interface DoneData {
  session_id: string; // 前端必须以此替换本地会话 id
  assistant_message_id: number;
  compressed: boolean;
  tool_iterations: number;
  budget_exhausted: boolean;
  blocked: boolean; // 红线拦截判定（无独立 blocked 事件类型）
  handoff_ticket_id?: number; // 仅红线路径携带
}

export interface ErrorData {
  code: 'storage_error' | 'llm_unavailable' | 'internal';
  message: string;
}

// ---- ToolMeta（backend/app/schemas/meta.py:41，溯源三元组 + 降级标注）----

export type DegradeStatus = 'fresh' | 'live_ok' | 'stale_cache' | 'unavailable' | 'write_failed';

export interface ToolMeta {
  source: string; // edu_system / library_ils / cache / card_system / internal
  synced_at: string;
  degrade_status: DegradeStatus;
  is_stale: boolean;
  stale_reason?: string | null;
}

// ---- dev-only 签发（POST /dev/token）----

export interface DevTokenResponse {
  token: string;
  student_id: string; // 脱敏回显，形如 2023**01
  expires_minutes: number;
}

// ---- 提醒端点 ----

export type ReminderSubject =
  'course' | 'library_due' | 'grade_publish' | 'exam' | 'signup_deadline' | 'reservation_arrival';

export type ReminderChannel = 'wecom' | 'wechat_mp' | 'miniapp' | 'sms_fallback';

export type FeedbackAction = 'viewed' | 'renewed' | 'returned';

export interface SubscribeRequest {
  subject: ReminderSubject;
  timing?: string[] | null; // 词表 T-<N><unit>（d/h/min），如 ["T-3d","T-1d"]
  channel: ReminderChannel;
  enabled: boolean;
}

export interface SubscribeResult {
  subscription_id: number;
  student_id: string;
  subject: ReminderSubject;
  trigger_type: 'time' | 'event' | 'threshold';
  channel: ReminderChannel;
  enabled: boolean;
  updated_at: string;
  meta: ToolMeta;
}

/** POST /agent/reminders/scan（13 键，永不抛出，errors>0 表失败）。 */
export interface ScanStats {
  started_at: string;
  finished_at: string | null;
  subscriptions: number;
  candidates: number;
  evaluator_errors: number;
  scan_errors: number;
  sent: number;
  failed: number;
  degraded: number;
  skipped_quiet: number;
  skipped_quota: number;
  duplicates: number;
  duration_ms: number | null;
}

/** GET /agent/reminders/stats（全局视图）。 */
export interface ReminderStats {
  sent: number;
  opened: number;
  acted: number;
  opened_rate: number;
  action_rate: number;
}

export interface FeedbackResult {
  dispatch_id: number;
  applied: boolean; // false = 重复/乱序/非法回跳，状态机幂等 no-op
  action_taken: FeedbackAction;
}

/** GET /dev/dispatches 单行（dev-only，学号脱敏）。 */
export interface DispatchItem {
  id: number;
  student_id: string;
  subscription_id: number;
  channel: string;
  status: string; // sent / claimed / failed / degraded / skipped_quiet / skipped_quota
  dedup_date: string;
  pushed_at: string | null;
  opened_at: string | null;
  action_taken: FeedbackAction | null;
  is_degraded: boolean;
}

// ---- 会话恢复端点（22 D1/D4/D5，backend/app/schemas/conversation.py 同源）----

/** GET /agent/sessions 列表项（preview/message_count 由后端单 SQL 派生）。 */
export interface SessionSummary {
  session_id: string;
  status: 'active' | 'expired' | 'closed';
  created_at: string;
  updated_at: string;
  expires_at: string;
  message_count: number;
  preview: string;
}

/** GET /agent/sessions/{id}/messages 单行：只含 user/assistant 文本行（D5：tool 行不回放）。 */
export interface RestoredMessage {
  role: 'user' | 'assistant';
  content: string;
  seq: number;
  created_at: string;
}

export interface SessionDetail {
  session_id: string;
  status: SessionSummary['status'];
  expires_at: string;
  compressed: boolean; // 更早历史已被压缩软删（摘要原文不回传，22 D5）
  messages: RestoredMessage[];
}

// ---- 前端视图状态（对话回合，存于 chat store，非后端契约）----

export interface ProcessEvent {
  kind: 'thinking' | 'tool_call' | 'tool_result';
  phase?: ThinkingData['phase']; // thinking
  tool?: string; // tool_call / tool_result
  callId?: string; // call_id：tool_result 按 call_id 配对合并进对应 tool_call
  ok?: boolean; // tool_result 合并后落盘
  meta?: ToolMeta;
  error?: string;
}

export interface ChatTurn {
  role: 'user' | 'assistant';
  content: string;
  events: ProcessEvent[];
  blocked: boolean;
  /** 前端自增稳定 id：v-for :key 用（append-only 下 index 也可，但预留重排/删除场景） */
  seq: number;
  handoffTicketId?: number;
  error?: string;
}
