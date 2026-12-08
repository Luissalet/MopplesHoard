// Headless pass over the Skills screen of a running instance. Nothing opens a window.
//   node e2e/skills-live.mjs [base-url] [folder-for-screenshots] [running app to try a shelf change on]
import { mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium } from 'playwright';

const base = process.argv[2] || 'http://127.0.0.1:5255';
const shots = process.argv[3] || join(tmpdir(), 'mopple-skills-live');
mkdirSync(shots, { recursive: true });
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const problems = [];
const checks = [];
page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error') problems.push(`console: ${m.text()}`); });
async function check(name, fn) {
  try { checks.push(`ok   ${name}: ${(await fn()) ?? ''}`); } catch (err) { checks.push(`FAIL ${name}: ${err.message.split('\n')[0]}`); }
}
const text = (sel) => page.locator(sel).first().innerText();
const shot = (name) => page.screenshot({ path: join(shots, `${name}.png`) });

try {
  await page.goto(`${base}/skills`, { waitUntil: 'networkidle' });
  await page.evaluate(() => localStorage.setItem('mopple_lang', 'en'));
  await page.reload({ waitUntil: 'networkidle' });

  await check('the bank lists its skills', async () => {
    await page.locator('[data-testid="skill-row"]').first().waitFor({ timeout: 10000 });
    await shot('1-bank');
    return `${await text('[data-testid="skills-stats"]')} | ${await page.locator('[data-testid="skill-row"]').count()} rows`;
  });
  await check('a tag narrows the list', async () => {
    const before = await text('[data-testid="skills-count"]');
    await page.locator('[data-testid="skills-facets"] .fs-chip').first().click();
    await page.waitForFunction((was) => document.querySelector('[data-testid="skills-count"]')?.textContent !== was, before, { timeout: 8000 });
    const after = await text('[data-testid="skills-count"]');
    await shot('2-tag');
    await page.locator('[data-testid="skills-facets"] .fs-chip[data-on]').first().click();
    if (before === after) throw new Error(`count did not change: ${after}`);
    return `${before} -> ${after}`;
  });
  await check('a need gets suggestions with reasons and opens the first', async () => {
    await page.fill('[data-testid="skills-need"]', 'necesito hacer una landing con scroll animado');
    await page.click('[data-testid="skills-recommend"]');
    await page.locator('[data-testid="skill-detail"]').waitFor({ timeout: 10000 });
    await page.locator('[data-testid="skill-body"] h2, [data-testid="skill-body"] p').first().waitFor({ timeout: 10000 });
    await shot('3-recommend');
    return `${await text('[data-testid="skills-count"]')} | first: ${(await text('[data-testid="skill-row"]')).replace(/\s+/g, ' ').slice(0, 120)}`;
  });
  await check('feedback is recorded', async () => {
    const before = await text('.mp-skilldetail__facts');
    await page.click('[data-testid="skill-used"]');
    await page.locator('[role="status"]').first().waitFor({ timeout: 8000 });
    const after = await text('.mp-skilldetail__facts');
    if (before === after) throw new Error('the record did not change');
    return after.replace(/\s+/g, ' ').slice(0, 100);
  });
  await check('an uncovered need is reported as a gap', async () => {
    await page.fill('[data-testid="skills-need"]', 'planchar camisas de lino sin vapor');
    await page.click('[data-testid="skills-recommend"]');
    await page.locator('[data-testid="skills-gap"]').waitFor({ timeout: 10000 });
    await shot('4-gap');
    return await text('[data-testid="skills-gap"]');
  });
  await check('sources list where the skills come from', async () => {
    await page.click('[data-testid="skills-tab-sources"]');
    await page.locator('[data-testid="source-row"]').first().waitFor({ timeout: 10000 });
    await shot('5-sources');
    return `${await page.locator('[data-testid="source-row"]').count()} sources`;
  });
  await check('apps show their shelf and take a suggested skill', async () => {
    await page.click('[data-testid="skills-tab-apps"]');
    const rows = page.locator('[data-testid="app-row"]');
    await rows.first().waitFor({ timeout: 10000 });
    const total = await rows.count();
    await rows.filter({ hasText: process.argv[4] || 'Darwin' }).first().click();
    await page.locator('[data-testid="app-view"]').waitFor({ timeout: 10000 });
    await shot('6-apps');
    const carried = page.locator('[data-testid="app-carried"]');
    const before = await carried.count();
    const add = page.locator('[data-testid="app-suggested"] button', { hasText: 'Put on shelf' }).first();
    if (!(await add.count())) return `${total} apps | carries ${before}, nothing assignable to try`;
    const name = await add.locator('xpath=ancestor::li').locator('strong').innerText();
    await add.click();
    await carried.filter({ hasText: name }).waitFor({ timeout: 30000 });
    await shot('6-apps-added');
    await carried.filter({ hasText: name }).locator('button').click();
    await carried.filter({ hasText: name }).waitFor({ state: 'detached', timeout: 30000 });
    return `${total} apps | carries ${before}; put ${name} on the shelf and took it off`;
  });
  await check('gaps list the need and it can be dismissed', async () => {
    await page.click('[data-testid="skills-tab-gaps"]');
    const row = page.locator('[data-testid="gap-row"]', { hasText: 'planchar camisas' });
    await row.waitFor({ timeout: 10000 });
    await shot('7-gaps');
    const before = await page.locator('[data-testid="gap-row"]').count();
    await row.locator('button').click();
    await row.waitFor({ state: 'detached', timeout: 8000 });
    return `${before} gaps, the test one dismissed`;
  });
  await check('the screen reads in Spanish', async () => {
    await page.selectOption('[data-testid="lang"]', 'es');
    await page.click('[data-testid="skills-tab-find"]');
    await page.locator('[data-testid="skill-row"]').first().waitFor({ timeout: 10000 });
    await page.locator('[data-testid="skill-row"]').nth(2).click();
    await page.locator('[data-testid="skill-detail"]').waitFor({ timeout: 10000 });
    await shot('8-es');
    const head = await text('.mp-screen__head');
    if (!/aprobadas/.test(head)) throw new Error(head);
    return head.replace(/\s+/g, ' ').slice(0, 140);
  });
  await page.selectOption('[data-testid="lang"]', 'en');
} finally {
  await browser.close();
}
const report = [...checks, ...problems.map((p) => `PROBLEM ${p}`)].join('\n');
writeFileSync(join(shots, 'report.txt'), report + '\n', 'utf8');
console.log(report);
process.exit(checks.some((c) => c.startsWith('FAIL')) || problems.length ? 1 : 0);
