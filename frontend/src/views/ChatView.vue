<template>
  <q-page class="chat-page">
    <!-- 左侧历史会话侧栏（22 v1.5：仿 DeepSeek——品牌头 + 开启新对话按钮 +
         时间分组（今天/昨天/7天内/更早）+ 极简条目（纯 preview + 相对时间，
         当前会话高亮、hover 淡背景）；宽屏占位、窄屏悬浮抽屉） -->
    <aside class="history-sidebar" :class="{ collapsed: !historyOpen }">
      <div class="history-inner">
        <div class="history-head">
          <span class="history-title">小狸</span>
          <div class="history-head-actions">
            <button
              type="button"
              class="icon-btn"
              title="刷新列表"
              :disabled="loadingSessions"
              @click="loadSessions"
            >
              <q-icon :name="matRefresh" size="15px" />
            </button>
            <button type="button" class="icon-btn" title="收起侧栏" @click="historyOpen = false">
              <q-icon :name="matChevronLeft" size="16px" />
            </button>
          </div>
        </div>

        <button
          type="button"
          class="new-chat-btn"
          :disabled="store.streaming || store.restoring"
          @click="onNewChat"
        >
          <q-icon :name="matAdd" size="16px" />
          开启新对话
        </button>

        <div v-if="loadingSessions" class="history-state">加载中…</div>
        <div v-else-if="sessionsError" class="history-state">
          {{ sessionsError }}
          <button type="button" class="history-retry" @click="loadSessions">重试</button>
        </div>
        <div v-else-if="sessions.length === 0" class="history-state">暂无历史会话</div>
        <div v-else class="history-list">
          <template v-for="group in groupedSessions" :key="group.label">
            <div class="group-label">{{ group.label }}</div>
            <button
              v-for="row in group.rows"
              :key="row.session_id"
              type="button"
              class="session-item"
              :class="{ active: store.sessionId === row.session_id }"
              :disabled="store.streaming || store.restoring"
              :title="`#${row.message_count} 条消息 · ${row.status === 'active' ? '进行中' : '已过期'}`"
              @click="onPickSession(row)"
            >
              <span class="session-preview">{{ row.preview || '（空会话）' }}</span>
              <span class="session-time">{{ relTime(row.updated_at) }}</span>
            </button>
          </template>
        </div>
      </div>
    </aside>

    <!-- 收起态触发控件：仅一个按钮，不遮挡主内容 -->
    <button
      v-if="!historyOpen"
      type="button"
      class="history-expand"
      title="展开历史会话"
      @click="toggleHistory"
    >
      <q-icon :name="matHistory" size="14px" />
      历史会话
    </button>

    <div class="chat-main">
      <div class="chat-scroll" ref="scrollRef">
        <div class="chat-column">
          <!-- 历史恢复提示（loadSession 设置，发送首条消息即清） -->
          <div v-if="store.restoredNote" class="restored-note">{{ store.restoredNote }}</div>

          <template v-if="store.messages.length === 0">
            <div class="chat-empty">
              <div class="empty-mark"><q-icon :name="matForum" size="22px" /></div>
              <div class="empty-title">有什么可以帮你？</div>
              <div class="empty-sub">课表 / 成绩 / 图书借阅 / 制度问答</div>
              <div class="empty-chips">
                <button
                  v-for="s in SUGGESTIONS"
                  :key="s"
                  type="button"
                  class="chip"
                  @click="draft = s"
                >
                  {{ s }}
                </button>
              </div>
            </div>
          </template>

          <template v-for="(m, i) in store.messages" :key="m.seq">
            <!-- 用户消息 -->
            <div v-if="m.role === 'user'" class="turn-user">
              <div class="bubble-user">{{ m.content }}</div>
            </div>

            <!-- 助手回合（组件内 computed 缓存 Markdown 渲染） -->
            <AssistantTurn v-else :turn="m" :streaming="isStreamingTurn(i)" />
          </template>
        </div>
      </div>

      <!-- 输入区 -->
      <div class="composer-wrap">
        <div class="composer">
          <q-input
            v-model="draft"
            borderless
            autogrow
            type="textarea"
            class="composer-input"
            :disable="store.streaming"
            placeholder="输入问题，Enter 发送"
            @keydown.enter="onEnterKeydown"
          />
          <q-btn
            v-if="!store.streaming"
            round
            unelevated
            class="send-btn"
            :icon="matArrowUpward"
            size="12px"
            :disable="!draft.trim()"
            @click="onSend"
          />
          <q-btn
            v-else
            round
            unelevated
            class="stop-btn"
            :icon="matStop"
            size="12px"
            @click="store.abort()"
          />
        </div>
        <div class="composer-hint">Enter 发送 · Shift+Enter 换行 · 内容由 AI 生成，请注意甄别</div>
      </div>
    </div>
  </q-page>
