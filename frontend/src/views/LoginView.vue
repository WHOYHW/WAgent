<template>
  <q-page class="login-page row items-center justify-center">
    <div class="login-card">
      <div class="login-logo"><q-icon :name="matSchool" size="24px" /></div>
      <div class="login-title">登录「小狸」</div>
      <div class="login-hint">dev-only 签发：学号换取 60 分钟 JWT</div>

      <q-input
        v-model="studentId"
        outlined
        label="学号"
        class="login-input"
        maxlength="20"
        hint="dev-only 联调学号（不超过 20 位）"
        :disable="loading"
        :error="!!errorMsg"
        :error-message="errorMsg"
        @keydown.enter="onEnterKeydown"
      />

      <q-btn
        unelevated
        color="primary"
        label="登录"
        no-caps
        class="login-btn full-width"
        :loading="loading"
        @click="onLogin"
      />
    </div>
  </q-page>
</template>

<script setup lang="ts">
import { matSchool } from '@quasar/extras/material-icons';
import { useQuasar } from 'quasar';
import { ref } from 'vue';
import { useRouter } from 'vue-router';

import { useAuthStore } from '@/stores/auth';

const $q = useQuasar();
const auth = useAuthStore();
const router = useRouter();

const studentId = ref('');
const loading = ref(false);
const errorMsg = ref('');

// IME 安全：输入法选词的 Enter（keydown isComposing=true）不触发登录
function onEnterKeydown(e: KeyboardEvent): void {
  if (e.isComposing || e.keyCode === 229) return;
  void onLogin();
}

async function onLogin(): Promise<void> {
  if (loading.value) return;
  const id = studentId.value.trim();
  if (!id) {
    errorMsg.value = '请输入学号';
    return;
  }
  loading.value = true;
  errorMsg.value = '';
  try {
    await auth.login(id);
    $q.notify({ type: 'positive', message: `登录成功（${auth.studentId}）` });
    router.push('/chat');
  } catch (e) {
    errorMsg.value = e instanceof Error ? e.message : '登录失败';
  } finally {
    loading.value = false;
  }
}
</script>

<style scoped>
.login-page {
  background:
    radial-gradient(900px 420px at 50% -8%, rgba(23, 23, 28, 0.07), transparent 60%), var(--bg);
}

body.body--dark .login-page {
  background:
    radial-gradient(900px 420px at 50% -8%, rgba(236, 236, 240, 0.06), transparent 60%), var(--bg);
}

.login-card {
  width: 400px;
  max-width: calc(100vw - 32px);
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 18px;
  box-shadow: var(--shadow-card);
  padding: 36px 32px;
  animation: rise-in 0.35s ease both;
}

.login-logo {
  width: 52px;
  height: 52px;
  border-radius: 14px;
  background: linear-gradient(135deg, var(--ink), var(--ink-hover));
  color: var(--ink-contrast);
  display: flex;
  align-items: center;
  justify-content: center;
  margin: 0 auto;
  box-shadow: var(--shadow-card);
}

.login-title {
  text-align: center;
  font-size: 19px;
  font-weight: 700;
  margin-top: 18px;
}

.login-hint {
  text-align: center;
  font-size: 12.5px;
  color: var(--muted);
  margin-top: 6px;
}

.login-input {
  margin-top: 26px;
}

.login-input :deep(.q-field__control) {
  border-radius: 12px;
}

.login-btn {
  margin-top: 18px;
  height: 44px;
  border-radius: 12px;
  background: var(--ink);
  color: var(--ink-contrast);
}

.login-btn:hover {
  background: var(--ink-hover);
}
</style>
