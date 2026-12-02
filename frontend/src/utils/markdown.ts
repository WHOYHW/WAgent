/**
 * 轻量 Markdown 渲染（零依赖，纯函数）。
 *
 * 安全模型：全部文本先经 escapeHtml 转义，再由本模块注入白名单标签，
 * 链接仅放行 http(s) 协议，不产生任何原样 HTML 注入面。
 * 面向 LLM 流式回复的常见结构：标题 / 列表 / 粗斜体 / 行内代码 / 代码块 / 链接。
 */

function escapeHtml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/** 行内元素：s 必须已经过 escapeHtml。code span 先挖出占位，防止其内容被粗斜体/链接规则二次解析。 */
function inline(s: string): string {
  const codes: string[] = [];
  s = s.replace(/`([^`]+)`/g, (_m, code: string) => {
    codes.push(`<code class="md-code">${code}</code>`);
    return `\u0000${codes.length - 1}\u0000`;
  });
  s = s
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\*([^*]+)\*/g, '<em>$1</em>')
    .replace(
      /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
      '<a class="md-link" href="$2" target="_blank" rel="noopener noreferrer">$1</a>',
    );
  // 占位符回填（占位符本身不受行内规则影响，保证 code 内容原样输出）
  return s.replace(/\u0000(\d+)\u0000/g, (_m, idx: string) => codes[Number(idx)]);
}

const LIST_RE = /^\s*[-*•]\s+/;
const ORDERED_RE = /^\s*\d+[.、．]\s+/;
const HEADING_RE = /^(#{1,3})\s+(.*)$/;
const FENCE_RE = /^\s*```/;

export function renderMarkdown(src: string): string {
  const lines = src.split('\n');
  const out: string[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // 围栏代码块（流中未闭合时，剩余行全部收进块内）
    if (FENCE_RE.test(line)) {
      const buf: string[] = [];
      i += 1;
      while (i < lines.length && !FENCE_RE.test(lines[i])) {
        buf.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1; // 跳过闭合围栏
      out.push(`<pre class="md-pre"><code>${escapeHtml(buf.join('\n'))}</code></pre>`);
      continue;
    }

    // 标题：映射到 h4/h5，避免盖过正文层级
    const h = HEADING_RE.exec(line);
    if (h) {
      const tag = h[1].length === 1 ? 'h4' : 'h5';
      out.push(`<${tag} class="md-h">${inline(escapeHtml(h[2]))}</${tag}>`);
      i += 1;
      continue;
    }

    // 无序列表
    if (LIST_RE.test(line)) {
      const items: string[] = [];
      while (i < lines.length && LIST_RE.test(lines[i])) {
        items.push(`<li>${inline(escapeHtml(lines[i].replace(LIST_RE, '')))}</li>`);
        i += 1;
      }
      out.push(`<ul class="md-ul">${items.join('')}</ul>`);
      continue;
    }

    // 有序列表
    if (ORDERED_RE.test(line)) {
      const items: string[] = [];
      while (i < lines.length && ORDERED_RE.test(lines[i])) {
        items.push(`<li>${inline(escapeHtml(lines[i].replace(ORDERED_RE, '')))}</li>`);
        i += 1;
      }
      out.push(`<ol class="md-ol">${items.join('')}</ol>`);
      continue;
    }

    // 空行
    if (line.trim() === '') {
      i += 1;
      continue;
    }

    // 段落：连续普通行合并在一个 <p>，换行符交给 CSS pre-wrap 呈现
    const buf: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !FENCE_RE.test(lines[i]) &&
      !HEADING_RE.test(lines[i]) &&
      !LIST_RE.test(lines[i]) &&
      !ORDERED_RE.test(lines[i])
    ) {
      buf.push(lines[i]);
      i += 1;
    }
    out.push(`<p class="md-p">${inline(escapeHtml(buf.join('\n')))}</p>`);
  }

  return out.join('');
}
