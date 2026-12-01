// Headless pass over every screen against the test server (e2e/server.mjs),
// as a fresh instance with no data. Run after `npm run build`. Nothing opens
// a window: Chromium runs headless. Screenshots go to the OS temp folder.
import { mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium } from 'playwright';
import { start } from './server.mjs';

const shots = join(tmpdir(), 'mopple-ui-headless');
mkdirSync(shots, { recursive: true });
const { server, port, seen } = await start();
const base = `http://127.0.0.1:${port}`;
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const problems = [];
page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
page.on('console', (m) => {
  if (m.type() === 'error' && !/404/.test(m.text())) problems.push(`console: ${m.text()}`);
});

const checks = [];
async function check(name, fn) {
  try {
    await fn();
    checks.push(`ok   ${name}`);
  } catch (err) {
    checks.push(`FAIL ${name}: ${err.message.split('\n')[0]}`);
  }
}
const visible = (sel, opts) => page.locator(sel).first().waitFor({ state: 'visible', timeout: 8000, ...opts });

try {
  await page.goto(base + '/', { waitUntil: 'networkidle' });
  await page.evaluate(() => localStorage.setItem('mopple_lang', 'en'));

  await check('root redirects to Library with an empty state', async () => {
    await page.goto(base + '/', { waitUntil: 'networkidle' });
    if (!page.url().endsWith('/library')) throw new Error(`at ${page.url()}`);
    await visible('text=Nothing searched yet');
    await page.screenshot({ path: join(shots, 'library.png') });
  });

  await check('Library search reports zero results and the text-only mode', async () => {
    await page.fill('[data-testid="library-query"]', 'anything');
    await page.click('[data-testid="library-submit"]');
    await visible('text=No results');
    const mode = await page.textContent('[data-testid="library-mode"]');
    if (!mode.includes('no embedding model configured')) throw new Error(mode);
  });

  await check('Brain opens on an empty vault', async () => {
    await page.click('[data-testid="nav-brain"]');
    await page.waitForURL(/\/brain/);
    await page.waitForLoadState('networkidle');
    await visible('.fs-brain');
    await page.screenshot({ path: join(shots, 'brain.png') });
  });

  await check('Entities shows its empty state', async () => {
    await page.click('[data-testid="nav-entities"]');
    await visible('text=Entities appear when notes in Brain are extracted.');
  });

  await check('Review renders the brain review queue', async () => {
    await page.click('[data-testid="nav-review"]');
    await visible('[data-testid="review"]');
    await page.waitForLoadState('networkidle');
    await page.screenshot({ path: join(shots, 'review.png') });
  });

  await check('Sources lists the modules from /api/health', async () => {
    await page.click('[data-testid="nav-sources"]');
    await visible('[data-testid="module-store"][data-on="true"]');
    await visible('[data-testid="module-catalog"][data-on="false"]');
    await page.screenshot({ path: join(shots, 'sources.png') });
  });

  await check('Spanish switch translates the shell and the screen', async () => {
    await page.selectOption('[data-testid="lang"]', 'es');
    await visible('[data-testid="nav-library"]:has-text("Biblioteca")');
    await visible('text=Módulos');
    await page.click('[data-testid="nav-library"]');
    await visible('text=Aún no has buscado nada');
    await page.screenshot({ path: join(shots, 'library-es.png') });
  });

  await check('a deep link to a screen loads through the SPA fallback', async () => {
    await page.goto(base + '/entities', { waitUntil: 'networkidle' });
    await visible('[data-testid="entities"]');
  });
} finally {
  await browser.close();
  server.close();
}

console.log(checks.join('\n'));
console.log(`API calls seen: ${[...new Set(seen)].sort().join(', ')}`);
if (problems.length) console.log(`Browser errors:\n  ${problems.join('\n  ')}`);
console.log(`Screenshots: ${shots}`);
const failed = checks.filter((c) => c.startsWith('FAIL')).length + problems.length;
process.exit(failed ? 1 : 0);
