import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import { chromium } from 'playwright-core';

const origin = new URL(process.env.IK5_SMOKE_URL || 'http://127.0.0.1:18757');
assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(origin.hostname));
const evidence = process.env.IK5_SMOKE_EVIDENCE_DIR;
if (evidence) await mkdir(evidence, { recursive: true });
const channel = process.env.IK5_SMOKE_CHANNEL || (process.platform === 'win32' ? 'msedge' : undefined);
const browser = await chromium.launch({ channel });
try {
  for (const [width, height] of [[1440, 900], [390, 844], [320, 740]]) {
    const context = await browser.newContext({ viewport: { width, height }, baseURL: origin.origin });
    const page = await context.newPage();
    await page.goto('/softline');
    await page.getByRole('heading', { name: 'Подбор программного обеспечения' }).waitFor();
    const starter = page.getByRole('button', { name: /Знаю продукт/ });
    await starter.waitFor();
    if (evidence) await page.screenshot({ path: path.join(evidence, 'client-' + width + '.png') });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'overflow at ' + width);
    await starter.click();
    const composer = page.getByRole('textbox', { name: 'Сообщение' });
    const draft = await composer.inputValue();
    assert.ok(draft.trim());
    await page.getByRole('link', { name: 'Softline — к текущей консультации' }).click();
    assert.equal(await composer.inputValue(), draft);
    const manager = page.getByRole('navigation', { name: 'Рабочие места' }).getByRole('link', { name: /менеджера/i });
    const popup = context.waitForEvent('page');
    await manager.click();
    const rolePage = await popup;
    await rolePage.waitForURL('**/softline?manager=quote');
    assert.equal(await composer.inputValue(), draft);
    await context.close();
    console.log('PASS customer workspace ' + width + 'x' + height);
  }
} finally {
  await browser.close();
}
