// ESLint 平面配置（eslint 9）：Vue 3 essential + typescript-eslint recommended + Prettier 兼容层
// 格式化交给 Prettier（npm run format），本配置只管代码质量，不管风格。

import prettierConfig from 'eslint-config-prettier'
import globals from 'globals'
import pluginVue from 'eslint-plugin-vue'
import { defineConfigWithVueTs, vueTsConfigs } from '@vue/eslint-config-typescript'

export default defineConfigWithVueTs(
  { ignores: ['dist/**', 'coverage/**', 'node_modules/**'] },
  pluginVue.configs['flat/essential'],
  vueTsConfigs.recommended,
  {
    languageOptions: {
      globals: { ...globals.browser },
    },
    rules: {
      // App.vue 单词组件名属 Vue 约定，不拆词
      'vue/multi-word-component-names': ['error', { ignores: ['App'] }],
    },
  },
  prettierConfig,
)
