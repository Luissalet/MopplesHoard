import { act } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { LibraryScreen, PAGE_SIZE, rangeText } from '../screens/Library';
import { SourcesScreen, durationText } from '../screens/Sources';
import { countsFrom, nextRunAt, refreshFrom, vectorsFrom, type RefreshSource } from '../adapters/refresh';
import { recallFrom } from '../adapters/mopple';
import { readableLocator } from '../lib/locator';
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

function hits(from: number, count: number, extra: Record<string, unknown> = {}) {
  return Array.from({ length: count }, (_, i) => ({
    uri: `hoard://writer/document/d${from + i}`,
    kind: 'document',
    title: `Document ${from + i}`,
    snippet: `Passage text ${from + i}`,
    by_app: 'writer',
    locator: null,
    why: { signals: [{ signal: 'text' }] },
    ...extra,
  }));
}

/** A recall endpoint that pages a list of `total` hits the way the store does. */
function pagedRecall(total: number) {
  return (_url: string, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body));
    const offset = body.offset ?? 0;
    const count = Math.max(0, Math.min(body.limit, total - offset));
    return {
      hits: hits(offset, count),
      mode: 'text',
      vector_status: 'available',
      match: body.match,
      order: body.order,
      offset,
      total,
      has_more: offset + count < total,
      ...(body.granularity === 'passage' ? { granularity: 'passage' } : {}),
    };
  };
}