</template>

<script setup lang="ts">
import {
  matAdd,
  matArrowUpward,
  matChevronLeft,
  matForum,
  matHistory,
  matRefresh,
  matStop,
} from '@quasar/extras/material-icons';
import { useQuasar } from 'quasar';
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';

import { listSessions } from '@/api/sessions';
import type { SessionSummary } from '@/types/agent';
import AssistantTurn from '@/components/AssistantTurn.vue';
import { useChatStore } from '@/stores/chat';

const store = useChatStore();
const $q = useQuasar();
const draft = ref('');
const scrollRef = ref<HTMLElement | null>(null);

// 空态建议：点击直接填入输入框
const SUGGESTIONS = [
  '我今天的课表是什么？',
  '帮我查一下未归还的图书',
  '查一下一卡通余额',
  '期末考试安排在哪里可以查到？',
];

function isStreamingTurn(index: number): boolean {
  return (
    store.streaming &&
    index === store.messages.length - 1 &&
    store.messages[index].role === 'assistant'
  );
}

// ---- 滚动策略 ----
// 判定「贴底」（阈值 120px）：只有贴底才自动跟随，翻历史阅读不被打断
function nearBottom(el: HTMLElement): boolean {
  return el.scrollHeight - el.scrollTop - el.clientHeight < 120;
}

// 流式跟随：rAF 合帧 + 即时赋值（临时关掉 smooth）。
// smooth 与每 50ms 一次的 token flush 组合会动画堆积——上一次动画未达目标就被
// 新赋值打断，表现为滚动跟不上、停在半路；即时赋值每帧只落一次，无抖动。
function stickToBottom(): void {
  const el = scrollRef.value;
  if (!el || !nearBottom(el)) return;
  if (stickRaf !== null) return; // 同帧多次触发合并为一次
  stickRaf = requestAnimationFrame(() => {
    stickRaf = null;
    if (!nearBottom(el)) return; // rAF 迟到期间用户已翻历史，不跳
    el.style.scrollBehavior = 'auto';
    el.scrollTop = el.scrollHeight;
    el.style.scrollBehavior = '';
  });
}

let stickRaf: number | null = null;

// 终态落底：等 markdown/代码块完成布局（nextTick + 一帧 rAF）后平滑滚到最新消息
async function settleToLatest(): Promise<void> {
  await nextTick();
  await new Promise((r) => requestAnimationFrame(r));
  const el = scrollRef.value;
  if (!el || !nearBottom(el)) return;
  el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
}

// 强制到底（发消息 / 首次加载）：即时、无动画，避免从旧位置慢慢滑
function forceToBottom(): void {
  const el = scrollRef.value;
  if (!el) return;
  el.style.scrollBehavior = 'auto';
  el.scrollTop = el.scrollHeight;
  el.style.scrollBehavior = '';
}

// 消息数量 / 最新回合内容长度 / 终态文案（error、abort 停止提示）变化时跟随。
// 键覆盖流式 flush（content 增长）与回合追加；终态兜底由 streaming watch 负责。
watch(
  () => {
    const last = store.messages[store.messages.length - 1];
    return `${store.messages.length}:${last?.content.length ?? 0}:${last?.error ?? ''}`;
  },
  () => stickToBottom(),
);

// 回合终态（done/error/abort → streaming 翻转）：content 不再变化的最后时刻
// 也平滑固定到最新消息位置
watch(
  () => store.streaming,
  (streaming) => {
    if (!streaming) void settleToLatest();
  },
);

