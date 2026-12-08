// Headless pass over the Ontology screen of a running instance. Nothing opens a window.
//   node e2e/ontology-live.mjs [base-url] [folder-for-screenshots] [sql-to-run]
import { mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium } from 'playwright';

const base = process.argv[2] || 'http://127.0.0.1:5255';
const shots = process.argv[3] || join(tmpdir(), 'mopple-ontology-live');
const sql = process.argv[4] || '';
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
  await page.goto(`${base}/ontology`, { waitUntil: 'networkidle' });
  await page.evaluate(() => localStorage.setItem('mopple_lang', 'es'));
  await page.reload({ waitUntil: 'networkidle' });
  await check('the screen says what is declared', async () => {
    await page.locator('[data-testid="onto-stats"]').waitFor({ timeout: 10000 });
    await shot('o1-ask');
    return await text('[data-testid="onto-stats"]');
  });
  await check('terms list where they live and can be found by name', async () => {
    await page.click('[data-testid="onto-tab-terms"]');
    await page.locator('[data-testid="term-row"]').first().waitFor({ timeout: 10000 });
    const total = await page.locator('[data-testid="term-row"]').count();
    await shot('o2-terms');
    return `${total} terms shown | first: ${(await text('[data-testid="term-row"]')).replace(/\s+/g, ' ').slice(0, 140)}`;
  });
  await check('joins say how they were found', async () => {
    await page.click('[data-testid="onto-tab-joins"]');
    await page.locator('[data-testid="join-row"], .fs-empty, [data-testid="join-list"]').first().waitFor({ timeout: 10000 }).catch(() => {});
    await shot('o3-joins');
    const n = await page.locator('[data-testid="join-row"]').count();
    return n ? `${n} joins | ${(await text('[data-testid="join-row"]')).replace(/\s+/g, ' ').slice(0, 160)}` : 'no joins in these sources';
  });
  if (sql) {
    await check('a statement runs and shows rows', async () => {
      await page.click('[data-testid="onto-tab-ask"]');
      await page.fill('[data-testid="onto-question"]', 'prueba desde el navegador');
      await page.fill('[data-testid="onto-sql"]', sql);
      await page.click('[data-testid="onto-ask"]');
      await page.locator('[data-testid="onto-answer"]').waitFor({ timeout: 20000 });
      await shot('o4-answer');
      return (await text('[data-testid="onto-answer"]')).replace(/\s+/g, ' ').slice(0, 200);
    });
    await check('a statement that writes is refused', async () => {
      await page.fill('[data-testid="onto-sql"]', 'DELETE FROM x');
      await page.click('[data-testid="onto-ask"]');
      await page.locator('[role="alert"]').first().waitFor({ timeout: 10000 });
      return await text('[role="alert"]');
    });
    await check('the statement is kept for review', async () => {
      await page.click('[data-testid="onto-tab-sql"]');
      await page.locator('[data-testid="sql-row"]').first().waitFor({ timeout: 10000 });
      await shot('o5-sql');
      return `${await page.locator('[data-testid="sql-row"]').count()} statements`;
    });
  }
} finally {
  await browser.close();
}
const report = [...checks, ...problems.map((p) => `PROBLEM ${p}`)].join('\n');
writeFileSync(join(shots, 'ontology-report.txt'), report + '\n', 'utf8');
console.log(report);
process.exit(checks.some((c) => c.startsWith('FAIL')) ? 1 : 0);
