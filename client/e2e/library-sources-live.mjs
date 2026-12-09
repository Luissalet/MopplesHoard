// Headless pass over the Library and Sources screens of a running instance. Nothing opens a window.
// Meant for a test instance filled with invented data (a query that matches more than one page, a passage
// repeated in several documents, and a refresh plan); see README "Checking the interface".
//   node e2e/library-sources-live.mjs [base-url] [folder-for-screenshots] [query] [passage-query] [source-to-refresh]
import { mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium } from 'playwright';

const base = process.argv[2] || 'http://127.0.0.1:5255';
const shots = process.argv[3] || join(tmpdir(), 'mopple-library-live');
const query = process.argv[4] || 'river';
const passageQuery = process.argv[5] || 'deposit';
const source = process.argv[6] || '';
mkdirSync(shots, { recursive: true });

let browser;
try {
  browser = await chromium.launch({ headless: true });
} catch (err) {
  console.log(`skipped: no headless browser (${err.message.split('\n')[0]})`);
  process.exit(0);
}
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const problems = [];
const checks = [];
page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error') problems.push(`console: ${m.text()}`); });
async function check(name, fn) {
  try { checks.push(`ok   ${name}: ${(await fn()) ?? ''}`); } catch (err) { checks.push(`FAIL ${name}: ${err.message.split('\n')[0]}`); }
}
const sel = (id) => `[data-testid="${id}"]`;
const text = async (s) => (await page.locator(s).first().innerText()).replace(/\s+/g, ' ').trim();
const shot = (name, full = true) => page.screenshot({ path: join(shots, `${name}.png`), fullPage: full });
const summary = () => text(sel('library-mode'));
async function waitSummary(pattern) {
  await page.waitForFunction(
    ([s, p]) => { const el = document.querySelector(s); return el && new RegExp(p).test(el.textContent || '') && !document.querySelector('[data-busy]'); },
    [sel('library-mode'), pattern.source], { timeout: 15000 });
  return summary();
}
async function search(q) {
  await page.fill(sel('library-query'), q);
  await page.click(sel('library-submit'));
  await page.waitForFunction(() => !document.querySelector('[aria-busy="true"]'), null, { timeout: 15000 });
}

