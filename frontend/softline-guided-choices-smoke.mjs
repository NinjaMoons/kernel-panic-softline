import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import { chromium } from 'playwright-core';

const origin = new URL(process.env.IK5_SMOKE_URL);
assert.ok(['localhost', '127.0.0.1', '[::1]'].includes(origin.hostname));
const scenario = process.argv[2];
assert.ok(['office', 'editions', 'editions-baseline'].includes(scenario));
const evidence = process.env.IK5_SMOKE_EVIDENCE_DIR;
if (evidence) await mkdir(evidence, { recursive: true });
const browser = await chromium.launch({ channel: process.platform === 'win32' ? 'msedge' : undefined });
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  await page.goto(new URL('/softline', origin).href);
  const group = page.getByRole('group', { name: 'Уточнения для подбора' });
  const composer = page.getByRole('textbox', { name: 'Сообщение' });
  async function turn(action) {
    const reply = page.waitForResponse(response => new URL(response.url()).pathname === '/api/softline/consult'
      && response.request().method() === 'POST');
    await action();
    const response = await reply;
    assert.equal(response.status(), 200);
    return response.json();
  }
  async function ask(message) {
    await composer.fill(message);
    return turn(() => composer.press('Enter'));
  }
  async function choose(label) {
    return turn(() => group.getByRole('button', { name: new RegExp('^' + label, 'i') }).click());
  }
  async function snapshot(name, locator) {
    if (evidence) await locator.screenshot({ path: path.join(evidence, name + '.png') });
  }
  if (scenario === 'office') {
    await ask('Нужен Microsoft Office');
    await choose('Windows');
    await page.reload();
    await choose('Для дома');
    await group.getByRole('button', { name: /1 устройство/i }).waitFor();
    const final = await ask('7');
    assert.match(final.state.requirements, /7 устройств/);
    assert.equal(final.offers.length, 0);
    console.log('PASS Office: OS, reload, purpose and a seven-device free-text answer.');
  } else {
    const first = await ask('Помогите выбрать Meridian Studio');
    assert.equal(first.offers.length, 4);
    const renew = group.getByRole('button', { name: /^продление/i });
    await renew.waitFor();
    if (scenario === 'editions') assert.match(await renew.innerText(), /2 позиции/);
    await snapshot('01-license', page.locator('.sl-turn').last());
    const second = await choose('продление');
    assert.equal(second.offers.length, 2);
    await page.reload();
    const mac = group.getByRole('button', { name: /^macOS/i });
    await mac.waitFor();
    if (scenario === 'editions') assert.match(await mac.innerText(), /Meridian Studio Professional/);
    await snapshot('02-platform', page.locator('.sl-turn').last());
    const final = await choose('macOS');
    assert.deepEqual(final.offers.map(offer => offer.offer_id), ['FAM-4']);
    await page.locator('.sl-turn').last().getByText('Meridian Studio Professional для macOS', { exact: true }).first().waitFor();
    await snapshot('03-edition', page.locator('.sl-turn').last());
    console.log('PASS Meridian: four cards, renewal leaves two, reload restores choice, macOS selects FAM-4.');
  }
} finally {
  await browser.close();
}
