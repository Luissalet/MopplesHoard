import { act } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { Route, Routes } from 'react-router';
import { ItemScreen, metaText } from '../screens/Item';
import { RecentScreen, runsOf } from '../screens/Recent';
import { LibraryScreen } from '../screens/Library';
import { cardFrom, itemHref, recentBody, recentFrom, recallFrom, scopeOfParams } from '../adapters/mopple';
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
const hoursAgo = (n: number) => new Date(Date.now() - n * 3600000).toISOString();

const PAGE = {
  item: {
    uri: 'hoard://kafka/document/7', kind: 'document', title: 'Lease contract', text: '', origin_app: 'kafka', app: 'kafka',
    by_app: 'kafka', meta: { year: 2026, tags: ['home'] }, source: {}, scope: { sphere: 'personal', project: null, world: null },
    valid_from: hoursAgo(72), valid_to: null, recorded_from: hoursAgo(2), created_at: hoursAgo(72), change: 'changed',
  },
  revision: 'sha256:x',
  chunks: [
    { uri: 'hoard://mopple/chunk/1', ordinal: 0, locator: 'page:1', text: 'first page' },
    { uri: 'hoard://mopple/chunk/2', ordinal: 1, locator: 'page:2', text: 'second page' },
  ],
  chunk_count: 2,
  links: {
    outgoing: [{ uri: 'hoard://people/person/1', rel: 'about', title: 'Ana', kind: 'person', app: 'people', external: false }],
    incoming: [{ uri: 'hoard://links/link/9', rel: 'cites', title: 'A link', kind: null, app: 'links', external: true }],
  },
  fact_count: 0,
};

function itemRoutes() {
  return (
    <Routes>
      <Route path="/item" element={<ItemScreen />} />
    </Routes>
  );
}