try {
  await page.goto(`${base}/library`, { waitUntil: 'networkidle' });
  await page.evaluate(() => localStorage.setItem('mopple_lang', 'en'));
  await page.reload({ waitUntil: 'networkidle' });

  await check('empty state before any search', async () => {
    await page.locator('text=Nothing searched yet').waitFor({ timeout: 8000 });
    await shot('L01-empty-1440', false);
  });

  await check('documents: first page with the exact total', async () => {
    await search(query);
    const s = await waitSummary(/^1–\d+ of \d+/);
    const n = await page.locator(sel('library-hit')).count();
    await shot('L02-documents-1440');
    return `${s} | ${n} hits`;
  });

  await check('next and previous page', async () => {
    await page.click(sel('library-next'));
    const second = await waitSummary(/^21–/);
    const focused = await page.evaluate(() => document.activeElement?.getAttribute('data-testid'));
    if (focused !== 'library-mode') throw new Error(`focus on ${focused}`);
    await shot('L03-page2-1440');
    await page.click(sel('library-prev'));
    const first = await waitSummary(/^1–/);
    return `${second} -> ${first}`;
  });

  await check('match: all the words, then only with the text', async () => {
    await search(`${query} delta`);
    const any = await waitSummary(/of \d+/);
    await page.selectOption(sel('library-match'), 'all');
    const allWords = await waitSummary(/of \d+|results?/);
    await page.selectOption(sel('library-match'), 'text');
    const textOnly = await waitSummary(/of \d+|results?/);
    return `any: ${any.split(' · ')[0]} | all: ${allWords.split(' · ')[0]} | text: ${textOnly.split(' · ')[0]}`;
  });

  await check('order: most recent', async () => {
    await page.selectOption(sel('library-match'), 'any');
    await waitSummary(/of \d+/);
    const before = await text(`${sel('library-hit')} strong`);
    await page.selectOption(sel('library-order'), 'recent');
    await waitSummary(/of \d+/);
    const after = await text(`${sel('library-hit')} strong`);
    await shot('L04-recent-1440');
    await page.selectOption(sel('library-order'), 'relevance');
    await waitSummary(/of \d+/);
    return `first by relevance "${before}" / by date "${after}"`;
  });

  await check('type and source app filters', async () => {
    await page.selectOption(sel('library-kind'), 'document');
    const app = (await page.locator(`${sel('library-hit')} .mp-hit__head .fs-muted`).first().innerText()).trim();
    await page.fill(sel('library-app'), app);
    await search(query);
    const s = await waitSummary(/of \d+|results?/);
    const apps = new Set(await page.locator(`${sel('library-hit')} .mp-hit__head .fs-muted`).allInnerTexts());
    if (apps.size !== 1 || !apps.has(app)) throw new Error(`apps ${[...apps].join(',')}`);
    await page.fill(sel('library-app'), '');
    await page.selectOption(sel('library-kind'), '');
    return `${app}: ${s.split(' · ')[0]}`;
  });

  await check('passages: quoted text, readable locator, also in other documents', async () => {
    await search(passageQuery);
    await page.click(sel('library-granularity-passage'));
    await waitSummary(/passages/);
    const n = await page.locator(sel('library-passage')).count();
    const locator = await text(sel('library-locator'));
    const toggle = page.locator(sel('library-alsoin-toggle')).first();
    await toggle.waitFor({ timeout: 5000 });
    const label = (await toggle.innerText()).trim();
    await toggle.click();
    const expanded = await toggle.getAttribute('aria-expanded');
    const others = await page.locator(`${sel('library-alsoin')} li`).count();
    await shot('L05-passages-1440');
    if (expanded !== 'true' || !others) throw new Error(`expanded ${expanded}, ${others} listed`);
    return `${n} passages | locator "${locator}" | ${label} -> ${others} listed`;
  });

  await check('passages per document and paging of passages', async () => {
    await search(query);
    const two = await waitSummary(/passages/);
    await page.selectOption(sel('library-per-document'), '1');
    const one = await waitSummary(/passages/);
    return `per document 2: ${two.split(' · ')[0]} | 1: ${one.split(' · ')[0]}`;
  });

  await check('the view switch answers the arrow keys', async () => {
    await page.focus(sel('library-granularity-passage'));
    await page.keyboard.press('ArrowLeft');
    const checked = await page.getAttribute(sel('library-granularity-document'), 'aria-checked');
    const focused = await page.evaluate(() => document.activeElement?.getAttribute('data-testid'));
    await waitSummary(/documents/);
    if (checked !== 'true' || focused !== 'library-granularity-document') throw new Error(`${checked} ${focused}`);
    await page.keyboard.press('Tab');
    return `then Tab to ${await page.evaluate(() => document.activeElement?.getAttribute('data-testid'))}`;
  });

  await check('a query that matches nothing', async () => {
    await page.selectOption(sel('library-match'), 'all');
    await search('zzqx nothingmatches');
    await page.locator('text=No results').waitFor({ timeout: 8000 });
    await page.selectOption(sel('library-match'), 'any');
    return await summary();
  });

  await check('Sources: refresh table and vector coverage', async () => {
    await page.click(sel('nav-sources'));
    await page.locator(sel('refresh-table')).waitFor({ timeout: 10000 });
    await page.locator(sel('vectors')).waitFor({ timeout: 10000 });
    await shot('S01-sources-1440');
    const rows = await page.locator(`${sel('refresh-table')} tbody tr`).allInnerTexts();
    return `${rows.length} sources | ${await text(sel('vectors-items'))} | ${await text(sel('vectors-filler'))}`;
  });

  await check('Refresh now: confirmation and live state', async () => {
    const name = source || (await page.locator(`${sel('refresh-table')} tbody tr .mp-table__name`).first().innerText()).trim();
    await page.click(sel(`refresh-run-${name}`));
    await page.locator(sel('refresh-confirm')).waitFor({ timeout: 5000 });
    await page.waitForTimeout(400);
    await shot('S02-confirm-1440', false);
    await page.click(sel('refresh-confirm-run'));
    const live = await page.locator(`${sel(`refresh-row-${name}`)} ${sel('refresh-result')}`).innerText();
    await page.locator(sel('refresh-notice')).waitFor({ timeout: 90000 });
    await shot('S03-refreshed-1440');
    return `${name}: "${live}" then "${await text(sel('refresh-notice'))}" | row: ${await text(sel(`refresh-row-${name}`))}`;
  });

  await check('Spanish', async () => {
    await page.selectOption(sel('lang'), 'es');
    await page.locator('text=Refresco periódico').waitFor({ timeout: 8000 });
    await shot('S04-sources-es-1440');
    await page.click(sel('nav-library'));
    await search(passageQuery);
    await page.click(sel('library-granularity-passage'));
    await waitSummary(/pasajes/);
    await page.locator(sel('library-alsoin-toggle')).first().click();
    await shot('L06-passages-es-1440');
    return await summary();
  });

  await check('390 px wide', async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload({ waitUntil: 'networkidle' });
    await search(query);
    await waitSummary(/de \d+/);
    await shot('L07-documents-390');
    await page.click(sel('library-granularity-passage'));
    await waitSummary(/pasajes/);
    await page.locator(sel('library-alsoin-toggle')).first().click().catch(() => {});
    await shot('L08-passages-390');
    await page.click(sel('nav-sources'));
    await page.locator(sel('refresh-table')).waitFor({ timeout: 10000 });
    await shot('S05-sources-390');
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (overflow > 1) throw new Error(`page is ${overflow}px wider than the screen`);
    return 'no horizontal overflow';
  });

  await check('the other screens still open', async () => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const seen = [];
    for (const [nav, mark] of [['skills', 'mp-skillscreen'], ['ontology', ''], ['brain', ''], ['entities', ''], ['review', '']]) {
      await page.click(sel(`nav-${nav}`));
      await page.waitForURL(new RegExp(`/${nav}`));
      await page.waitForLoadState('networkidle');
      if (mark) await page.locator(`.${mark}`).waitFor({ timeout: 8000 });
      seen.push(nav);
      await shot(`R-${nav}-1440`, false);
    }
    return seen.join(', ');
  });
} finally {
  await browser.close();
}

console.log(checks.join('\n'));
if (problems.length) console.log(`Browser errors:\n  ${problems.join('\n  ')}`);
else console.log('Browser errors: none');
console.log(`Screenshots: ${shots}`);
process.exit(checks.some((c) => c.startsWith('FAIL')) || problems.length ? 1 : 0);
