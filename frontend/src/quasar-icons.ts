// Quasar 内部组件图标 SVG 化：默认 icon-set 用 material-icons 字体类名，
// 本项目实际用到的内部图标（QSelect 下拉箭头 / QTable 排序分页 / Notify 类型图标）
// 覆盖为 @quasar/extras 的 SVG path 字符串（按名导入可摇树）。
// 其余键保留默认类名——对应组件未使用，因此 main.ts 可删掉全量字体 CSS（省一个字体请求）。

import {
  matArrowDropDown,
  matArrowUpward,
  matCheckCircle,
  matChevronLeft,
  matChevronRight,
  matFirstPage,
  matInfo,
  matLastPage,
  matPriorityHigh,
  matWarning,
} from '@quasar/extras/material-icons';
import type { QuasarIconSet } from 'quasar';
import baseSet from 'quasar/icon-set/material-icons';

export const svgIconSet: QuasarIconSet = {
  ...baseSet,
  // Notify 按类型的图标（positive/negative/warning/info），沿用默认集的映射形状
  type: {
    positive: matCheckCircle,
    negative: matWarning,
    info: matInfo,
    warning: matPriorityHigh,
  },
  arrow: { ...baseSet.arrow, dropdown: matArrowDropDown }, // QSelect 下拉箭头
  table: {
    ...baseSet.table,
    arrowUp: matArrowUpward, // 排序
    warning: matWarning,
    firstPage: matFirstPage,
    prevPage: matChevronLeft,
    nextPage: matChevronRight,
    lastPage: matLastPage,
  },
};