describe('item page', () => {
  it('builds and reads its address', () => {
    expect(itemHref('hoard://a/b/1')).toBe('/item?uri=hoard%3A%2F%2Fa%2Fb%2F1');
    const href = itemHref('hoard://a/b/1', { sphere: 'work', project: 'p', world: null }, 'page:2');
    expect(href).toBe('/item?uri=hoard%3A%2F%2Fa%2Fb%2F1&locator=page%3A2&sphere=work&project=p');
    expect(scopeOfParams(new URLSearchParams(href.split('?')[1]))).toEqual({ sphere: 'work', project: 'p', world: null });
    expect(metaText(['a', 1])).toBe('["a",1]');
  });

  it('says whose something is, and of somebody of a world what the apps have made', async () => {
    mockFetch({ '/api/store/item_page': PAGE });
    view = await mount(itemRoutes(), '/item?uri=hoard%3A%2F%2Fkafka%2Fdocument%2F7');
    await settle();
    expect(q('[data-testid=item-made-from]').getAttribute('uri')).toBe('hoard://kafka/document/7');
    expect(document.querySelectorAll('script[src="/api/family/world.js"]').length).toBe(1);
    view.unmount();
    const uri = 'hoard://writer/character/9';
    mockFetch({ '/api/store/item_page': { ...PAGE, item: { ...PAGE.item, uri, kind: 'character', title: 'Nerea' } } });
    view = await mount(itemRoutes(), `/item?uri=${encodeURIComponent(uri)}`);
    await settle();
    expect(q('[data-testid=item-world]').getAttribute('uri')).toBe(uri);
    expect(document.querySelector('[data-testid=item-made-from]')).toBeNull();
  });

  it('shows the item, jumps to its fragment and offers its app and its URI', async () => {
    const calls = mockFetch({
      '/api/store/item_page': PAGE,
      '/api/store/open': { ok: true, url: 'http://127.0.0.1:5200/#/documentos/7?p=2', app: 'kafka', app_name: "Kafka's Hoard", exact: true, state: 'running' },
    });
    view = await mount(itemRoutes(), '/item?uri=hoard%3A%2F%2Fkafka%2Fdocument%2F7&locator=page%3A2');
    await settle();
    expect(q('[data-testid="item"]').dataset.state).toBe('ready');
    expect(q('[data-testid="item-title"]').textContent).toBe('Lease contract');
    expect(q('[data-testid="item-change"]').textContent).toBe('Changed');
    expect(q('[data-testid="item-recorded"]').textContent).toContain('2 h ago');
    const current = all('[data-testid="item-fragment"]').find((li) => li.dataset.current);
    expect(current?.textContent).toContain('second page');
    expect(document.activeElement).toBe(current);
    const open = q('[data-testid="item-open-link"]') as HTMLAnchorElement;
    expect(open.href).toBe('http://127.0.0.1:5200/#/documentos/7?p=2');
    expect(open.textContent).toContain("Open in Kafka's Hoard");
    expect(calls.find((c) => c.url.startsWith('/api/store/open'))?.url).toBe('/api/store/open?uri=hoard%3A%2F%2Fkafka%2Fdocument%2F7&locator=page%3A2');
    expect(q('[data-testid="item-meta"]').textContent).toContain('["home"]');
    expect(all('[data-testid="item-link"]').map((a) => a.textContent)).toEqual(['Ana']);
    expect(q('[data-testid="item-incoming"]').textContent).toContain('A link');
    let copied = '';
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (v: string) => void (copied = v) }, configurable: true });
    await act(async () => q('[data-testid="item-copy"]').click());
    expect(copied).toBe('hoard://kafka/document/7');
    expect(q('[data-testid="item-copy"]').textContent).toContain('Copied');
  });

  it('says when the hub cannot open it, and hides the button for its own items', async () => {
    mockFetch({ '/api/store/item_page': PAGE, '/api/store/open': { ok: false, reason: 'hub_down' } });
    view = await mount(itemRoutes(), '/item?uri=hoard%3A%2F%2Fkafka%2Fdocument%2F7');
    await settle();
    expect(q('[data-testid="item-open-off"]')).toBeTruthy();
    view.unmount();
    const own = { ...PAGE, item: { ...PAGE.item, uri: 'hoard://mopple/entity/x', app: 'mopple', origin_app: 'mopple' } };
    const calls = mockFetch({ '/api/store/item_page': own });
    view = await mount(itemRoutes(), '/item?uri=hoard%3A%2F%2Fmopple%2Fentity%2Fx');
    await settle();
    expect(q('[data-testid="item-open"]')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/store/open'))).toBe(false);
  });

  it('asks in another scope when the item is not in this one', async () => {
    const calls = mockFetch({ '/api/store/item_page': (url: string) => (url.includes('sphere=work') ? PAGE : 404) });
    view = await mount(itemRoutes(), '/item?uri=hoard%3A%2F%2Fkafka%2Fdocument%2F7');
    await settle();
    expect(q('[data-testid="item"]').dataset.state).toBe('missing');
    setInput(q('[data-testid="item-scope-sphere"]') as HTMLSelectElement, 'work');
    await act(async () => q('[data-testid="item-scope-go"]').click());
    await settle();
    expect(q('[data-testid="item"]').dataset.state).toBe('ready');
    expect(calls.map((c) => c.url).filter((u) => u.startsWith('/api/store/item_page'))).toEqual([
      '/api/store/item_page?uri=hoard%3A%2F%2Fkafka%2Fdocument%2F7&scope_mode=all',
      '/api/store/item_page?uri=hoard%3A%2F%2Fkafka%2Fdocument%2F7&sphere=work&scope_mode=sphere',
    ]);
  });
});

const RECENT = (body: Record<string, unknown>) => ({
  items: [
    { uri: 'hoard://writer/note/a', title: 'Plan', kind: 'note', app: 'writer', by_app: 'writer', scope: { sphere: 'personal' },
      valid_from: hoursAgo(1), recorded_from: hoursAgo(1), created_at: hoursAgo(1), change: 'new', group: body.group_by === 'app' ? 'writer' : '2026-12-09' },
    { uri: 'hoard://kafka/document/b', title: 'Invoice', kind: 'document', app: 'kafka', by_app: 'kafka', scope: { sphere: 'personal' },
      valid_from: hoursAgo(30), recorded_from: hoursAgo(3), created_at: hoursAgo(30), change: 'changed', group: body.group_by === 'app' ? 'kafka' : '2026-12-09' },
  ],
  total: 2, has_more: false, offset: 0, group_by: body.group_by,
  groups: body.group_by === 'app' ? [{ key: 'writer', count: 1 }, { key: 'kafka', count: 1 }] : [{ key: '2026-12-09', count: 2 }],
  facets: { app: { writer: 1, kafka: 1 }, kind: { note: 1, document: 1 }, day: { '2026-12-09': 2 } },
  excluded_kinds: ['refresh-status'], since: hoursAgo(168),
});

