import { act } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { INDEX_POLL_MS, LibraryScreen, STALE_DAYS, freshnessOf } from '../screens/Library';
import { parseMetaFilter, parsePrefixes, recallBody, recallFrom, type RecallQuery } from '../adapters/mopple';
import { familyAddressHref } from '../lib/familyAddress';
import { setLang } from '../i18n';
import { mockFetch, mount, settle, setInput, type Mounted } from './render';

let view: Mounted | null = null;
afterEach(() => {
  view?.unmount();
  view = null;
  document.body.innerHTML = '';
  setLang('en');
});

const q = (sel: string) => document.querySelector(sel) as HTMLElement;
const all = (sel: string) => [...document.querySelectorAll(sel)] as HTMLElement[];
const click = (sel: string) => act(async () => q(sel).click());
const submit = () => act(async () => (q('form[role="search"]') as HTMLFormElement).requestSubmit());
const bodyOf = (call: { init?: RequestInit }) => JSON.parse(String(call.init?.body));
const recalls = (calls: { url: string; init?: RequestInit }[]) => calls.filter((c) => c.url === '/api/store/recall');
const days = (n: number) => new Date(Date.now() - n * 86400000).toISOString();

function answer(body: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  return {
    hits: [
      { uri: 'hoard://writer/document/d1', kind: 'document', title: 'Harbour guide', snippet: 'harbour rules', by_app: 'writer', locator: null, why: {} },
    ],
    mode: 'text',
    vector_status: 'available',
    offset: body.offset ?? 0,
    total: 1,
    has_more: false,
    terms: { used: ['harbour'], dropped: [], too_short: [], prefixed: body.prefix ? ['harbour'] : [] },
    freshness: { writer: { last_recorded: days(1), imports: [] } },
    ...extra,
  };
}

async function searchFor(text: string) {
  setInput(q('[data-testid="library-query"]') as HTMLInputElement, text);
  await submit();
  await settle();
}

const base: RecallQuery = { query: 'x', scope: { sphere: 'personal', project: null, world: null }, kinds: [], sourceApp: '', asOf: '' };

it('opens pasted family addresses at their exact passage or reading list', () => {
  const passage = new URL(familyAddressHref(' hoard://writer/document/d1#page%3A3 ')!, 'https://example.test');
  expect(passage.pathname).toBe('/item');
  expect(passage.searchParams.get('uri')).toBe('hoard://writer/document/d1');
  expect(passage.searchParams.get('locator')).toBe('page:3');
  expect(familyAddressHref('hoard://mopple/reading-list/list-one')).toBe('/reading-lists?list=list-one');
  expect(familyAddressHref('search for hoard://writer/document/d1')).toBeNull();
});

