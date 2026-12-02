<template>
  <q-layout view="hHh lpR fFf">
    <q-header class="app-header">
      <div class="app-header-inner">
        <div class="brand">
          <div class="brand-mark"><q-icon :name="matSchool" size="18px" /></div>
          <span class="brand-name">小狸 · 校园助手</span>
        </div>

        <q-tabs v-if="auth.isAuthenticated" class="nav-tabs" dense no-caps inline>
          <q-tab name="chat" label="对话" :icon="matChat" :to="{ name: 'chat' }" />
          <q-tab
            name="reminders"
            label="提醒"
            :icon="matNotifications"
            :to="{ name: 'reminders' }"
          />
        </q-tabs>

        <q-space />

        <div v-if="auth.studentId" class="user-chip">
          <span class="user-avatar">{{ auth.studentId.slice(-2) }}</span>
          <span class="user-id">{{ auth.studentId }}</span>
        </div>
        <q-btn
          v-if="auth.isAuthenticated"
          flat
          round
          dense
          :icon="matLogout"
          size="13px"
          class="logout-btn"
          @click="onLogout"
        >
          <q-tooltip>退出登录</q-tooltip>
        </q-btn>
      </div>
    </q-header>

    <q-page-container>
      <router-view />
    </q-page-container>
  </q-layout>
</template>

<script setup lang="ts">
import { matChat, matLogout, matNotifications, matSchool } from '@quasar/extras/material-icons';
import { useRouter } from 'vue-router';

import { useAuthStore } from '@/stores/auth';
import { useChatStore } from '@/stores/chat';

const auth = useAuthStore();
const chat = useChatStore();
const router = useRouter();

function onLogout(): void {
  chat.reset(); // 丢弃本地会话并中止进行中的流
  auth.logout();
  router.push('/login');
}
</script>

<style scoped>
.app-header {
  background: var(--header-blur);
  color: var(--text);
  border-bottom: 1px solid var(--border);
  backdrop-filter: blur(14px) saturate(1.4);
  -webkit-backdrop-filter: blur(14px) saturate(1.4);
}

.app-header-inner {
  max-width: 1080px;
  margin: 0 auto;
  height: 56px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 16px;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
}

.brand-mark {
  width: 30px;
  height: 30px;
  border-radius: 9px;
  background: linear-gradient(135deg, var(--ink), var(--ink-hover));
  color: var(--ink-contrast);
  display: flex;
  align-items: center;
  justify-content: center;
  box-shadow: var(--shadow-card);
}

.brand-name {
  font-size: 15px;
  font-weight: 650;
  letter-spacing: 0.2px;
}

/* 药丸式导航：激活项浮起为圆角块 */
.nav-tabs {
  margin-left: 12px;
}

.nav-tabs :deep(.q-tab) {
  min-height: 34px;
  margin: 0 2px;
  padding: 0 14px;
  border-radius: 999px;
  color: var(--muted);
  transition:
    background 0.15s,
    color 0.15s;
}

.nav-tabs :deep(.q-tab:hover) {
  background: var(--surface-3);
}

.nav-tabs :deep(.q-tab__label) {
  font-size: 13.5px;
}

.nav-tabs :deep(.q-tab--active) {
  color: var(--text);
  background: var(--surface-3);
}

.nav-tabs :deep(.q-tab--active .q-tab__label) {
  font-weight: 600;
}

.nav-tabs :deep(.q-tab__indicator) {
  display: none;
}

.user-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 3px 12px 3px 3px;
  background: var(--surface);
}

.user-avatar {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: var(--surface-2);
  border: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 600;
  color: var(--text);
}

.user-id {
  font-size: 12.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.logout-btn {
  color: var(--muted);
}

.logout-btn:hover {
  color: var(--text);
}
</style>