// 窗口尺寸变化：仅贴底时跟随，不劫持用户位置
const onResize = (): void => stickToBottom();

function onSend(): void {
  const content = draft.value.trim();
  if (!content || store.streaming) return;
  draft.value = '';
  forceToBottom();
  void store.send(content);
}

// ---- 历史会话侧栏（22 O2 → v1.4 侧栏化：loading/error/内联重试保留）----

// 默认展开态按交互习惯定：宽屏（≥1024px）默认展开（IM 常态），窄屏默认收起
const historyOpen = ref(window.innerWidth >= 1024);
const sessions = ref<SessionSummary[]>([]);
const loadingSessions = ref(false);
const sessionsError = ref<string | null>(null);

async function loadSessions(): Promise<void> {
  loadingSessions.value = true;
  sessionsError.value = null;
  try {
    sessions.value = (await listSessions(20)).items;
  } catch (e) {
    sessionsError.value = e instanceof Error ? e.message : '加载失败';
  } finally {
    loadingSessions.value = false;
  }
}

// 展开/收起触发（v1.3 新鲜度策略延续：每次展开都重拉；列表是只读 GET，
// 流式进行中打开/刷新无副作用，切换会话的守卫在 onPickSession/loadSession 内）
function toggleHistory(): void {
  if (historyOpen.value) {
    historyOpen.value = false;
    return;
  }
  historyOpen.value = true;
  void loadSessions();
}

// ---- DeepSeek 式时间分组（v1.5）：今天 / 昨天 / 7 天内 / 更早 ----

const groupedSessions = computed<{ label: string; rows: SessionSummary[] }[]>(() => {
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const dayMs = 86_400_000;
  const buckets: Record<string, SessionSummary[]> = {
    今天: [],
    昨天: [],
    '7 天内': [],
    更早: [],
  };
  for (const row of sessions.value) {
    const t = new Date(row.updated_at).getTime();
    if (isNaN(t)) buckets['更早'].push(row);
    else if (t >= startOfToday) buckets['今天'].push(row);
    else if (t >= startOfToday - dayMs) buckets['昨天'].push(row);
    else if (t >= startOfToday - 7 * dayMs) buckets['7 天内'].push(row);
    else buckets['更早'].push(row);
  }
  return Object.entries(buckets)
    .filter(([, rows]) => rows.length > 0)
    .map(([label, rows]) => ({ label, rows }));
});

