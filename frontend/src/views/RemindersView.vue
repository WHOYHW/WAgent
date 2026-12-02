<template>
  <q-page padding class="reminders-page">
    <div class="reminders-container">
      <div class="row q-gutter-md">
        <!-- 订阅表单 -->
        <div class="panel col-12 col-md-4">
          <div class="panel-head">
            <div class="panel-title">
              <q-icon :name="matNotificationsActive" size="16px" /> 新建订阅
            </div>
          </div>
          <div class="panel-body q-gutter-sm">
            <q-select
              v-model="form.subject"
              outlined
              dense
              label="提醒主题"
              emit-value
              map-options
              :options="SUBJECTS"
            />
            <q-select
              v-model="form.channel"
              outlined
              dense
              label="推送渠道"
              emit-value
              map-options
              :options="CHANNELS"
            />
            <q-input
              v-model="timingText"
              outlined
              dense
              label="提前提醒（可选）"
              hint="逗号分隔，格式 T-<N><unit>，如 T-3d,T-1h；留空 = 事件触发"
              :error="!!timingError"
              :error-message="timingError"
            />
            <q-toggle v-model="form.enabled" label="启用" left-label />
            <q-btn
              unelevated
              color="primary"
              label="提交订阅"
              no-caps
              class="full-width submit-btn"
              :loading="subscribing"
              @click="onSubscribe"
            />
          </div>
        </div>

        <!-- 手动扫描 + 全局统计 -->
        <div class="panel col">
          <div class="panel-head">
            <div class="panel-title"><q-icon :name="matInsights" size="16px" /> 运行状态</div>
            <q-space />
            <q-btn
              unelevated
              color="primary"
              :icon="matBolt"
              label="立即扫描"
              no-caps
              dense
              class="scan-btn"
              :loading="scanning"
              @click="onScan"
            />
          </div>
          <div class="panel-body">
            <div v-if="scanResult" class="stat-grid">
              <div v-for="s in scanStats" :key="s.label" class="stat-tile">
                <div class="stat-value" :class="s.tone">{{ s.value }}</div>
                <div class="stat-label">{{ s.label }}</div>
              </div>
            </div>
            <div v-else class="stat-placeholder">扫描一次以查看本轮统计</div>

            <div v-if="stats" class="stat-grid stat-grid-main">
              <div class="stat-tile">
                <div class="stat-value">{{ stats.sent }}</div>
                <div class="stat-label">累计下发</div>
              </div>
              <div class="stat-tile">
                <div class="stat-value tone-ok">{{ stats.opened }}</div>
                <div class="stat-label">已读 · {{ pct(stats.opened_rate) }}</div>
              </div>
              <div class="stat-tile">
                <div class="stat-value tone-ok">{{ stats.acted }}</div>
                <div class="stat-label">已行动 · {{ pct(stats.action_rate) }}</div>
              </div>
            </div>
            <div v-else-if="statsError" class="stat-placeholder stat-error">
              统计加载失败
              <button type="button" class="retry-btn" @click="loadStats">重试</button>
            </div>
            <div v-else class="stat-placeholder">加载统计中…</div>
          </div>
        </div>
      </div>

      <!-- 下发记录 -->
      <q-table
        class="dispatch-table q-mt-md"
        flat
        bordered
        title="下发记录（dev-only，学号已脱敏）"
        :rows="dispatches"
        :columns="columns"
        row-key="id"
        :pagination="{ rowsPerPage: 10 }"
        :loading="loadingDispatches"
        dense
      >
        <template #body-cell-status="props">
          <q-td :props="props">
            <q-badge
              :color="statusColor(props.row.status)"
              :label="statusLabel(props.row.status)"
            />
            <q-badge
              v-if="props.row.is_degraded"
              color="warning"
              text-color="black"
              label="降级"
              class="q-ml-xs"
            />
          </q-td>
        </template>
        <template #body-cell-actions="props">
          <q-td :props="props">
            <q-btn
              v-for="act in FEEDBACK_ACTIONS"
              :key="act"
              flat
              dense
              no-caps
              size="sm"
              color="primary"
              :label="feedbackLabel(act)"
              :disable="props.row.action_taken !== null"
              @click="onFeedback(props.row, act)"
            />
          </q-td>
        </template>
        <template #no-data>
          <div v-if="dispatchError" class="table-error">
            下发记录加载失败
            <button type="button" class="retry-btn" @click="loadDispatches">重试</button>
          </div>
          <template v-else>暂无下发记录</template>
        </template>
      </q-table>
    </div>
  </q-page>
</template>

<script setup lang="ts">
import { matBolt, matInsights, matNotificationsActive } from '@quasar/extras/material-icons';
import { useQuasar } from 'quasar';
import { computed, onMounted, reactive, ref } from 'vue';

