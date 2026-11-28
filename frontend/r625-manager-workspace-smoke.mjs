/** Real synthetic jury stand. Set IK5_SMOKE_URL, IK5_MANAGER_PASSWORD and optionally IK5_SMOKE_EVIDENCE_DIR. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { chromium } from 'playwright-core';

const origin = new URL(process.env.IK5_SMOKE_URL || 'http://127.0.0.1:18726');
assert.ok(origin.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(origin.hostname));
const password = process.env.IK5_MANAGER_PASSWORD;
assert.ok(password, 'Supply the temporary password of the local synthetic jury stand.');
const evidence = process.env.IK5_SMOKE_EVIDENCE_DIR;
if (evidence) await mkdir(evidence, { recursive: true });
const channel = process.env.IK5_SMOKE_CHANNEL || (process.platform === 'win32' ? 'msedge' : undefined);
const browser = await chromium.launch({ channel });
const results = [];

try {
  const buyer = await browser.newContext({ baseURL: origin.origin });
  const health = await (await buyer.request.get('/api/health')).json();
  assert.equal(health.catalog.revision, 'synthetic-r610-evidence-v1-a');
  assert.equal(health.catalog.count, 5);
  assert.equal(health.features.model, false);
  assert.equal((await buyer.request.get('/api/softline/journal/bootstrap')).status(), 200);
  const session = randomUUID();
  const question = 'Нужна отсрочка платежа по лицензии для команды проекта AX-' + session.slice(0, 4).toUpperCase() + '.';
  const seed = await buyer.request.post('/api/softline/consult', {
    data: { session_id: session, request_id: randomUUID(), message: question },
  });
  assert.equal(seed.status(), 200);
  const sessionUrl = '/api/softline/journal/sessions/' + session;

  for (const [width, height] of [[1440, 900], [390, 844]]) {
    const manager = await browser.newContext({ viewport: { width, height }, baseURL: origin.origin });
    const page = await manager.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.name));
    await page.goto('/softline?manager=quote');
    await page.getByLabel('Пароль менеджера').fill(password);
    await page.getByRole('button', { name: 'Войти', exact: true }).click();
    const inbox = page.getByRole('region', { name: 'Ждут ответа менеджера' });
    const open = inbox.getByRole('button', { name: question, exact: true });
    await open.waitFor();
    assert.equal(await page.locator('.manager-content > *').first().getAttribute('id'), 'manager-inbox');
    const nav = page.getByRole('navigation', { name: 'Разделы кабинета' });
    const names = await nav.getByRole('link').allTextContents();
    assert.equal(names[0], 'Входящие');
    assert.ok(names.includes('Заявки на КП') && names.includes('База знаний'));
    if (width === 390) {
      const navigation = await nav.boundingBox();
      const queue = await inbox.boundingBox();
      assert.ok(navigation.y + navigation.height <= queue.y, 'Mobile navigation must be above the queue.');
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    if (evidence) await page.screenshot({ path: path.join(evidence, 'manager-' + width + '.png') });
    await nav.getByRole('link', { name: 'Журнал', exact: true }).click();
    assert.equal(await page.evaluate(() => document.activeElement.id), 'manager-journal');
    await page.getByRole('button', { name: 'Загрузить записи' }).click();
    await page.getByRole('region', { name: 'Журнал консультаций' }).locator('summary').filter({ hasText: question }).waitFor();
    await nav.getByRole('link', { name: 'Входящие', exact: true }).click();
    await open.click();
    const replyBox = inbox.getByLabel('Ответ этому клиенту');
    await replyBox.waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    if (width === 390) {
      const reply = 'Ответ оператора на тестовый запрос сохранён в этом диалоге.';
      await replyBox.fill(reply);
      await inbox.getByRole('button', { name: 'Записать в сессию клиента' }).click();
      await inbox.getByText('Ответ отправлен клиенту.').waitFor();
      const history = await (await buyer.request.get(sessionUrl)).json();
      assert.equal(history.filter(e => e.outcome === 'manager_reply' && e.answer === reply).length, 1);
      const outsider = await browser.newContext({ baseURL: origin.origin });
      await outsider.request.get('/api/softline/journal/bootstrap');
      assert.deepEqual(await (await outsider.request.get(sessionUrl)).json(), []);
      await outsider.close();
    }
    assert.deepEqual(errors, []);
    results.push({ width, height, navigation_links: names.length, inbox_first: true, overflow: false,
      focuses_section: true, owner_reply_checked: width === 390 });
    await manager.close();
  }
  await buyer.close();
} finally {
  await browser.close();
}
if (evidence) await writeFile(path.join(evidence, 'manager-workspace.json'), JSON.stringify(results, null, 2) + '\n');
console.log(JSON.stringify(results));
