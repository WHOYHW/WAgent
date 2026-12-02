import { describe, expect, it } from 'vitest';

import { renderMarkdown } from './markdown';

describe('renderMarkdown', () => {
  it('普通段落保持文本并转义 HTML', () => {
    const html = renderMarkdown('你好 <script>alert(1)</script>');
    expect(html).toBe('<p class="md-p">你好 &lt;script&gt;alert(1)&lt;/script&gt;</p>');
  });

  it('标题映射到 h4/h5', () => {
    expect(renderMarkdown('# 大标题')).toContain('<h4 class="md-h">大标题</h4>');
    expect(renderMarkdown('## 小标题')).toContain('<h5 class="md-h">小标题</h5>');
    expect(renderMarkdown('### 更小标题')).toContain('<h5 class="md-h">更小标题</h5>');
  });

  it('无序与有序列表', () => {
    expect(renderMarkdown('- 甲\n- 乙')).toBe('<ul class="md-ul"><li>甲</li><li>乙</li></ul>');
    expect(renderMarkdown('1. 一\n2. 二')).toBe('<ol class="md-ol"><li>一</li><li>二</li></ol>');
  });

  it('行内元素：粗体 / 斜体 / 行内代码 / 链接', () => {
    const html = renderMarkdown('**粗** 与 *斜* 与 `code` 与 [站](https://a.b)');
    expect(html).toContain('<strong>粗</strong>');
    expect(html).toContain('<em>斜</em>');
    expect(html).toContain('<code class="md-code">code</code>');
    expect(html).toContain('href="https://a.b"');
  });

  it('行内代码内容不被粗斜体二次解析（先挖占位再回填）', () => {
    const html = renderMarkdown('`a*b*c`');
    expect(html).toBe('<p class="md-p"><code class="md-code">a*b*c</code></p>');
    expect(html).not.toContain('<em>');
  });

  it('行内代码内容不被链接规则二次解析，粗体与代码可共存', () => {
    const html = renderMarkdown('**x** `[y](https://z.com)`');
    expect(html).toContain('<strong>x</strong>');
    expect(html).toContain('<code class="md-code">[y](https://z.com)</code>');
    expect(html).not.toContain('href=');
  });

  it('链接仅放行 http(s) 协议', () => {
    const html = renderMarkdown('[x](javascript:alert(1))');
    expect(html).not.toContain('href="javascript');
    expect(html).toContain('javascript:alert(1)'); // 仅作为纯文本展示
  });

  it('围栏代码块整体转义且不解析行内语法', () => {
    const html = renderMarkdown('```\n**not bold** <b>\n```');
    expect(html).toContain('<pre class="md-pre"><code>**not bold** &lt;b&gt;</code></pre>');
    expect(html).not.toContain('<strong>');
  });

  it('未闭合围栏：剩余行全部收进代码块', () => {
    const html = renderMarkdown('```\nline1\nline2');
    expect(html).toContain('<pre class="md-pre"><code>line1\nline2</code></pre>');
  });

  it('空输入返回空串', () => {
    expect(renderMarkdown('')).toBe('');
  });
});