describe('Library search modes', () => {
  it('pages through the whole list with the exact total', async () => {
    const calls = mockFetch({ '/api/store/recall': pagedRecall(45) }, '/api/store/recall');
    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-query"]') as HTMLInputElement, 'river');
    await submit();
    await settle();

    expect(bodyOf(calls[0])).toMatchObject({ query: 'river', limit: PAGE_SIZE, match: 'any', order: 'relevance', offset: 0 });
    expect(q('[data-testid="library-mode"]').textContent).toContain('1–20 of 45');
    expect(all('[data-testid="library-hit"]')).toHaveLength(20);
    expect((q('[data-testid="library-prev"]') as HTMLButtonElement).disabled).toBe(true);

    await click('[data-testid="library-next"]');
    await settle();
    expect(bodyOf(calls[1]).offset).toBe(20);
    expect(q('[data-testid="library-mode"]').textContent).toContain('21–40 of 45');
    expect(document.activeElement).toBe(q('[data-testid="library-mode"]'));

    await click('[data-testid="library-next"]');
    await settle();
    expect(q('[data-testid="library-mode"]').textContent).toContain('41–45 of 45');
    expect((q('[data-testid="library-next"]') as HTMLButtonElement).disabled).toBe(true);

    await click('[data-testid="library-prev"]');
    await settle();
    expect(bodyOf(calls[3]).offset).toBe(20);
  });

  it('asks again from the first page when the match or the order changes', async () => {
    const calls = mockFetch({ '/api/store/recall': pagedRecall(45) }, '/api/store/recall');
    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-query"]') as HTMLInputElement, 'river delta');
    await submit();
    await settle();
    await click('[data-testid="library-next"]');
    await settle();

    setInput(q('[data-testid="library-match"]') as HTMLSelectElement, 'all');
    await settle();
    expect(bodyOf(calls[2])).toMatchObject({ match: 'all', order: 'relevance', offset: 0 });

    setInput(q('[data-testid="library-order"]') as HTMLSelectElement, 'recent');
    await settle();
    expect(bodyOf(calls[3])).toMatchObject({ match: 'all', order: 'recent', offset: 0 });
  });

  it('does not search when a view option changes before the first search', async () => {
    const calls = mockFetch({ '/api/store/recall': pagedRecall(3) }, '/api/store/recall');
    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-match"]') as HTMLSelectElement, 'text');
    await click('[data-testid="library-granularity-passage"]');
    expect(calls).toHaveLength(0);
    await settle();
    expect(q('[data-testid="empty-state"]').textContent).toContain('Nothing searched yet');
  });

  it('shows passages with their locator and the other documents that hold them', async () => {
    const calls = mockFetch({
      '/api/store/recall': (_url: string, init?: RequestInit) => {
        const body = JSON.parse(String(init?.body));
        if (body.granularity !== 'passage') return pagedRecall(2)(_url, init);
        return {
          granularity: 'passage',
          mode: 'hybrid',
          vector_status: 'available',
          offset: 0,
          total: 1,
          has_more: false,
          hits: [
            {
              uri: 'hoard://kafka/document/k1',
              kind: 'document',
              title: 'Lease contract',
              chunk_uri: 'hoard://kafka/document/k1#page:3',
              locator: 'page:3',
              snippet: 'The tenant pays the deposit within ten days.',
              by_app: 'kafka',
              also_in: [
                { uri: 'hoard://kafka/document/k2', title: 'Lease copy', chunk_uri: 'c2', locator: 'page:4' },
                { uri: 'hoard://links/document/l9', title: 'Saved article', chunk_uri: 'c9', locator: 'p-0123456789abcdef-2' },
              ],
              why: { signals: [{ signal: 'text' }, { signal: 'vector' }] },
            },
          ],
        };
      },
    }, '/api/store/recall');
    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-query"]') as HTMLInputElement, 'deposit');
    await submit();
    await settle();

    await click('[data-testid="library-granularity-passage"]');
    await settle();
    expect(bodyOf(calls[1])).toMatchObject({ granularity: 'passage', per_document: 2, offset: 0 });
    expect(q('[data-testid="library-granularity-passage"]').getAttribute('aria-checked')).toBe('true');

    const hit = q('[data-testid="library-hit"]');
    expect(hit.dataset.granularity).toBe('passage');
    expect(q('[data-testid="library-passage"]').textContent).toContain('pays the deposit');
    expect(q('[data-testid="library-locator"]').textContent).toBe('page 3');
    expect(q('[data-testid="library-locator"]').title).toBe('page:3');
    expect(q('[data-testid="library-pager"]')).toBeNull();

    const toggle = q('[data-testid="library-alsoin-toggle"]');
    expect(toggle.textContent).toContain('Also in 2 documents');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(q('[data-testid="library-alsoin"]')).toBeNull();
    await click('[data-testid="library-alsoin-toggle"]');
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const list = q('[data-testid="library-alsoin"]');
    expect(list.id).toBe(toggle.getAttribute('aria-controls'));
    expect(list.textContent).toContain('Lease copy');
    expect(list.textContent).toContain('page 4');
    expect(list.textContent).toContain('paragraph 3');

    setInput(q('[data-testid="library-per-document"]') as HTMLSelectElement, '5');
    await settle();
    expect(bodyOf(calls[2])).toMatchObject({ granularity: 'passage', per_document: 5 });

    await click('[data-testid="library-granularity-document"]');
    await settle();
    expect(bodyOf(calls[3]).granularity).toBeUndefined();
    expect(bodyOf(calls[3]).per_document).toBeUndefined();
  });

  it('moves between the two views with the arrow keys', async () => {
    mockFetch({ '/api/store/recall': pagedRecall(1) });
    view = await mount(<LibraryScreen />);
    const docs = q('[data-testid="library-granularity-document"]');
    expect(docs.tabIndex).toBe(0);
    expect(q('[data-testid="library-granularity-passage"]').tabIndex).toBe(-1);
    await act(async () => {
      docs.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    });
    expect(q('[data-testid="library-granularity-passage"]').getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(q('[data-testid="library-granularity-passage"]'));
  });

  it('offers a retry after a failure and lists the apps seen for the app filter', async () => {
    let fail = true;
    const calls = mockFetch({ '/api/store/recall': (url: string, init?: RequestInit) => (fail ? 500 : pagedRecall(2)(url, init)) }, '/api/store/recall');
    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-query"]') as HTMLInputElement, 'x');
    await submit();
    await settle();
    expect(q('[data-testid="library-error"]').textContent).toContain('status 500');
    fail = false;
    await act(async () => (q('[data-testid="library-error"] button') as HTMLButtonElement).click());
    await settle();
    expect(calls).toHaveLength(2);
    expect(all('[data-testid="library-hit"]')).toHaveLength(2);
    const list = document.getElementById(q('[data-testid="library-app"]').getAttribute('list') ?? '');
    expect([...(list?.querySelectorAll('option') ?? [])].map((o) => o.getAttribute('value'))).toEqual(['writer']);
  });
});

const REFRESH = {
  enabled: true,
  running: false,
  plan_file: 'refresh-sources.json',
  background: { status: 'idle', wakes: 3, last_wake: '2026-12-09T10:00:00Z', error: null },
  problems: ['sources[2]: name must be letters and digits'],
  sources: [
    {
      name: 'notes', source: 'agents', every_hours: 12, files: 0, trees: 1, prepare: false, due: false,
      last_ok: '2026-12-09T09:00:00Z',
      last_run: { started: '2026-12-09T08:59:56Z', finished: '2026-12-09T09:00:00Z', seconds: 4.2, exit_code: 0, ok: true, error: '', stage: 'import', summary: { status: 'complete', changes: { added: 12, changed: 3, removed: 1 } } },
    },
    {
      name: 'broken', source: 'documents', every_hours: 24, files: 1, trees: 0, prepare: false, due: true,
      last_ok: null,
      last_run: { started: '2026-12-09T08:00:00Z', finished: '2026-12-09T08:00:01Z', seconds: 0.4, exit_code: null, ok: false, error: 'snapshot failed: FileNotFoundError', stage: 'snapshot', summary: null },
    },
    { name: 'fresh', source: 'links', every_hours: 6, files: 1, trees: 0, prepare: true, due: true, last_ok: null, last_run: null },
  ],
};

const VECTORS = {
  coverage: {
    items: { with_text: 200, by_model: { 'mini:384': 150, 'old:768': 20 } },
    chunks: { with_text: 400, by_model: { 'mini:384': 100 } },
  },
  filler: { status: 'running', embedded: 32, model: 'mini', dim: 384, error: null },
};

const HEALTH = { service: 'mopple-hoard', version: '0.1.0', modules: { store: true }, hoard_link: {} };

describe('Sources: refresh and vectors', () => {
  it('lists each source with its last run, result, counts and next run', async () => {
    mockFetch({ '/api/refresh': REFRESH, '/api/store/vectors': VECTORS, '/api/health': HEALTH });
    view = await mount(<SourcesScreen />);
    await settle();

    const notes = q('[data-testid="refresh-row-notes"]');
    expect(notes.textContent).toContain('agents, every 12 hours');
    expect(notes.querySelector('[data-testid="refresh-result"]')?.textContent).toBe('complete');
    expect(notes.textContent).toContain('4.2 s');
    expect(notes.querySelector('[data-testid="refresh-counts"]')?.textContent).toBe('+12~3−1');

    const broken = q('[data-testid="refresh-row-broken"]');
    expect(broken.querySelector('[data-testid="refresh-result"]')?.getAttribute('data-tone')).toBe('failed');
    expect(broken.textContent).toContain('at snapshot: snapshot failed: FileNotFoundError');
    expect(broken.textContent).toContain('Due now');

    expect(q('[data-testid="refresh-row-fresh"]').textContent).toContain('Never run');
    expect(q('[data-testid="refresh-problems"]').textContent).toContain('sources[2]');
    expect(q('[data-testid="refresh-background"]').textContent).toContain('Background refresher: idle');

    expect(q('[data-testid="vectors-model"]').textContent).toBe('mini:384');
    expect(q('[data-testid="vectors-items"]').textContent).toContain('150 of 200 with a vector');
    expect(q('[data-testid="vectors-items"]').textContent).toContain('old:768 (20)');
    expect(q('[data-testid="vectors-items"] [role="progressbar"]').getAttribute('aria-valuenow')).toBe('75');
    expect(q('[data-testid="vectors-chunks"]').textContent).toContain('100 of 400');
    expect(q('[data-testid="vectors-filler"]').textContent).toContain('running, 32 embedded since start');
  });

  it('asks before a refresh, forces only that source and follows it until it ends', async () => {
    let state = structuredClone(REFRESH);
    const calls = mockFetch({
      '/api/refresh': () => state,
      '/api/refresh/run': () => ({ started: true, only: ['notes'], force: true }),
      '/api/store/vectors': VECTORS,
      '/api/health': HEALTH,
    });
    view = await mount(<SourcesScreen />);
    await settle();

    await click('[data-testid="refresh-run-notes"]');
    expect(q('[data-testid="refresh-confirm"]').textContent).toContain('Refresh notes now?');
    await click('[data-testid="refresh-cancel"]');
    expect(calls.filter((c) => c.url === '/api/refresh/run')).toHaveLength(0);

    state = { ...state, running: true };
    await click('[data-testid="refresh-run-notes"]');
    await click('[data-testid="refresh-confirm-run"]');
    await settle();
    const run = calls.filter((c) => c.url === '/api/refresh/run');
    expect(run).toHaveLength(1);
    expect(bodyOf(run[0])).toEqual({ only: ['notes'], force: true });
    expect(q('[data-testid="refresh-row-notes"] [data-testid="refresh-result"]').textContent).toBe('Running…');
    expect((q('[data-testid="refresh-run-broken"]') as HTMLButtonElement).disabled).toBe(true);

    const done = JSON.parse(JSON.stringify(REFRESH));
    done.sources[0].last_run = { ...done.sources[0].last_run, started: '2026-12-09T11:00:00Z', finished: '2026-12-09T11:00:05Z', seconds: 5, summary: { status: 'complete', changes: { added: 0, changed: 2, removed: 0 } } };
    state = done;
    await settle(2100);
    expect(q('[data-testid="refresh-notice"]').textContent).toBe('notes: complete');
    expect(q('[data-testid="refresh-row-notes"] [data-testid="refresh-counts"]').textContent).toBe('+0~2−0');
  });

  it('says when the server refuses to start', async () => {
    mockFetch({
      '/api/refresh': REFRESH,
      '/api/refresh/run': { started: false, reason: 'A refresh is already running.' },
      '/api/store/vectors': VECTORS,
      '/api/health': HEALTH,
    });
    view = await mount(<SourcesScreen />);
    await settle();
    await click('[data-testid="refresh-run-fresh"]');
    await click('[data-testid="refresh-confirm-run"]');
    await settle();
    expect(q('[data-testid="refresh-notice"]').textContent).toBe('A refresh is already running.');
  });

  it('shows an instance without a plan and without the vector route', async () => {
    mockFetch({ '/api/refresh': { enabled: false, running: false, plan_file: 'refresh-sources.json', background: null, problems: [], sources: [] }, '/api/health': HEALTH });
    view = await mount(<SourcesScreen />);
    await settle();
    expect(document.body.textContent).toContain('No refresh plan');
    expect(document.body.textContent).toContain('refresh-sources.json');
    expect(q('[data-testid="refresh-background"]').textContent).toContain('off in this instance');
    expect(q('[data-testid="vectors-error"]').textContent).toContain('Not Found');
  });

  it('is translated to Spanish', async () => {
    setLang('es');
    mockFetch({ '/api/refresh': REFRESH, '/api/store/vectors': VECTORS, '/api/health': HEALTH });
    view = await mount(<SourcesScreen />);
    await settle();
    expect(document.body.textContent).toContain('Refresco periódico');
    expect(q('[data-testid="refresh-run-notes"]').textContent).toBe('Refrescar ahora');
    expect(q('[data-testid="refresh-row-fresh"]').textContent).toContain('Nunca ejecutada');
  });
});

describe('helpers', () => {
  it('reads locators the way a person says them', () => {
    expect(readableLocator('page:7')).toBe('page 7');
    expect(readableLocator('p-0123456789abcdef-0')).toBe('paragraph 1');
    expect(readableLocator('ord:2/chunk:x1/page:9')).toBe('page 9, part 3');
    expect(readableLocator('s4')).toBe('transcript segment 5');
    expect(readableLocator('L3:1-L8:2')).toBe('lines 3–8');
    expect(readableLocator('text:0-1200')).toBe('text, characters 0–1200');
    expect(readableLocator('something else')).toBe('something else');
    expect(readableLocator('')).toBe('');
  });

  it('formats ranges and durations', () => {
    expect(rangeText(0, 20, 153)).toBe('1–20 of 153');
    expect(rangeText(140, 13, 153)).toBe('141–153 of 153');
    expect(rangeText(0, 0, 0)).toBe('0 results');
    expect(durationText(4.25)).toBe('4.3 s');
    expect(durationText(185)).toBe('3 min 5 s');
    expect(durationText(null)).toBe('—');
  });

  it('reads recall, refresh and vector answers defensively', () => {
    const r = recallFrom({ hits: [{ uri: 'u', also_in: [{ uri: 'v', locator: null }, { title: 'no uri' }] }], total: 3, has_more: true, offset: 0 });
    expect(r.paged).toBe(true);
    expect(r.hits[0].alsoIn).toEqual([{ uri: 'v', title: 'v', chunkUri: '', locator: '' }]);
    expect(recallFrom({ hits: [] }).paged).toBe(false);
    expect(refreshFrom({}).sources).toEqual([]);
    expect(vectorsFrom({}).filler).toBeNull();
    expect(countsFrom({ created: 4 })).toEqual({ added: 4, changed: null, removed: null });
  });

  it('works out the next run like the server does', () => {
    const parse = (s: string) => Date.parse(s);
    const base: RefreshSource = { name: 'a', source: 'a', everyHours: 12, files: 1, trees: 0, prepare: false, due: false, lastOk: '', lastRun: null };
    const run = { started: '', finished: '2026-12-09T10:00:00Z', seconds: 1, ok: true, skipped: false, stage: 'import', error: '', status: '', counts: { added: null, changed: null, removed: null } };
    expect(nextRunAt({ ...base, due: true }, parse)).toBe(0);
    expect(nextRunAt({ ...base, lastRun: run }, parse)).toBe(Date.parse('2026-12-09T22:00:00Z'));
    expect(nextRunAt({ ...base, lastRun: { ...run, ok: false } }, parse)).toBe(Date.parse('2026-12-09T10:30:00Z'));
  });
});