import { fetchStats, listDispatches, scanNow, sendFeedback, subscribe } from '@/api/reminders';
import type {
  DispatchItem,
  FeedbackAction,
  ReminderChannel,
  ReminderStats,
  ReminderSubject,
  ScanStats,
} from '@/types/agent';

const $q = useQuasar();

// ---- 订阅表单 ----

const SUBJECTS: { value: ReminderSubject; label: string }[] = [
  { value: 'course', label: '选课 / 课表变动' },
  { value: 'library_due', label: '图书到期' },
  { value: 'grade_publish', label: '成绩发布' },
  { value: 'exam', label: '考试安排' },
  { value: 'signup_deadline', label: '报名截止' },
  { value: 'reservation_arrival', label: '预约到货' },
];

const CHANNELS: { value: ReminderChannel; label: string }[] = [
  { value: 'wecom', label: '企业微信' },
  { value: 'wechat_mp', label: '微信公众号' },
  { value: 'miniapp', label: '小程序' },
  { value: 'sms_fallback', label: '短信兜底' },
];

const form = reactive<{ subject: ReminderSubject; channel: ReminderChannel; enabled: boolean }>({
  subject: 'library_due',
  channel: 'wecom',
  enabled: true,
});
const timingText = ref('');
const subscribing = ref(false);

// timing 前端校验：逗号分隔的 T-<N><unit>（单位 d/h/min），留空 = 事件触发；
// 即时提示避免纯靠后端 422 反馈
const TIMING_RE = /^T-\d+(d|h|min)$/;

const timingError = computed<string>(() => {
  const parts = timingText.value
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
  if (parts.length === 0) return '';
  if (parts.some((p) => !TIMING_RE.test(p)))
    return '格式应为 T-<数字><单位>（单位 d/h/min），逗号分隔，如 T-3d,T-1h';
  return '';
});

async function onSubscribe(): Promise<void> {
  if (timingError.value) return;
  const timing = timingText.value
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
  subscribing.value = true;
  try {
    const result = await subscribe({
      subject: form.subject,
      channel: form.channel,
      timing: timing.length > 0 ? timing : null,
      enabled: form.enabled,
    });
    $q.notify({
      type: 'positive',
      message: `订阅成功（#${result.subscription_id}，触发方式：${result.trigger_type === 'time' ? '定时' : result.trigger_type === 'event' ? '事件' : '阈值'}）`,
    });
  } catch (e) {
    $q.notify({
      type: 'negative',
      message: e instanceof Error ? e.message : '订阅失败',
    });
  } finally {
    subscribing.value = false;
  }
}

// ---- 手动扫描 / 统计 ----

const scanning = ref(false);
const scanResult = ref<ScanStats | null>(null);
const stats = ref<ReminderStats | null>(null);

// 扫描统计展示为数字瓦片：tone 决定数值着色
type StatTone = 'ok' | 'warn' | 'bad' | 'muted' | 'ink';

const scanStats = computed<{ label: string; value: number; tone: StatTone }[]>(() => {
  const s = scanResult.value;
  if (!s) return [];
  return [
    { label: '订阅数', value: s.subscriptions, tone: 'ink' },
    { label: '候选', value: s.candidates, tone: 'ink' },
    { label: '已下发', value: s.sent, tone: 'ok' },
    { label: '重复跳过', value: s.duplicates, tone: 'muted' },
    { label: '静默期跳过', value: s.skipped_quiet, tone: 'muted' },
    { label: '配额跳过', value: s.skipped_quota, tone: 'muted' },
    { label: '降级', value: s.degraded, tone: 'warn' },
    { label: '失败', value: s.failed, tone: 'bad' },
    { label: '扫描错误', value: s.scan_errors, tone: 'bad' },
  ];
});

function pct(v: number): string {
  return `${(v * 100).toFixed(1)}%`;
}

async function onScan(): Promise<void> {
  scanning.value = true;
  try {
    scanResult.value = await scanNow();
    // 扫描可能产生新的下发记录，同步刷新下方表格
    await loadDispatches();
    if ((scanResult.value.scan_errors ?? 0) > 0) {
      $q.notify({ type: 'warning', message: '扫描完成，但部分订阅出错，详见下方统计' });
    } else {
      $q.notify({ type: 'positive', message: '扫描完成' });
    }
  } catch (e) {
    $q.notify({ type: 'negative', message: e instanceof Error ? e.message : '扫描失败' });
  } finally {
    scanning.value = false;
  }
}

// ---- 下发记录 + 反馈 ----

const FEEDBACK_ACTIONS: FeedbackAction[] = ['viewed', 'renewed', 'returned'];

function feedbackLabel(action: FeedbackAction): string {
  return { viewed: '已读', renewed: '已续借', returned: '已归还' }[action];
}

const STATUS_LABELS: Record<string, string> = {
  sent: '已下发',
  claimed: '已领取',
  failed: '失败',
  degraded: '降级',
  skipped_quiet: '静默期跳过',
  skipped_quota: '配额跳过',
};

