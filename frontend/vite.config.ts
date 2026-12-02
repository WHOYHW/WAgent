/// <reference types="vitest/config" />
import { fileURLToPath, URL } from 'node:url'

import { quasar } from '@quasar/vite-plugin'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

// dev proxy 同源转发到后端（backend 目录 `uvicorn app.main:app --reload`，8000 端口）。
// 不开后端 CORS：后端 CORS 中间件只放行 POST/OPTIONS（main.py:150），跨域 GET
// /agent/reminders/stats 会卡预检——proxy 走同源，后端零配置改动。
const BACKEND = 'http://localhost:8000'

export default defineConfig({
  plugins: [vue(), quasar()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    proxy: {
      '/agent': { target: BACKEND, changeOrigin: true },
      '/dev': { target: BACKEND, changeOrigin: true },
      '/health': { target: BACKEND, changeOrigin: true },
    },
  },
  test: {
    environment: 'node',
    include: ['src/**/*.spec.ts'],
  },
})
