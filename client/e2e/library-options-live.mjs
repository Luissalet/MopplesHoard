// Headless pass over the search options of the Library screen on a running instance. Nothing opens a window.
// Meant for a test instance with invented data whose substring index is not built yet (so its build can be followed)
// and whose texts hold the words below; see README "Checking the interface".
//   node e2e/library-options-live.mjs [base-url] [folder-for-screenshots]
import { mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium } from 'playwright';

const base = process.argv[2] || 'http://127.0.0.1:5255';
const shots = process.argv[3] || join(tmpdir(), 'mopple-library-options');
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
const bodies = [];
page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
page.on('console', (m) => {
  // A 503 while the substring index builds is the expected answer; the browser logs it as a failed resource.
  if (m.type() === 'error' && !/status of 503/.test(m.text())) problems.push(`console: ${m.text()}`);
});
page.on('request', (r) => {
  if (r.url().endsWith('/api/store/recall') && r.method() === 'POST') bodies.push(JSON.parse(r.postData() || '{}'));
});
async function check(name, fn) {
  try { checks.push(`ok   ${name}: ${(await fn()) ?? ''}`); } catch (err) { checks.push(`FAIL ${name}: ${err.message.split('\n')[0]}`); }
}
const sel = (id) => `[data-testid="${id}"]`;
const text = async (s) => (await page.locator(s).first().innerText()).replace(/\s+/g, ' ').trim();
const shot = (name, full = true) => page.screenshot({ path: join(shots, `${name}.png`), fullPage: full });
const last = () => bodies[bodies.length - 1] ?? {};
async function settled() {
  await page.waitForFunction(() => !document.querySelector('[data-busy]') && !document.querySelector('[aria-busy="true"]'), null, { timeout: 20000 });
  await page.waitForTimeout(100);
}
async function total() {
  await settled();
  const s = await text(sel('library-mode'));
  const m = /of (\d+)/.exec(s) || /^(\d+) results?/.exec(s);
  return m ? Number(m[1]) : NaN;
}
async function search(q) {
  await page.fill(sel('library-query'), q);
  await page.click(sel('library-submit'));
  return total();
}
async function setMatch(value) {
  await page.selectOption(sel('library-match'), value);
  return total();
}
function expect(cond, message) {
  if (!cond) throw new Error(message);
}