describe('recall body for the search options', () => {
  it('sends prefix and with_title only where the store takes them', () => {
    expect(recallBody({ ...base, match: 'all', prefix: true, withTitle: true })).toMatchObject({ prefix: true, with_title: true });
    expect(recallBody({ ...base, match: 'text', prefix: true, withTitle: true })).toMatchObject({ prefix: true });
    expect(recallBody({ ...base, match: 'text', prefix: true, withTitle: true }).with_title).toBeUndefined();
    const any = recallBody({ ...base, match: 'any', prefix: true, withTitle: true });
    expect(any.prefix).toBeUndefined();
    expect(any.with_title).toBeUndefined();
    const sub = recallBody({ ...base, match: 'substring', prefix: true, withTitle: true });
    expect(sub.prefix).toBeUndefined();
    expect(sub.with_title).toBe(true);
  });

  it('sends order_by only with the recent order, and the folded filters when set', () => {
    expect(recallBody({ ...base, order: 'recent', orderBy: 'recorded_from' }).order_by).toBe('recorded_from');
    expect(recallBody({ ...base, order: 'relevance', orderBy: 'recorded_from' }).order_by).toBeUndefined();
    const body = recallBody({ ...base, match: 'text', meta: { type: 'a' }, locatorPrefix: ['page:'], locatorPrefixNot: ['a#'] });
    expect(body).toMatchObject({ meta: { type: 'a' }, locator_prefix: ['page:'], locator_prefix_not: ['a#'] });
    const bare = recallBody({ ...base, match: 'text', meta: {}, locatorPrefix: [], locatorPrefixNot: [] });
    expect(bare.meta).toBeUndefined();
    expect(bare.locator_prefix).toBeUndefined();
    expect(bare.locator_prefix_not).toBeUndefined();
  });

  it('reads terms and freshness from the paged answer', () => {
    const r = recallFrom({
      hits: [],
      total: 0,
      terms: { used: ['fact'], dropped: ['the'], too_short: ['ab'], prefixed: ['fact'] },
      freshness: {
        zeta: { last_recorded: null, imports: [] },
        alpha: { last_recorded: '2026-12-01T00:00:00+00:00', imports: [{ importer: 'alpha-x', last_ok: null, finished: '2026-12-02T00:00:00+00:00', ok: true }] },
      },
    });
    expect(r.terms).toEqual({ used: ['fact'], dropped: ['the'], tooShort: ['ab'], prefixed: ['fact'] });
    expect(r.freshness.map((f) => f.app)).toEqual(['alpha', 'zeta']);
    expect(r.freshness[0].imports[0]).toEqual({ importer: 'alpha-x', lastOk: '', finished: '2026-12-02T00:00:00+00:00', ok: true });
    expect(recallFrom({ hits: [] }).terms).toBeNull();
  });

  it('parses the metadata filter with JSON types', () => {
    expect(parseMetaFilter('type=a; year=2021|"2022"; done=true')).toEqual({ meta: { type: 'a', year: [2021, '2022'], done: true } });
    expect(parseMetaFilter('  ')).toEqual({ meta: {} });
    expect(parseMetaFilter('type a')).toEqual({ error: 'type a' });
    expect(parseMetaFilter('type=')).toEqual({ error: 'type=' });
    expect(parsePrefixes(' page:, ,layer: ')).toEqual(['page:', 'layer:']);
  });

  it('warns when an app is old or its last import failed', () => {
    const now = Date.parse('2026-12-09T00:00:00Z');
    expect(freshnessOf({ app: 'a', lastRecorded: '2026-12-08T00:00:00+00:00', imports: [] }, now)).toMatchObject({ stale: false, failed: false, lastImport: 0 });
    expect(freshnessOf({ app: 'a', lastRecorded: '2026-11-01T00:00:00+00:00', imports: [] }, now).stale).toBe(true);
    const failed = freshnessOf(
      {
        app: 'a',
        lastRecorded: '2026-11-01T00:00:00+00:00',
        imports: [
          { importer: 'a', lastOk: '2026-12-08T00:00:00+00:00', finished: '2026-12-08T12:00:00+00:00', ok: false },
          { importer: 'a-old', lastOk: '', finished: '2026-12-01T00:00:00+00:00', ok: true },
        ],
      },
      now,
    );
    expect(failed).toMatchObject({ failed: true, stale: false, lastImport: Date.parse('2026-12-08T12:00:00Z') });
  });
});

