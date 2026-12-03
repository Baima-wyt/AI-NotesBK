/**
 * MathLite 单元测试：node --test frontend/tests
 * 纯离线校验，不依赖浏览器。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const M = require("../math.js");

test("行内公式与中文混排", () => {
  const html = M.rich("求 $\\frac{1}{2}$ 的值");
  assert.match(html, /m-frac/);
  assert.match(html, /m-num">1/);
  assert.match(html, /求 /);
});

test("独立公式块", () => {
  const html = M.rich("$$\\int_0^1 x^2 dx = \\frac{1}{3}$$");
  assert.match(html, /math-display/);
  assert.match(html, /∫/);
  assert.match(html, /m-sup/);
});

test("根式与上下标", () => {
  const html = M.rich("$\\sqrt[3]{8} + x^{2} + a_{1}$");
  assert.match(html, /m-root-index">3/);
  assert.match(html, /m-radicand/);
  assert.match(html, /<sup class="m-sup">2/);
  assert.match(html, /<sub class="m-sub">1/);
});

test("分段函数与矩阵", () => {
  const cases = M.rich("$\\begin{cases} x+1, & x>0 \\\\ x-1, & x\\le 0 \\end{cases}$");
  assert.match(cases, /m-cases/);
  assert.equal((cases.match(/class="m-row"/g) || []).length, 2);
  const matrix = M.rich("$$\\begin{pmatrix} 1 & 2 \\\\ 3 & 4 \\end{pmatrix}$$");
  assert.match(matrix, /m-matrix/);
});

test("希腊字母与关系符", () => {
  const html = M.rich("$\\alpha \\times \\beta \\leq \\gamma \\neq \\infty$");
  assert.match(html, /α/);
  assert.match(html, /×/);
  assert.match(html, /≤/);
  assert.match(html, /∞/);
});

test("向量与横线", () => {
  assert.match(M.rich("$\\overrightarrow{AB}$"), /m-overarrow/);
  assert.match(M.rich("$\\overline{CD}$"), /m-overline/);
  assert.match(M.rich("$\\vec{a}$"), /m-vec/);
});

test("货币符号不被误判为公式", () => {
  const html = M.rich("价格 $5 和 $10 不是公式");
  assert.ok(!html.includes('class="math"'));
  assert.match(html, /\$5/);
  assert.match(html, /\$10/);
});

test("Markdown 粗体与代码", () => {
  const html = M.rich("**重点** 和 `code`");
  assert.match(html, /<strong>重点<\/strong>/);
  assert.match(html, /<code>code<\/code>/);
});

test("XSS 防护：用户文本全部转义", () => {
  const html = M.rich('<img src=x onerror="alert(1)"> <script>alert(2)</script>');
  assert.ok(!html.includes("<img"));
  assert.ok(!html.includes("<script"));
  assert.match(html, /&lt;script&gt;/);
});

test("公式解析失败不抛异常", () => {
  const html = M.rich("$\\frac{1}{$");
  assert.ok(typeof html === "string" && html.length > 0);
});

test("plain 摘要去定界符", () => {
  assert.equal(M.plain("已知 $x=1$，求值", 10), "已知 x=1，求值");
});
