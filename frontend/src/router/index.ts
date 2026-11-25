import { createRouter, createWebHistory } from 'vue-router';

import { useAuthStore } from '@/stores/auth';
import { useChatStore } from '@/stores/chat';

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/chat' },
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
    },
    {
      path: '/chat',
      name: 'chat',
      component: () => import('@/views/ChatView.vue'),
    },
    {
      path: '/reminders',
      name: 'reminders',
      component: () => import('@/views/RemindersView.vue'),
    },
  ],
});

// 全局守卫：无令牌或令牌已过期一律回登录页
// （401 响应兜底登出也走这里；expiresAt 前台过期判断让挂着不动的页面也能及时拦截）
router.beforeEach((to) => {
  const auth = useAuthStore();
  if (to.path === '/login') return;
  if (!auth.isAuthenticated) return '/login';
  if (auth.expiresAt !== null && auth.expiresAt <= Date.now()) {
    useChatStore().reset(); // D8：过期登出同时清空对话（静态 import 无循环）
    auth.logout();
    return '/login';
  }
});

export default router;