describe('news', () => {
  it('sends the filters the store takes', () => {
    const body = recentBody({ scope: { sphere: 'work', project: null, world: null }, since: '7d', apps: ['a', 'b'], kinds: ['note'], includeOperational: true, groupBy: 'app', limit: 50, offset: 0, tzOffsetMinutes: 60 });
    expect(body).toEqual({ scope: { sphere: 'work', project: null, world: null }, limit: 50, offset: 0, group_by: 'app', tz_offset_minutes: 60, since: '7d', source_app: ['a', 'b'], kinds: ['note'], include_operational: true });
    expect(recentBody({ scope: { sphere: 'personal', project: null, world: null }, since: '', apps: ['a'], kinds: [], includeOperational: false, groupBy: 'day', limit: 5, offset: 5, tzOffsetMinutes: 0 }).source_app).toBe('a');
    const parsed = recentFrom(RECENT({ group_by: 'app' }));
    expect(parsed.items[1].change).toBe('changed');
    expect(runsOf(parsed.items).map((r) => r.key)).toEqual(['writer', 'kafka']);
    expect(cardFrom({ uri: 'hoard://x/y/1' }).app).toBe('x');
  });

  it('lists the news by day, filters by app and opens each item', async () => {
    const calls = mockFetch({ '/api/store/recent': (_: string, init?: RequestInit) => RECENT(JSON.parse(String(init?.body))) }, '/api/store/recent');
    view = await mount(<RecentScreen />);
    await settle();
    const first = JSON.parse(String(calls[0].init?.body));
    expect(first).toMatchObject({ since: '7d', group_by: 'day', limit: 50, offset: 0 });
    expect(all('[data-testid="recent-group-section"]').length).toBe(1);
    expect(q('[data-testid="recent-group-section"] h2').textContent).toContain('2');
    expect(all('[data-testid="recent-item-link"]').map((a) => a.getAttribute('href'))).toEqual([
      '/item?uri=hoard%3A%2F%2Fwriter%2Fnote%2Fa&sphere=personal', '/item?uri=hoard%3A%2F%2Fkafka%2Fdocument%2Fb&sphere=personal',
    ]);
    expect(q('[data-testid="recent-item-when"]').textContent).toMatch(/^\d{1,2}:\d\d$|^\d{1,2} [A-Z][a-z]{2}/);
    expect(q('[data-testid="recent-summary"]').textContent).toContain('2 items');
    setInput(q('[data-testid="recent-group"]') as HTMLSelectElement, 'app');
    await settle();
    expect(all('[data-testid="recent-group-section"]').map((s) => s.dataset.key)).toEqual(['writer', 'kafka']);
    await act(async () => all('[data-testid="recent-group-chip"]')[1].click());
    await settle();
    expect(JSON.parse(String(calls[calls.length - 1].init?.body)).source_app).toBe('kafka');
  });
});

describe('library results', () => {
  it('link to the item page and say how old they are', async () => {
    expect(recallFrom({ hits: [{ uri: 'hoard://a/b/1', valid_from: '2026-01-01T00:00:00+00:00', scope: { sphere: 'work', project: 'p' } }] }).hits[0])
      .toMatchObject({ validFrom: '2026-01-01T00:00:00+00:00', scope: { sphere: 'work', project: 'p', world: null } });
    mockFetch({
      '/api/store/recall': {
        hits: [{ uri: 'hoard://writer/note/a', kind: 'note', title: 'Plan', snippet: 'plan', by_app: 'writer', locator: 'p2', why: {},
          scope: { sphere: 'work', project: null, world: null }, valid_from: hoursAgo(50), recorded_from: hoursAgo(1) }],
        mode: 'text', vector_status: 'available', offset: 0, total: 1, has_more: false, terms: { used: ['plan'], dropped: [], too_short: [] }, freshness: {},
      },
    });
    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-query"]') as HTMLInputElement, 'plan');
    await act(async () => (q('form[role="search"]') as HTMLFormElement).requestSubmit());
    await settle();
    expect(q('[data-testid="library-hit-link"]').getAttribute('href')).toBe('/item?uri=hoard%3A%2F%2Fwriter%2Fnote%2Fa&locator=p2&sphere=work');
    const date = q('[data-testid="library-hit-date"]');
    expect(date.getAttribute('title')).toContain('2 d ago');
    expect(date.textContent).toMatch(/^\d{1,2} [A-Z][a-z]{2}/);
    expect(date.getAttribute('title')).toContain('Recorded');
  });
});
