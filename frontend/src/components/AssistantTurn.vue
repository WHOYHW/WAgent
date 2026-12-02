<template>
  <div class="turn-assistant">
    <!-- 过程事件：thinking / 工具调用 -->
    <div v-if="turn.events.length > 0" class="process-block">
      <div v-for="(ev, j) in turn.events" :key="j" class="process-line">
        <q-icon
          v-if="ev.kind === 'thinking'"
          :name="matPsychology"
          size="14px"
          class="process-icon"
        />
        <q-icon
          v-else
          :name="matHandyman"
          size="14px"
          :class="
            ev.ok === undefined
              ? 'process-icon-pending'
              : ev.ok
                ? 'process-icon-ok'
                : 'process-icon-bad'
          "
        />
        <span class="process-text">{{ describeEvent(ev) }}</span>
        <!-- 溯源 / 降级标注（stale_cache 必须可见，禁止静默返回过期数据） -->
        <span v-if="ev.meta?.is_stale" class="tag tag-warn">
          陈旧缓存 · {{ ev.meta.synced_at }}
        </span>
        <span v-else-if="ev.meta" class="tag"> {{ sourceLabel(ev.meta.source) }} · 实时 </span>
      </div>
    </div>

    <!-- 红线拦截横幅（blocked=true 时必有兜底文案） -->
    <div v-if="turn.blocked" class="banner banner-danger">
      <q-icon :name="matGppBad" size="18px" />
      <span>
        该请求已被安全策略拦截，已为你生成人工工单
        <span v-if="turn.handoffTicketId">（工单号 #{{ turn.handoffTicketId }}）</span>
      </span>
    </div>

    <!-- 错误（终态 error 帧 / 流前异常） -->
    <div v-else-if="turn.error" class="banner banner-warn">
      <q-icon :name="matErrorOutline" size="18px" />
      <span>{{ turn.error }}</span>
    </div>

    <!-- 正文：computed 缓存 markdown 解析，内容不变不重跑 -->
    <div
      v-if="turn.content"
      class="bubble-assistant markdown"
      :class="{ 'bubble-streaming': streaming }"
      v-html="html"
    />
    <div v-else-if="!turn.error" class="thinking-row">
      <q-spinner-dots size="18px" class="thinking-spinner" />
      <span>{{ turn.blocked ? '安全拦截处理中…' : '思考中…' }}</span>
    </div>

    <!-- 复制（流式结束后出现） -->
    <div v-if="canCopy" class="assist-actions">
      <button type="button" class="copy-btn" @click="onCopy">
        <q-icon :name="copied ? matCheck : matContentCopy" size="13px" />
        <span>{{ copied ? '已复制' : '复制' }}</span>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import {
  matCheck,
  matContentCopy,
  matErrorOutline,
  matGppBad,
  matHandyman,
  matPsychology,
} from '@quasar/extras/material-icons';
import { computed, ref } from 'vue';

import { describeEvent, sourceLabel } from '@/stores/chat';
import { renderMarkdown } from '@/utils/markdown';
import type { ChatTurn } from '@/types/agent';

const props = defineProps<{
  turn: ChatTurn;
  streaming: boolean; // 该回合是否正在流式输出（尾部光标）
}>();

// 缓存锚点：仅本回合 content 变化才重跑解析；输入框打字等无关状态不触发
const html = computed(() => renderMarkdown(props.turn.content));

const canCopy = computed(() => !props.streaming && props.turn.content.length > 0);

const copied = ref(false);
let copiedTimer: ReturnType<typeof setTimeout> | null = null;

async function onCopy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.turn.content);
    copied.value = true;
    if (copiedTimer) clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => (copied.value = false), 1600);
  } catch {
    // 剪贴板权限被拒时静默失败（HTTPS/localhost 之外不可用）
  }
}
</script>

<style scoped>
.turn-assistant {
  margin: 16px 0;
  font-size: 15px;
  line-height: 1.7;
  animation: rise-in 0.28s ease both;
}

.bubble-assistant {
  white-space: pre-wrap;
  word-break: break-word;
}

/* Markdown 正文排版 */
.markdown .md-p {
  margin: 0;
}

.markdown .md-h {
  margin: 14px 0 6px;
  font-weight: 650;
  line-height: 1.4;
}

.markdown h4.md-h {
  font-size: 16px;
}

.markdown h5.md-h {
  font-size: 15px;
}

.markdown .md-ul,
.markdown .md-ol {
  margin: 6px 0;
  padding-left: 22px;
}

.markdown .md-ul {
  list-style: disc;
}

.markdown .md-ol {
  list-style: decimal;
}

.markdown li {
  margin: 3px 0;
}

.markdown .md-code {
  font-family: ui-monospace, 'Cascadia Code', Consolas, 'Courier New', monospace;
  font-size: 0.88em;
  background: var(--surface-3);
  border: 1px solid var(--border);
  border-radius: 5px;
  padding: 1.5px 5px;
}

.markdown .md-pre {
  background: var(--surface-3);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  overflow-x: auto;
  margin: 8px 0;
}

.markdown .md-pre code {
  font-family: ui-monospace, 'Cascadia Code', Consolas, 'Courier New', monospace;
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
}

.markdown .md-link {
  color: var(--text);
  text-decoration: underline;
  text-underline-offset: 3px;
  text-decoration-color: var(--border-strong);
}

.markdown .md-link:hover {
  text-decoration-color: var(--text);
}

/* 流式尾部光标 */
.bubble-streaming::after {
  content: '';
  display: inline-block;
  width: 8px;
  height: 16px;
  margin-left: 3px;
  vertical-align: -2px;
  background: var(--text);
  border-radius: 2px;
  animation: caret-blink 1s steps(1) infinite;
}

/* 复制按钮 */
.assist-actions {
  margin-top: 6px;
  display: flex;
}

.copy-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 1px solid var(--border);
  background: transparent;
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 12px;
  color: var(--muted);
  cursor: pointer;
  transition:
    color 0.15s,
    border-color 0.15s;
}

.copy-btn:hover {
  color: var(--text);
  border-color: var(--border-strong);
}

/* 过程事件 */
.process-block {
  margin-bottom: 8px;
}

.process-line {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
  line-height: 20px;
}

.process-icon {
  color: var(--muted);
}

.process-icon-pending {
  color: var(--muted);
  animation: tool-pulse 1.2s ease-in-out infinite;
}

.process-icon-ok {
  color: var(--ok);
}

.process-icon-bad {
  color: var(--bad);
}

@keyframes tool-pulse {
  0%,
  100% {
    opacity: 0.45;
  }
  50% {
    opacity: 1;
  }
}

.process-text {
  margin-right: 2px;
}

.tag {
  font-size: 11px;
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 1px 8px;
  color: var(--muted);
  background: var(--surface);
  white-space: nowrap;
}

.tag-warn {
  color: var(--warn-text);
  border-color: var(--warn-border);
  background: var(--warn-bg);
}

/* 横幅 */
.banner {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  border: 1px solid;
  border-radius: 10px;
  padding: 10px 12px;
  font-size: 13px;
  margin-bottom: 10px;
}

.banner-danger {
  background: var(--danger-bg);
  border-color: var(--danger-border);
  color: var(--bad);
}

.banner-warn {
  background: var(--warn-bg);
  border-color: var(--warn-border);
  color: var(--warn-text);
}

.thinking-row {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  font-size: 13px;
  padding: 2px 0;
}

.thinking-spinner {
  color: var(--ink);
}
</style>
