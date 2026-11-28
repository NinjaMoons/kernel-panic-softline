import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { chromium } from 'playwright-core';

const root = fileURLToPath(new URL('.', import.meta.url));
const componentPath = fileURLToPath(new URL('./src/softline/DialogHistory.tsx', import.meta.url));
const cssPath = fileURLToPath(new URL('./src/softline/dialogHistory.css', import.meta.url));
const source = readFileSync(componentPath, 'utf8');
const css = readFileSync(cssPath, 'utf8');

test('history stays closed, scoped and free of extra requests', () => {
  assert.match(source, /import '\.\/dialogHistory\.css'/);
  assert.match(source, /if \(open\) void load\(\)/);
  assert.match(css, /#b82037/);
  for (const label of ['История диалогов', 'Загружаем историю…',
    'Не удалось загрузить историю. Текущий диалог доступен.', 'Сохранённых диалогов пока нет.',
    'Повторить загрузку', 'Показать ещё', "item.title || 'Диалог'"]) {
    assert.ok(source.includes(label), label);
  }
  assert.doesNotMatch(source, /\{' · '\}|setInterval|setTimeout|role="dialog"|aria-modal|<dialog/);
  assert.match(source, /<span className="sl-history-title">/);
  assert.match(source, /<time className="sl-history-time"/);
  assert.doesNotMatch(css, /position:\s*fixed|#[0-9a-fA-F]*115d49/);
});

const dir = mkdtempSync(path.join(tmpdir(), 'sl-history-ui-'));
const harness = path.join(dir, 'harness.tsx');
const outfile = path.join(dir, 'app.js');
const componentImport = componentPath.replaceAll('\\', '/');
const cssImport = cssPath.replaceAll('\\', '/');
writeFileSync(harness, `import { createRoot } from 'react-dom/client';
import { DialogHistory } from '${componentImport}';
import css from '${cssImport}';

const style = document.createElement('style');
style.textContent = css;
document.head.appendChild(style);
const state = { activeId: undefined, disabled: false, version: 1 };
window.__selected = [];
const root = createRoot(document.getElementById('root'));
function render() {
  root.render(<DialogHistory activeId={state.activeId} disabled={state.disabled} version={state.version}
    onSelect={(id) => { window.__selected.push(id); }} />);
}
window.__set = (patch) => { Object.assign(state, patch); render(); };
render();
`);
buildSync({
  entryPoints: [harness], outfile, bundle: true, format: 'iife', platform: 'browser',
  jsx: 'automatic', loader: { '.css': 'text' }, absWorkingDir: root,
  nodePaths: [path.join(root, 'node_modules')],
  define: { 'process.env.NODE_ENV': '"development"' },
});
const bundle = readFileSync(outfile);

const first = {
  session_id: '11111111-1111-4111-8111-111111111111',
  title: 'Astra Linux для отдела закупок',
  updated_at: '2026-11-27T09:15:00.000Z',
  message_count: 4,
};
const second = {
  session_id: '22222222-2222-4222-8222-222222222222',
  title: 'ДлинноеНазваниеДиалогаПроРедакциюИЧислоМестБезПробелов',
  updated_at: '2026-11-28T07:40:00.000Z',
  message_count: 42,
};
const hits = [];
const queue = [];
const server = createServer(async (request, response) => {
  const url = new URL(request.url ?? '/', 'http://127.0.0.1');
  if (url.pathname === '/app.js') {
    response.writeHead(200, { 'content-type': 'text/javascript; charset=utf-8', 'cache-control': 'no-store' });
    response.end(bundle);
    return;
  }
  if (url.pathname === '/api/softline/journal/sessions') {
    hits.push(`${request.method} ${url.search}`);
    const next = queue.shift();
    const result = next ? await next(url) : { status: 500, body: { detail: 'unexpected' } };
    response.writeHead(result.status, { 'content-type': 'application/json', 'cache-control': 'no-store' });
    response.end(JSON.stringify(result.body));
    return;
  }
  response.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
  response.end(`<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  * { box-sizing: border-box; }
  body { margin: 0; }
  button { border-radius: 9px; border: 1px solid transparent; padding: .66rem 1rem; background: #2549bd; color: #fff; font-weight: 650; }
  button:hover:not(:disabled) { background: #1d3997; }
  button:disabled { opacity: .55; }
  button:focus-visible { outline: 2px solid #3157da; }
  .sl-chat { --sl-accent: #115d49; background: #fff; }
  .sl-chat button:not(.secondary) { background: var(--sl-accent); color: #fff; }
  .sl-chat button:not(.secondary):hover:not(:disabled) { background: #0b4435; }
  h1, h2, h3, p, ul, dl { margin: 0; }
</style></head><body><section class="sl-chat"><div id="root"></div></section><script src="/app.js"></script></body></html>`);
});

let browser;
after(async () => {
  if (browser) await browser.close();
  await new Promise(resolve => server.close(resolve));
  rmSync(dir, { recursive: true, force: true });
});

test('history affordance at 390px keeps labels, selection, retry and pagination', async () => {
  await new Promise((resolve, reject) => server.listen(0, '127.0.0.1', error => error ? reject(error) : resolve()));
  const { port } = server.address();
  let launched;
  for (const channel of ['msedge', 'chrome']) {
    try {
      browser = await chromium.launch({ channel, headless: true });
      launched = channel;
      break;
    } catch { /* try the other installed browser */ }
  }
  assert.ok(browser, 'Edge or Chrome is required for the history UI check');
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true });
  await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'networkidle' });
  await page.evaluate(() => window.__set({ version: 2 }));
  await page.waitForTimeout(250);
  assert.deepEqual(hits, [], 'closed history must not request sessions');

  queue.push(() => new Promise(resolve => setTimeout(() => resolve(
    { status: 200, body: { items: [first, second], next_cursor: 'page-2' } }), 200)));
  const toggle = page.getByRole('button', { name: 'История диалогов' });
  await toggle.tap();
  assert.match(await page.getByRole('status').innerText(), /Загружаем историю…/);
  await page.getByRole('list').waitFor();
  assert.deepEqual(hits, ['GET ?limit=20']);
  assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
  assert.equal(await page.locator('.sl-history-icon').count(), 1);
  const background = await toggle.evaluate(element => getComputedStyle(element).backgroundColor);
  const iconColor = await page.locator('.sl-history-icon').evaluate(element => getComputedStyle(element).color);
  assert.equal(background, 'rgb(255, 255, 255)');
  assert.equal(iconColor, 'rgb(184, 32, 55)');

  const row = page.getByRole('button', { name: /Astra Linux/ });
  const titleBox = await row.locator('.sl-history-title').boundingBox();
  const timeBox = await row.locator('time').boundingBox();
  assert.ok(titleBox && timeBox && timeBox.y >= titleBox.y + titleBox.height - 1);
  assert.equal(await row.locator('.sl-history-title').innerText(), first.title);
  const expectedTime = await page.evaluate(iso => new Date(iso).toLocaleString('ru-RU'), first.updated_at);
  assert.equal(await row.locator('time').innerText(), expectedTime);
  assert.doesNotMatch(await row.innerText(), /·|11111111|42/);
  const box = await row.boundingBox();
  assert.ok(box && box.width >= 44 && box.height >= 44 && box.x >= 0 && box.x + box.width <= 391);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= 391));

  await page.waitForTimeout(300);
  assert.equal(hits.length, 1, 'open history must not poll');
  await toggle.focus();
  await page.keyboard.press('ArrowDown');
  assert.match(await page.evaluate(() => document.activeElement?.innerText ?? ''), /Astra Linux/);
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  assert.deepEqual(await page.evaluate(() => window.__selected), [second.session_id]);
  await page.evaluate(id => window.__set({ activeId: id }), second.session_id);
  const current = page.getByRole('button', { name: /ДлинноеНазвание/ });
  assert.equal(await current.getAttribute('aria-current'), 'true');
  const currentBox = await current.boundingBox();
  await page.touchscreen.tap(currentBox.x + currentBox.width / 2, currentBox.y + 8);
  assert.deepEqual(await page.evaluate(() => window.__selected), [second.session_id]);
  const rail = await current.evaluate(element => getComputedStyle(element).boxShadow);
  assert.match(rail, /rgb\(184,\s*32,\s*55\)/);

  queue.push(() => ({ status: 500, body: {} }));
  await page.getByRole('button', { name: 'Показать ещё' }).tap();
  await page.getByRole('alert').waitFor();
  assert.match(await page.getByRole('alert').innerText(), /Не удалось загрузить историю/);
  assert.equal(await page.getByRole('listitem').count(), 2);
  queue.push(url => {
    assert.equal(url.searchParams.get('cursor'), 'page-2');
    return { status: 200, body: { items: [{
      session_id: '33333333-3333-4333-8333-333333333333',
      title: 'Третий диалог', updated_at: '2026-11-26T06:00:00.000Z', message_count: 1,
    }], next_cursor: null } };
  });
  await page.getByRole('button', { name: 'Повторить загрузку' }).tap();
  await page.getByRole('button', { name: 'Третий диалог' }).waitFor();
  assert.equal(await page.getByRole('button', { name: 'Показать ещё' }).count(), 0);
  assert.equal(hits.length, 3);

  await toggle.focus();
  await page.keyboard.press('Escape');
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
  await page.evaluate(() => window.__set({ version: 4 }));
  await page.waitForTimeout(250);
  assert.equal(hits.length, 3, 'closing history must not load another page');
  assert.equal(launched, launched);
});