function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

function statusColor(status: string): string {
  if (status === 'sent') return 'teal';
  if (status === 'claimed') return 'blue-7';
  if (status.startsWith('skipped')) return 'grey-6';
  return 'negative';
}

const columns = [
  { name: 'id', label: 'ID', field: 'id', align: 'left' as const },
  { name: 'student_id', label: '学号', field: 'student_id', align: 'left' as const },
  {
    name: 'channel',
    label: '渠道',
    field: 'channel',
    align: 'left' as const,
    format: (v: string) => CHANNELS.find((c) => c.value === v)?.label ?? v,
  },
  { name: 'status', label: '状态', field: 'status', align: 'left' as const },
  { name: 'dedup_date', label: '去重日', field: 'dedup_date', align: 'left' as const },
  { name: 'pushed_at', label: '下发时间', field: 'pushed_at', align: 'left' as const },
  { name: 'opened_at', label: '已读时间', field: 'opened_at', align: 'left' as const },
  {
    name: 'action_taken',
    label: '反馈动作',
    field: 'action_taken',
    align: 'left' as const,
    format: (v: string | null) => (v ? feedbackLabel(v as FeedbackAction) : '-'),
  },
  { name: 'actions', label: '反馈', field: () => null, align: 'right' as const },
];

const dispatches = ref<DispatchItem[]>([]);
const loadingDispatches = ref(false);
const statsError = ref(false);
const dispatchError = ref(false);

/** 统计加载（独立错误态：失败显示重试而非永久停在加载中）。 */
async function loadStats(): Promise<void> {
  statsError.value = false;
  try {
    stats.value = await fetchStats();
  } catch {
    statsError.value = true;
  }
}

async function loadDispatches(): Promise<void> {
  loadingDispatches.value = true;
  dispatchError.value = false;
  try {
    dispatches.value = (await listDispatches()).items;
  } catch {
    dispatchError.value = true;
  } finally {
    loadingDispatches.value = false;
  }
}

onMounted(() => {
  void loadStats();
  void loadDispatches();
});

async function onFeedback(row: DispatchItem, action: FeedbackAction): Promise<void> {
  try {
    const r = await sendFeedback(row.id, action);
    if (r.applied) {
      $q.notify({ type: 'positive', message: `反馈已记录（#${row.id} ${feedbackLabel(action)}）` });
    } else {
      $q.notify({ type: 'info', message: `重复/乱序反馈已被幂等忽略（#${row.id}）` });
    }
    await loadDispatches();
  } catch (e) {
    $q.notify({ type: 'negative', message: e instanceof Error ? e.message : '反馈失败' });
  }
}
</script>

<style scoped>
.reminders-page {
  background: var(--bg);
}

.reminders-container {
  max-width: 1080px;
  margin: 0 auto;
}

/* 面板卡片 */
.panel {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-card);
}

.panel-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--border);
}

.panel-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  font-weight: 650;
}

.panel-body {
  padding: 18px;
}

/* 统计瓦片 */
.stat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(110px, 1fr));
  gap: 10px;
}

.stat-grid-main {
  margin-top: 14px;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
}

.stat-tile {
  background: var(--surface-2);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  transition:
    border-color 0.15s,
    background 0.15s;
}

.stat-tile:hover {
  border-color: var(--border-strong);
  background: var(--surface-3);
}

.stat-value {
  font-size: 22px;
  font-weight: 650;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
}

.stat-label {
  margin-top: 4px;
  font-size: 12px;
  color: var(--muted);
}

.tone-ok {
  color: var(--ok);
}

.tone-warn {
  color: var(--warn-text);
}

.tone-bad {
  color: var(--bad);
}

.tone-muted {
  color: var(--muted);
}

.stat-placeholder {
  font-size: 13px;
  color: var(--muted);
}

/* 错误态 + 重试 */
.stat-error,
.table-error {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--bad);
}

.retry-btn {
  border: 1px solid var(--border);
  background: transparent;
  border-radius: 999px;
  padding: 3px 12px;
  font-size: 12px;
  color: var(--text);
  cursor: pointer;
  transition:
    border-color 0.15s,
    background 0.15s;
}

.retry-btn:hover {
  border-color: var(--border-strong);
  background: var(--surface-2);
}

/* 按钮 */
.submit-btn {
  border-radius: 10px;
}

.scan-btn {
  border-radius: 8px;
}

/* 下发记录表 */
.dispatch-table {
  border-radius: var(--radius);
  border-color: var(--border);
  background: var(--surface);
}

.dispatch-table :deep(.q-table thead th) {
  background: var(--surface-2);
  color: var(--muted);
  font-weight: 600;
}

.dispatch-table :deep(.q-table__title) {
  font-size: 14px;
  font-weight: 650;
}
</style>