try {
  await page.goto(`${base}/library`, { waitUntil: 'networkidle' });
  await page.evaluate(() => localStorage.setItem('mopple_lang', 'en'));
  await page.reload({ waitUntil: 'networkidle' });

  await check('inside words: the index builds without blocking, then the search runs', async () => {
    await page.selectOption(sel('library-match'), 'substring');
    await page.locator(sel('library-substring')).waitFor({ timeout: 10000 });
    const before = await page.getAttribute(sel('library-substring'), 'data-state');
    await shot('O00-substring-absent-1440');
    await page.fill(sel('library-query'), 'agent');
    await page.click(sel('library-submit'));
    await page.waitForFunction((s) => document.querySelector(s)?.getAttribute('data-state') === 'building', sel('library-substring'), { timeout: 15000 });
    const building = await text(sel('library-substring'));
    await page.waitForFunction(() => !document.querySelector('[aria-busy="true"]') && !document.querySelector('.fs-btn[aria-busy="true"]'), null, { timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(2500);
    await shot('O01-substring-building-1440');
    // The screen still answers while the index builds.
    await page.fill(sel('library-project'), 'x');
    await page.fill(sel('library-project'), '');
    const seen = new Set();
    const started = Date.now();
    while (Date.now() - started < 120000) {
      const state = await page.getAttribute(sel('library-substring'), 'data-state');
      if (state === 'building') seen.add(await page.getAttribute(sel('library-substring-progress'), 'aria-valuenow'));
      if ((await page.locator(sel('library-hit')).count()) > 0) break;
      await page.waitForTimeout(500);
    }
    const n = await total();
    const titles = await page.locator(`${sel('library-hit')} strong`).allInnerTexts();
    expect(before === 'absent', `state before the first search: ${before}`);
    expect(n > 0, 'no results after the build');
    await shot('O02-substring-ready-1440');
    return `before: ${before}; ${building}; progress seen ${[...seen].join(',')}%; ${n} hits after ${Math.round((Date.now() - started) / 1000)} s: ${titles.join(' | ')}`;
  });

  await check('words used and left out, freshness per app, total', async () => {
    await page.selectOption(sel('library-match'), 'all');
    const n = await search('the harbour light');
    const terms = await text(sel('library-terms'));
    expect(/harbour, light/.test(terms) && /Left out as common words: the/.test(terms), terms);
    const fresh = await page.locator(sel('library-fresh-app')).allInnerTexts();
    const stale = await page.locator(`${sel('library-fresh-app')}[data-stale]`).count();
    await shot('O03-terms-freshness-1440');
    return `${n} hits | ${terms} | ${fresh.map((f) => f.replace(/\s+/g, ' ')).join(' / ')} | ${stale} with a warning`;
  });

  await check('exact phrase follows the word order', async () => {
    await page.fill(sel('library-query'), 'harbour light');
    const phrase = await setMatch('phrase');
    expect(last().match === 'phrase', JSON.stringify(last()));
    const reversed = await search('light harbour');
    return `"harbour light" ${phrase} / "light harbour" ${reversed}`;
  });

  await check('word starts (prefix) only where it applies', async () => {
    await setMatch('all');
    const plain = await search('harb lig');
    await page.check(sel('library-prefix'));
    const prefixed = await total();
    expect(last().prefix === true && last().match === 'all', JSON.stringify(last()));
    expect(prefixed > plain, `prefix ${prefixed} vs ${plain}`);
    const terms = await text(sel('library-terms'));
    await page.selectOption(sel('library-match'), 'any');
    await settled();
    const disabled = await page.isDisabled(sel('library-prefix'));
    expect(disabled && last().prefix === undefined, `disabled ${disabled}, ${JSON.stringify(last())}`);
    await page.selectOption(sel('library-match'), 'all');
    await settled();
    await shot('O04-prefix-1440');
    return `without ${plain}, with ${prefixed} | ${terms} | disabled with any word: ${disabled}`;
  });

  await check('count the title', async () => {
    await page.uncheck(sel('library-prefix'));
    await settled();
    const plain = await search('guide birds');
    await page.check(sel('library-with-title'));
    const titled = await total();
    expect(last().with_title === true, JSON.stringify(last()));
    expect(titled > plain, `with title ${titled} vs ${plain}`);
    await page.uncheck(sel('library-with-title'));
    await settled();
    return `"guide birds": ${plain} without the title, ${titled} with it`;
  });

  await check('most recent, by validity or by recorded date', async () => {
    await page.selectOption(sel('library-match'), 'any');
    await search('harbour');
    await page.selectOption(sel('library-order'), 'recent');
    await settled();
    expect(last().order === 'recent' && last().order_by === 'valid_from', JSON.stringify(last()));
    const byValid = await page.locator(`${sel('library-hit')} strong`).allInnerTexts();
    await page.selectOption(sel('library-order-by'), 'recorded_from');
    await settled();
    expect(last().order_by === 'recorded_from', JSON.stringify(last()));
    const byRecorded = await page.locator(`${sel('library-hit')} strong`).allInnerTexts();
    await shot('O05-recent-recorded-1440');
    await page.selectOption(sel('library-order'), 'relevance');
    await settled();
    expect(last().order_by === undefined, JSON.stringify(last()));
    return `valid: ${byValid.slice(0, 3).join(' | ')} || recorded: ${byRecorded.slice(0, 3).join(' | ')}`;
  });

  await check('advanced filters: metadata and locators', async () => {
    const all = await search('harbour');
    await page.click(sel('library-advanced-toggle'));
    await page.fill(sel('library-meta'), 'type=idea|list');
    const meta = await search('harbour');
    expect(JSON.stringify(last().meta) === JSON.stringify({ type: ['idea', 'list'] }), JSON.stringify(last()));
    const metaTitles = await page.locator(`${sel('library-hit')} strong`).allInnerTexts();
    await page.fill(sel('library-meta'), 'type');
    await page.click(sel('library-submit'));
    await page.waitForTimeout(300);
    const invalid = await page.getAttribute(sel('library-meta'), 'aria-invalid');
    expect(invalid === 'true', 'no error on a broken entry');
    await shot('O06-advanced-error-1440');
    await page.fill(sel('library-meta'), '');
    await page.fill(sel('library-locator-prefix'), 'page:');
    const pages = await search('harbour');
    expect(JSON.stringify(last().locator_prefix) === '["page:"]', JSON.stringify(last()));
    await page.fill(sel('library-locator-prefix'), '');
    await page.fill(sel('library-locator-prefix-not'), 'page:');
    const noPages = await search('harbour');
    expect(JSON.stringify(last().locator_prefix_not) === '["page:"]', JSON.stringify(last()));
    await page.fill(sel('library-locator-prefix-not'), '');
    await shot('O07-advanced-1440');
    await page.click(sel('library-advanced-toggle'));
    return `all ${all}, meta ${meta} (${metaTitles.join(' | ')}), locator page: ${pages}, without page: ${noPages}`;
  });

  await check('keyboard: options reachable and usable', async () => {
    await page.selectOption(sel('library-match'), 'text');
    await settled();
    await page.focus(sel('library-match'));
    await page.keyboard.press('Tab');
    const first = await page.evaluate(() => document.activeElement?.getAttribute('data-testid'));
    await page.keyboard.press('Space');
    await settled();
    const prefix = last().prefix;
    await page.keyboard.press('Space');
    await settled();
    await page.focus(sel('library-advanced-toggle'));
    await page.keyboard.press('Enter');
    const open = await page.getAttribute(sel('library-advanced-toggle'), 'aria-expanded');
    await page.keyboard.press('Tab');
    const next = await page.evaluate(() => document.activeElement?.getAttribute('data-testid'));
    await page.focus(sel('library-advanced-toggle'));
    await page.keyboard.press('Enter');
    expect(first === 'library-prefix' && prefix === true && open === 'true' && next === 'library-meta', `${first} ${prefix} ${open} ${next}`);
    return `Tab after match -> ${first}, Space sends prefix=${prefix}; Enter opens advanced (${open}), Tab -> ${next}`;
  });

  await check('Spanish', async () => {
    await page.evaluate(() => localStorage.setItem('mopple_lang', 'es'));
    await page.reload({ waitUntil: 'networkidle' });
    await page.selectOption(sel('library-match'), 'substring');
    await search('arbou');
    const view = await text(sel('library-view'));
    const terms = await text(sel('library-terms'));
    await shot('O08-es-1440');
    await page.evaluate(() => localStorage.setItem('mopple_lang', 'en'));
    return `${view} | ${terms}`;
  });

  await check('390 px wide', async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload({ waitUntil: 'networkidle' });
    await page.selectOption(sel('library-match'), 'all');
    await page.click(sel('library-advanced-toggle'));
    await search('the harbour light');
    await page.check(sel('library-prefix'));
    await settled();
    await page.selectOption(sel('library-order'), 'recent');
    await settled();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    await shot('O09-form-390');
    await page.locator(sel('library-view')).scrollIntoViewIfNeeded();
    await page.evaluate((s) => document.querySelector(s)?.scrollIntoView({ block: 'start' }), sel('library-terms'));
    await shot('O10-results-390', false);
    await page.selectOption(sel('library-match'), 'substring');
    await settled();
    await page.evaluate((s) => document.querySelector(s)?.scrollIntoView({ block: 'start' }), sel('library-view'));
    await shot('O11-substring-390', false);
    expect(overflow <= 0, `horizontal overflow ${overflow}px`);
    return `overflow ${overflow}px`;
  });
} finally {
  await browser.close();
}

console.log(checks.join('\n'));
console.log(problems.length ? `problems:\n${problems.join('\n')}` : 'no console errors');
process.exit(checks.some((c) => c.startsWith('FAIL')) || problems.length ? 1 : 0);
