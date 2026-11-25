// 会话身份（Pinia）：dev-only 签发的 JWT + localStorage 持久化。
// 真实统一身份认证属阶段二；此处 token 由后端 /dev/token 签发（60 分钟）。
// 注意：本模块不 import api/client（client 依赖本 store，防循环引用）。

import { computed, ref } from 'vue';
import { defineStore } from 'pinia';

import type { DevTokenResponse } from '@/types/agent';

const STORAGE_KEY = 'wagent.auth';

interface SavedAuth {
  token: string;
  studentId: string;
  expiresAt: number;
}

function loadSaved(): SavedAuth | null {
  if (typeof localStorage === 'undefined') return null;
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null') as SavedAuth | null;
    // 过期即不恢复（后端 401 也会兜底登出）
    if (saved?.token && saved.expiresAt > Date.now()) return saved;
  } catch {
    /* 脏数据当未登录 */
  }
  return null;
}

export const useAuthStore = defineStore('auth', () => {
  const saved = loadSaved();
  const token = ref<string | null>(saved?.token ?? null);
  const studentId = ref<string | null>(saved?.studentId ?? null); // 脱敏回显
  const expiresAt = ref<number | null>(saved?.expiresAt ?? null);

  const isAuthenticated = computed(() => token.value !== null);

  /** 学号换令牌（dev-only 端点；失败抛出中文 detail）。 */
  async function login(studentIdInput: string): Promise<void> {
    const resp = await fetch('/dev/token', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ student_id: studentIdInput }),
    });
    if (!resp.ok) {
      let msg = `签发失败（HTTP ${resp.status}）`;
      try {
        const body = await resp.json();
        if (typeof body?.detail === 'string') msg = body.detail;
      } catch {
        /* keep default */
      }
      throw new Error(msg);
    }
    const data = (await resp.json()) as DevTokenResponse;
    token.value = data.token;
    studentId.value = data.student_id;
    expiresAt.value = Date.now() + data.expires_minutes * 60_000;
    persist();
  }

  function logout(): void {
    token.value = null;
    studentId.value = null;
    expiresAt.value = null;
    if (typeof localStorage !== 'undefined') localStorage.removeItem(STORAGE_KEY);
  }

  function persist(): void {
    if (typeof localStorage === 'undefined') return;
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        token: token.value,
        studentId: studentId.value,
        expiresAt: expiresAt.value,
      }),
    );
  }

  return { token, studentId, expiresAt, isAuthenticated, login, logout };
});