describe('Library search options', () => {
  it('offers the five matches and enables prefix and title only where they apply', async () => {
    const calls = mockFetch({ '/api/store/recall': (_u: string, init?: RequestInit) => answer(JSON.parse(String(init?.body))) });
    view = await mount(<LibraryScreen />);
    const options = all('[data-testid="library-match"] option').map((o) => (o as HTMLOptionElement).value);
    expect(options).toEqual(['any', 'all', 'text', 'phrase', 'substring']);
    const prefix = () => q('[data-testid="library-prefix"]') as HTMLInputElement;
    const title = () => q('[data-testid="library-with-title"]') as HTMLInputElement;
    expect(prefix().disabled).toBe(true);
    expect(title().disabled).toBe(true);

    await searchFor('harbour');
    setInput(q('[data-testid="library-match"]') as HTMLSelectElement, 'phrase');
    await settle();
    expect(prefix().disabled).toBe(false);
    expect(title().disabled).toBe(false);
    await click('[data-testid="library-prefix"]');
    await settle();
    expect(bodyOf(recalls(calls).at(-1)!)).toMatchObject({ match: 'phrase', prefix: true, offset: 0 });
    expect(q('[data-testid="library-terms-used"]').textContent).toContain('harbour…');

    await click('[data-testid="library-with-title"]');
    await settle();
    expect(bodyOf(recalls(calls).at(-1)!)).toMatchObject({ match: 'phrase', prefix: true, with_title: true });

    setInput(q('[data-testid="library-match"]') as HTMLSelectElement, 'text');
    await settle();
    const text = bodyOf(recalls(calls).at(-1)!);
    expect(text).toMatchObject({ match: 'text', prefix: true });
    expect(text.with_title).toBeUndefined();
    expect(title().disabled).toBe(true);
    expect(title().checked).toBe(false);
  });

  it('sorts the recent order by the date chosen', async () => {
    const calls = mockFetch({ '/api/store/recall': (_u: string, init?: RequestInit) => answer(JSON.parse(String(init?.body))) });
    view = await mount(<LibraryScreen />);
    expect(q('[data-testid="library-order-by"]')).toBeNull();
    await searchFor('harbour');
    setInput(q('[data-testid="library-order"]') as HTMLSelectElement, 'recent');
    await settle();
    expect(bodyOf(recalls(calls).at(-1)!)).toMatchObject({ order: 'recent', order_by: 'valid_from' });
    setInput(q('[data-testid="library-order-by"]') as HTMLSelectElement, 'recorded_from');
    await settle();
    expect(bodyOf(recalls(calls).at(-1)!)).toMatchObject({ order: 'recent', order_by: 'recorded_from' });
    setInput(q('[data-testid="library-order"]') as HTMLSelectElement, 'relevance');
    await settle();
    expect(bodyOf(recalls(calls).at(-1)!).order_by).toBeUndefined();
    expect(q('[data-testid="library-order-by"]')).toBeNull();
  });

  it('shows the words used and left out, and how fresh each app is', async () => {
    mockFetch({
      '/api/store/recall': (_u: string, init?: RequestInit) =>
        answer(JSON.parse(String(init?.body)), {
          terms: { used: ['harbour', 'rules'], dropped: ['the', 'of'], too_short: ['ab'], prefixed: [] },
          freshness: {
            writer: { last_recorded: days(2), imports: [{ importer: 'writer', last_ok: days(2), finished: days(2), ok: true }] },
            kafka: { last_recorded: days(40), imports: [] },
            links: { last_recorded: days(1), imports: [{ importer: 'links', last_ok: days(9), finished: days(1), ok: false }] },
          },
        }),
    });
    view = await mount(<LibraryScreen />);
    await searchFor('the harbour of rules ab');
    expect(q('[data-testid="library-terms-used"]').textContent).toBe('Searched for: harbour, rules');
    expect(q('[data-testid="library-terms-dropped"]').textContent).toBe('Left out as common words: the, of');
    expect(q('[data-testid="library-terms-short"]').textContent).toContain('ab');
    expect(q('[data-testid="library-mode"]').textContent).toContain('1–1 of 1');

    const apps = all('[data-testid="library-fresh-app"]');
    expect(apps.map((a) => a.querySelector('strong')!.textContent)).toEqual(['Kafka', 'Links', 'Writer']);
    expect(q('.mp-freshbox summary').textContent).toBe('Out of date: Kafka, Links');
    expect(apps[0].dataset.stale).toBe('true');
    expect(apps[0].textContent).toContain('last data: 1 month ago');
    expect(apps[0].textContent).toContain('last import: none recorded');
    expect(apps[0].textContent).toContain(`older than ${STALE_DAYS} days`);
    expect(apps[1].dataset.stale).toBe('true');
    expect(apps[1].textContent).toContain('the last import failed');
    expect(apps[2].dataset.stale).toBeUndefined();
    expect(apps[2].textContent).toContain('last import: 2 d ago');
  });

  it('follows the substring index while it builds and then runs the search', async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    let state = 'building';
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, init });
      const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
        new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } });
      const index = { state, rows_done: state === 'ready' ? 1000 : 400, rows_total: 1000 };
      if (url === '/api/store/substring_index') return json(index);
      const body = JSON.parse(String(init?.body ?? '{}'));
      if (body.match === 'substring' && state !== 'ready') {
        return json({ detail: { error: 'not ready', substring_index: index } }, 503, { 'Retry-After': '5' });
      }
      return json(answer(body));
    }) as typeof fetch;

    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-match"]') as HTMLSelectElement, 'substring');
    await settle();
    expect(q('[data-testid="library-substring"]').dataset.state).toBe('building');
    await searchFor('arbou');
    expect(q('[data-testid="library-error"]')).toBeNull();
    expect(q('[data-testid="library-substring"]').textContent).toContain('400 of 1,000 rows');
    expect(q('[data-testid="library-substring"]').textContent).toContain('the search runs by itself');
    expect(q('[data-testid="library-substring-progress"]').getAttribute('aria-valuenow')).toBe('40');
    // The rest of the screen keeps working while it builds.
    expect((q('[data-testid="library-query"]') as HTMLInputElement).disabled).toBe(false);

    state = 'ready';
    await settle(INDEX_POLL_MS + 200);
    await settle();
    expect(q('[data-testid="library-substring"]').dataset.state).toBe('ready');
    expect(all('[data-testid="library-hit"]')).toHaveLength(1);
    const asked = calls.filter((c) => c.url === '/api/store/recall');
    expect(asked).toHaveLength(2);
    expect(bodyOf(asked[1])).toMatchObject({ match: 'substring', query: 'arbou' });
  });

  it('offers to build a failed or absent index again', async () => {
    let state = 'failed';
    const calls = mockFetch({
      '/api/store/substring_index': (_u: string, init?: RequestInit) => {
        if (init?.method === 'POST') state = 'building';
        return { state, rows_done: 0, rows_total: 10 };
      },
      '/api/store/recall': (_u: string, init?: RequestInit) => answer(JSON.parse(String(init?.body))),
    });
    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-match"]') as HTMLSelectElement, 'substring');
    await settle();
    expect(q('[data-testid="library-substring"]').dataset.state).toBe('failed');
    await click('[data-testid="library-substring-retry"]');
    await settle();
    expect(calls.some((c) => c.url === '/api/store/substring_index' && c.init?.method === 'POST')).toBe(true);
    expect(q('[data-testid="library-substring"]').dataset.state).toBe('building');

    setInput(q('[data-testid="library-match"]') as HTMLSelectElement, 'any');
    await settle();
    expect(q('[data-testid="library-substring"]')).toBeNull();
  });

  it('folds the metadata and locator filters away and sends them with the search', async () => {
    const calls = mockFetch({ '/api/store/recall': (_u: string, init?: RequestInit) => answer(JSON.parse(String(init?.body))) });
    view = await mount(<LibraryScreen />);
    const toggle = q('[data-testid="library-advanced-toggle"]');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(q('[data-testid="library-advanced"]')).toBeNull();
    await click('[data-testid="library-advanced-toggle"]');
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(q('[data-testid="library-advanced"]').id).toBe(toggle.getAttribute('aria-controls'));

    setInput(q('[data-testid="library-meta"]') as HTMLInputElement, 'type broken');
    await searchFor('harbour');
    expect(recalls(calls)).toHaveLength(0);
    expect(q('[data-testid="library-meta"]').getAttribute('aria-invalid')).toBe('true');
    expect(q('[data-testid="library-meta-hint"]').textContent).toContain('type broken');

    setInput(q('[data-testid="library-meta"]') as HTMLInputElement, 'type=invoice; year=2025|2026');
    setInput(q('[data-testid="library-locator-prefix"]') as HTMLInputElement, 'page:');
    setInput(q('[data-testid="library-locator-prefix-not"]') as HTMLInputElement, 'a#, layer:');
    await submit();
    await settle();
    expect(bodyOf(recalls(calls)[0])).toMatchObject({
      meta: { type: 'invoice', year: [2025, 2026] },
      locator_prefix: ['page:'],
      locator_prefix_not: ['a#', 'layer:'],
    });
    expect(toggle.textContent).toContain('3');

    // The filters stay with the view options that ask again.
    setInput(q('[data-testid="library-match"]') as HTMLSelectElement, 'all');
    await settle();
    expect(bodyOf(recalls(calls)[1])).toMatchObject({ match: 'all', locator_prefix: ['page:'] });
  });
});
