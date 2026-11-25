import { Quasar, Notify, Dialog } from 'quasar';
import langZhCn from 'quasar/lang/zh-CN';
import { createPinia } from 'pinia';
import { createApp } from 'vue';

import App from './App.vue';
import router from './router';
import { svgIconSet } from './quasar-icons';
import 'quasar/src/css/index.sass';
import './styles/main.css';

createApp(App)
  .use(Quasar, {
    plugins: { Notify, Dialog },
    lang: langZhCn,
    iconSet: svgIconSet, // SVG 化内部图标，无需 material-icons 字体 CSS
    config: { dark: 'auto' },
  })
  .use(createPinia())
  .use(router)
  .mount('#app');
