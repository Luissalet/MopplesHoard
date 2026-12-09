// Headless pass over the item page, News and the dates of the Library on a running test instance. Nothing opens a
// window. Meant for an instance with invented data (see README "Checking the interface"): a document
// hoard://kafka/document/lease-7 with fragments page:1..3 and links, notes of writer, sources of darwin, a work item
// hoard://kafka/document/work-1 (sphere work, project acme) and one operational refresh-status item.
//   node e2e/item-recent-live.mjs [base-url] [folder-for-screenshots]
import { mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium } from 'playwright';

const base = process.argv[2] || 'http://127.0.0.1:5391';
const shots = process.argv[3] || join(tmpdir(), 'mopple-item-recent');
mkdirSync(shots, { recursive: true });

let browser;
try {
  browser = await chromium.launch({ headless: true });
} catch (err) {
  console.log(`skipped: no headless browser (${err.message.split('\n')[0]})`);
  process.exit(0);
}
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await context.newPage();
const problems = [];
const checks = [];
page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
page.on('console', (m) => {
  // The item of another scope answers 404 on purpose; the browser logs it as a failed resource.
  if (m.type() === 'error' && !/status of 404/.test(m.text())) problems.push(`console: ${m.text()}`);
});
async function check(name, fn) {
  try { checks.push(`ok   ${name}: ${(await fn()) ?? ''}`); } catch (err) { checks.push(`FAIL ${name}: ${err.message.split('\n')[0]}`); }
}
const sel = (id) => `[data-testid="${id}"]`;
const text = async (s) => (await page.locator(s).first().innerText()).replace(/\s+/g, ' ').trim();
const shot = (name, full = true) => page.screenshot({ path: join(shots, `${name}.png`), fullPage: full });
function expect(cond, message) {
  if (!cond) throw new Error(message);
}
const LEASE = encodeURIComponent('hoard://kafka/document/lease-7');
async function settled() {
  await page.waitForFunction(() => !document.querySelector('[data-busy]') && !document.querySelector('[data-state="loading"]'), null, { timeout: 15000 });
  await page.waitForTimeout(150);
}