// 条目右侧时间：今天的只显时:分，其余显 月/日（列表内单行极简，秒级细节进 title 提示）
function relTime(iso: string): string {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const startOfToday = new Date().setHours(0, 0, 0, 0);
  const pad = (n: number): string => String(n).padStart(2, '0');
  if (d.getTime() >= startOfToday) return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

// 开启新对话（DeepSeek 语义）：清当前上下文回到空态；空态出现即是反馈，不弹通知。
// 后端既有「session_id 为空 → 静默新建」语义承接下一条消息，编排层零改动
function onNewChat(): void {
  if (store.streaming || store.restoring) return;
  store.reset();
}

async function onPickSession(row: SessionSummary): Promise<void> {
  if (store.streaming) return;
  try {
    await store.loadSession(row.session_id);
    // 窄屏（<768px，侧栏为悬浮抽屉态）选中后自动收起让位对话区；宽屏保持展开
    if (window.innerWidth < 768) historyOpen.value = false;
    forceToBottom(); // 回放灌入后直接置底，无慢滑动画
    if (row.status !== 'active') {
      $q.notify({ type: 'info', message: '该会话已过期，发送新消息将开启新会话' });
    }
  } catch (e) {
    $q.notify({
      type: 'negative',
      message: e instanceof Error ? e.message : '恢复失败，请重试',
    });
  }
}

// IME 安全：中文输入法选词的 Enter（keydown isComposing=true）不发送；Shift+Enter 换行
function onEnterKeydown(e: KeyboardEvent): void {
  if (e.isComposing || e.keyCode === 229) return;
  if (e.shiftKey) return;
  e.preventDefault();
  onSend();
}

onMounted(() => {
  forceToBottom();
  window.addEventListener('resize', onResize, { passive: true });
  if (historyOpen.value) void loadSessions(); // 宽屏默认展开：首屏即加载列表
});

onUnmounted(() => {
  window.removeEventListener('resize', onResize);
  if (stickRaf !== null) cancelAnimationFrame(stickRaf);
});
</script>

<style scoped>
.chat-page {
  /* 封顶到视口（56px = 顶栏高度）：Quasar q-page 只有 min-height 保底不封顶，
     内容一高整页被撑开、真实滚动落在 documentElement 上，.chat-scroll 的
     JS 跟随滚动随之失效（浏览器实测根因）。封顶后 .chat-scroll 才是滚动容器 */
  height: calc(100vh - 56px);
  display: flex;
  flex-direction: row; /* v1.4：左侧历史侧栏 + 右侧对话主区 */
  position: relative;
  padding: 0;
  background: var(--bg);
  overflow: hidden;
}

/* ---- 左侧历史会话侧栏（v1.4）---- */

.history-sidebar {
  width: 280px;
  flex: 0 0 auto;
  overflow: hidden; /* 收起动画期间内容被裁剪而非重排 */
  border-right: 1px solid var(--border);
  background: var(--surface);
  display: flex;
  transition:
    width 0.22s ease,
    border-color 0.22s ease;
}

.history-sidebar.collapsed {
  width: 0;
  border-right-color: transparent;
}

/* 内层定宽：宽度动画时文字不回流重排，只被整体裁剪/露出 */
.history-inner {
  width: 280px;
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  padding: 12px;
  box-sizing: border-box;
}

.history-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.history-head-actions {
  display: flex;
  align-items: center;
  gap: 2px;
}

.history-title {
  font-size: 15px;
  font-weight: 700;
}

/* 头部图标按钮（刷新/收起）：DeepSeek 式低调图标态 */
.icon-btn {
  border: none;
  background: none;
  color: var(--muted);
  cursor: pointer;
  padding: 4px;
  border-radius: 8px;
  display: inline-flex;
  transition:
    color 0.15s,
    background 0.15s;
}

.icon-btn:hover:not(:disabled) {
  color: var(--text);
  background: var(--surface-2);
}

.icon-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.history-retry {
  border: none;
  background: none;
  color: var(--ink);
  font-size: 12.5px;
  cursor: pointer;
  padding: 4px 6px;
  border-radius: 8px;
}

.history-state {
  padding: 18px 4px;
  text-align: center;
  font-size: 13px;
  color: var(--muted);
}

/* 开启新对话：DeepSeek 式全宽胶囊主按钮 */
.new-chat-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
  border: 1px solid var(--border);
  background: var(--surface-2);
  color: var(--text);
  border-radius: 12px;
  padding: 9px 0;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  margin-bottom: 10px;
  transition:
    background 0.15s,
    border-color 0.15s;
}

.new-chat-btn:hover:not(:disabled) {
  background: var(--surface-3);
  border-color: var(--border-strong);
}

.new-chat-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* 列表占满侧栏剩余高度独立滚动，不与对话区滚动耦合 */
.history-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

/* 分组标题：DeepSeek 式灰色小字 */
.group-label {
  font-size: 11.5px;
  color: var(--muted);
  padding: 10px 8px 4px;
}

/* 极简条目：preview 单行 + 右侧相对时间；hover 淡背景，当前会话常亮 */
.session-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  border: none;
  background: none;
  color: var(--text);
  text-align: left;
  border-radius: 10px;
  padding: 8px 10px;
  font-size: 13.5px;
  cursor: pointer;
  transition: background 0.15s;
}

.session-item:hover:not(:disabled) {
  background: var(--surface-2);
}

.session-item.active {
  background: var(--surface-3);
}

.session-item:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.session-preview {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.session-time {
  flex: 0 0 auto;
  font-size: 11.5px;
  color: var(--muted);
}

/* 收起态触发控件：悬浮于对话区左上角 */
.history-expand {
  position: absolute;
  top: 10px;
  left: 16px;
  z-index: 20;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--muted);
  border-radius: 999px;
  padding: 5px 12px;
  font-size: 12px;
  cursor: pointer;
  box-shadow: var(--shadow-card);
  transition:
    border-color 0.15s,
    color 0.15s;
}