try {
  await page.goto(`${base}/library`, { waitUntil: 'networkidle' });
  await page.evaluate(() => localStorage.setItem('mopple_lang', 'en'));

  await check('item page by direct address jumps to its fragment', async () => {
    await page.goto(`${base}/item?uri=${LEASE}&locator=${encodeURIComponent('page:2')}`, { waitUntil: 'networkidle' });
    await settled();
    expect((await text(sel('item-title'))) === 'Harbour flat lease', 'title');
    const current = page.locator('[data-testid="item-fragment"][data-current]');
    expect((await current.count()) === 1, 'one current fragment');
    expect((await current.innerText()).includes('monthly rent'), 'page 2 is current');
    const focused = await page.evaluate(() => document.activeElement?.getAttribute('aria-current'));
    expect(focused === 'location', `focus on ${focused}`);
    const box = await current.boundingBox();
    expect(box && box.y >= 0 && box.y < 900, 'in view');
    const open = page.locator(sel('item-open-link'));
    await open.waitFor({ timeout: 5000 });
    const href = await open.getAttribute('href');
    expect(href === 'http://127.0.0.1:5398/kafka/#/documentos/lease-7?p=2', href);
    expect((await open.getAttribute('target')) === '_blank', 'new tab');
    await shot('item-1440');
    return `${await text(sel('item-dates'))} | open ${href}`;
  });

  await check('item page shows metadata, links and copies its URI', async () => {
    const meta = await text(sel('item-meta'));
    expect(meta.includes('Harbour Homes') && meta.includes('2026'), meta);
    expect((await text(sel('item-outgoing'))).includes('Ana Ribeira'), 'outgoing link');
    expect((await text(sel('item-incoming'))).includes('Tenancy guide article'), 'incoming external');
    await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: base });
    await page.click(sel('item-copy'));
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    expect(copied === 'hoard://kafka/document/lease-7', copied);
    return `${await text(sel('item-change'))}; copied ${copied}`;
  });

  await check('a fragment link moves the address and the highlight', async () => {
    await page.locator(sel('item-fragment-link')).nth(2).click();
    await page.waitForURL(/locator=page%3A3/);
    await page.waitForTimeout(200);
    const current = await page.locator('[data-testid="item-fragment"][data-current]').innerText();
    expect(current.includes('Deposit'), current);
    return page.url().replace(base, '');
  });

  await check('a linked item opens its own page', async () => {
    await page.click(`${sel('item-outgoing')} ${sel('item-link')}`);
    await page.waitForURL(/person%2Fana/);
    await settled();
    return text(sel('item-title'));
  });

  await check('the item page at 390 px', async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${base}/item?uri=${LEASE}&locator=${encodeURIComponent('page:2')}`, { waitUntil: 'networkidle' });
    await settled();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow <= 1, `horizontal overflow ${overflow}px`);
    await shot('item-390');
    await page.setViewportSize({ width: 1440, height: 900 });
    return `overflow ${overflow}px`;
  });

  await check('an item of another scope asks for its scope', async () => {
    await page.goto(`${base}/item?uri=${encodeURIComponent('hoard://kafka/document/work-1')}`, { waitUntil: 'networkidle' });
    await settled();
    expect((await page.getAttribute(sel('item'), 'data-state')) === 'missing', 'missing in personal');
    await page.selectOption(sel('item-scope-sphere'), 'work');
    await page.fill(sel('item-scope-project'), 'acme');
    await page.click(sel('item-scope-go'));
    await page.waitForURL(/sphere=work&project=acme/);
    await settled();
    expect((await page.getAttribute(sel('item'), 'data-state')) === 'ready', 'ready in work');
    return text(sel('item-scope-chip'));
  });

  await check('News lists the last week by day without operational records', async () => {
    await page.click(sel('nav-recent'));
    await page.waitForURL(/\/recent/);
    await settled();
    const summary = await text(sel('recent-summary'));
    const titles = await page.locator(sel('recent-item-link')).allInnerTexts();
    expect(!titles.some((title) => title.startsWith('Refresh status')), 'operational hidden');
    expect(!titles.includes('Old harbour memory'), 'older than a week left out');
    expect(!titles.includes('Work contract'), 'other scope left out');
    const days = await page.locator(`${sel('recent-group-section')} h2`).allInnerTexts();
    expect(days.length >= 3 && days[0].startsWith('Today'), days.join(' / '));
    await shot('recent-1440');
    return `${summary} | ${days.join(' / ')}`;
  });

  await check('News filters: operational, period, group by app and an app chip', async () => {
    await page.check(sel('recent-operational'));
    await settled();
    const withOps = await page.locator(sel('recent-item-link')).allInnerTexts();
    expect(withOps.includes('Refresh status: kafka'), 'operational shown');
    await page.uncheck(sel('recent-operational'));
    await page.selectOption(sel('recent-since'), '24h');
    await settled();
    const day = await text(sel('recent-summary'));
    await page.selectOption(sel('recent-group'), 'app');
    await settled();
    const groups = await page.locator(sel('recent-group-chip')).allInnerTexts();
    await page.locator(sel('recent-group-chip')).filter({ hasText: 'darwin' }).click();
    await settled();
    const apps = await page.locator(`${sel('recent-item')} .mp-hit__head > .fs-muted`).allInnerTexts();
    expect(apps.length > 0 && apps.filter((a) => /^(writer|kafka|mopple)$/.test(a)).length === 0, apps.join(','));
    expect((await page.inputValue(sel('recent-app'))) === 'darwin', 'app filter set');
    return `24h: ${day} | groups ${groups.join(', ')} | darwin items ${apps.length}`;
  });

  await check('News at 390 px and in Spanish', async () => {
    await page.selectOption(sel('recent-app'), '');
    await page.selectOption(sel('recent-since'), '7d');
    await page.selectOption(sel('recent-group'), 'day');
    await page.selectOption(sel('lang'), 'es');
    await settled();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(200);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow <= 1, `horizontal overflow ${overflow}px`);
    const head = await text('h1');
    expect(head === 'Novedades', head);
    await shot('recent-390-es');
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.selectOption(sel('lang'), 'en');
    return `${head}; overflow ${overflow}px`;
  });

  await check('a News item opens its page', async () => {
    await settled();
    await page.locator(sel('recent-item-link')).filter({ hasText: 'Tide tables' }).click();
    await page.waitForURL(/\/item\?uri=/);
    await settled();
    return text(sel('item-title'));
  });

  await check('Library results say how old they are and open the item page', async () => {
    await page.click(sel('nav-library'));
    await page.fill(sel('library-query'), 'harbour');
    await page.click(sel('library-submit'));
    await page.locator(sel('library-hit')).first().waitFor({ timeout: 10000 });
    await settled();
    const dates = await page.locator(sel('library-hit-date')).allInnerTexts();
    expect(dates.length > 0 && dates.every((d) => /ago|now/.test(d)), dates.join(','));
    const title = await page.locator(sel('library-hit-date')).first().getAttribute('title');
    expect(title.includes('Recorded'), title);
    await shot('library-dates-1440', false);
    await page.locator(sel('library-hit-link')).first().click();
    await page.waitForURL(/\/item\?uri=/);
    await settled();
    return `${dates.join(', ')} | opened ${await text(sel('item-title'))}`;
  });
} finally {
  await browser.close();
}
console.log(checks.join('\n'));
console.log(problems.length ? `problems:\n${problems.join('\n')}` : 'no console errors');
process.exit(checks.some((line) => line.startsWith('FAIL')) || problems.length ? 1 : 0);