.history-expand:hover {
  border-color: var(--border-strong);
  color: var(--text);
}

/* 窄屏：展开态侧栏改为悬浮抽屉，不挤压对话区 */
@media (max-width: 767px) {
  .history-sidebar:not(.collapsed) {
    position: absolute;
    left: 0;
    top: 0;
    bottom: 0;
    z-index: 30;
    box-shadow: var(--shadow-card);
  }
}

/* ---- 对话主区 ---- */

.chat-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.chat-scroll {
  flex: 1;
  overflow-y: auto;
  min-height: 0;
  scroll-behavior: smooth;
}

.chat-column {
  max-width: 780px;
  margin: 0 auto;
  padding: 24px 16px 8px;
}

/* ---- 空态 ---- */

.chat-empty {
  padding-top: 14vh;
  text-align: center;
  animation: rise-in 0.4s ease both;
}

.empty-mark {
  width: 52px;
  height: 52px;
  margin: 0 auto;
  border-radius: 16px;
  background: linear-gradient(135deg, var(--ink), var(--ink-hover));
  color: var(--ink-contrast);
  display: flex;
  align-items: center;
  justify-content: center;
  box-shadow: var(--shadow-card);
}

.empty-title {
  margin-top: 18px;
  font-size: 22px;
  font-weight: 700;
  letter-spacing: 0.3px;
}

.empty-sub {
  margin-top: 8px;
  font-size: 13px;
  color: var(--muted);
}

.empty-chips {
  margin-top: 20px;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.chip {
  border: 1px solid var(--border);
  background: var(--surface);
  border-radius: 999px;
  padding: 7px 14px;
  font-size: 13px;
  color: var(--text);
  cursor: pointer;
  transition:
    border-color 0.15s,
    background 0.15s,
    transform 0.15s;
}

.chip:hover {
  border-color: var(--border-strong);
  background: var(--surface-2);
  transform: translateY(-1px);
}

/* ---- 消息 ---- */

.turn-user {
  display: flex;
  justify-content: flex-end;
  margin: 16px 0;
  animation: rise-in 0.28s ease both;
}

.bubble-user {
  max-width: 78%;
  background: var(--bubble-user-bg);
  border-radius: 18px;
  padding: 10px 16px;
  font-size: 15px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

/* ---- 恢复提示 ---- */

.restored-note {
  text-align: center;
  font-size: 12px;
  color: var(--muted);
  background: var(--surface-2);
  border: 1px dashed var(--border);
  border-radius: 10px;
  padding: 7px 12px;
  margin-bottom: 8px;
}

/* ---- 输入区 ---- */

.composer-wrap {
  padding: 8px 16px 14px;
}

.composer {
  max-width: 780px;
  margin: 0 auto;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 18px;
  padding: 6px 8px 6px 16px;
  display: flex;
  align-items: flex-end;
  gap: 8px;
  box-shadow: var(--shadow-card);
  transition:
    border-color 0.15s,
    box-shadow 0.15s;
}

.composer:focus-within {
  border-color: var(--ink);
  box-shadow: 0 0 0 3px var(--ring);
}

.composer-input {
  flex: 1;
}

.composer-input :deep(.q-field__native) {
  font-size: 15px;
  line-height: 1.5;
  max-height: 160px;
  padding-top: 8px;
  padding-bottom: 8px;
}

.composer-input :deep(.q-field) {
  padding: 0;
}

.composer-input :deep(.q-field__marginal) {
  display: none;
}

.send-btn {
  background: var(--ink);
  color: var(--ink-contrast);
  margin-bottom: 4px;
}

.send-btn:hover {
  background: var(--ink-hover);
}

.send-btn.disabled,
.send-btn:disabled {
  background: var(--border-strong);
  color: var(--ink-contrast);
}

.stop-btn {
  background: var(--bad);
  color: var(--ink-contrast);
  margin-bottom: 4px;
}

.composer-hint {
  text-align: center;
  font-size: 11px;
  color: var(--muted);
  margin-top: 8px;
}
</style>
