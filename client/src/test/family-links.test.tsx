import { act } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Route, Routes } from 'react-router';
import { ItemScreen } from '../screens/Item';
import { LibraryScreen } from '../screens/Library';
import { RecentScreen } from '../screens/Recent';
import { setLang } from '../i18n';
import { mockFetch, mount, settle, setInput, type Mounted } from './render';

let view: Mounted | null = null;
afterEach(() => {
  view?.unmount();
  view = null;
  document.body.innerHTML = '';
  setLang('en');
  vi.restoreAllMocks();
});

const q = (sel: string) => document.querySelector(sel) as HTMLElement;
const all = (sel: string) => [...document.querySelectorAll(sel)] as HTMLElement[];
const now = new Date().toISOString();

const WORK_PAGE = {
  item: {
    uri: 'hoard://talos/digest/meeting-3', kind: 'digest', title: 'Invented planning meeting', text: 'See hoard://kafka/document/41 too.',
    origin_app: 'talos', app: 'talos', by_app: 'talos', meta: {}, source: {}, scope: { sphere: 'work', project: 'p1', world: null },
    valid_from: now, valid_to: null, recorded_from: now, created_at: now, change: 'new',
  },
  revision: 'sha256:y', chunks: [], chunk_count: 0, links: { outgoing: [], incoming: [] }, fact_count: 0,
  scope_inferred: true, scope: { sphere: 'work', project: 'p1', world: null },
};

describe('family links', () => {
  it('the item page shows a URI opened without a scope in its own scope, and says so', async () => {
    const calls = mockFetch({ '/api/store/item_page': WORK_PAGE, '/api/store/open': { ok: false, reason: 'hub_down' } });
    view = await mount(
      <Routes>
        <Route path="/item" element={<ItemScreen />} />
      </Routes>,
      '/item?uri=hoard%3A%2F%2Ftalos%2Fdigest%2Fmeeting-3',
    );
    await settle();
    expect(q('[data-testid="item"]').dataset.state).toBe('ready');
    expect(calls.find((c) => c.url.startsWith('/api/store/item_page'))?.url).toBe('/api/store/item_page?uri=hoard%3A%2F%2Ftalos%2Fdigest%2Fmeeting-3&scope_mode=all');
    const notice = q('[data-testid="item-scope-inferred"]');
    expect(notice.textContent).toContain('work');
    expect(notice.textContent).toContain('p1');
  });

  it('no notice when the page was asked in a scope', async () => {
    mockFetch({ '/api/store/item_page': { ...WORK_PAGE, scope_inferred: undefined }, '/api/store/open': { ok: false, reason: 'hub_down' } });
    view = await mount(
      <Routes>
        <Route path="/item" element={<ItemScreen />} />
      </Routes>,
      '/item?uri=hoard%3A%2F%2Ftalos%2Fdigest%2Fmeeting-3&sphere=work&project=p1',
    );
    await settle();
    expect(q('[data-testid="item-scope-inferred"]')).toBeNull();
  });

  it('library results draw the URI as a family link, and open it through the store when the script is absent', async () => {
    const calls = mockFetch({
      '/api/store/recall': {
        hits: [{ uri: 'hoard://writer/note/a', kind: 'note', title: 'Plan', snippet: 'plan', by_app: 'writer', locator: 'p2', why: {},
          scope: { sphere: 'personal', project: null, world: null }, valid_from: now, recorded_from: now }],
        mode: 'text', vector_status: 'available', offset: 0, total: 1, has_more: false, terms: { used: ['plan'], dropped: [], too_short: [] }, freshness: {},
      },
      '/api/store/open': { ok: true, url: 'http://127.0.0.1:5300/#/notes/a', app: 'writer', exact: true, state: 'running' },
    });
    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-query"]') as HTMLInputElement, 'plan');
    await act(async () => (q('form[role="search"]') as HTMLFormElement).requestSubmit());
    await settle();
    expect(all('.mp-hit code').length).toBe(0);
    const link = q('[data-testid="library-hit-uri"]') as HTMLAnchorElement;
    expect(link.className).toBe('hoard-uri');
    expect(link.dataset.hoardUri).toBe('hoard://writer/note/a');
    expect(link.dataset.hoardLocator).toBe('p2');
    expect(link.textContent).toBe('writer \u00b7 Plan');
    const tab = { opener: {}, location: { href: '' } };
    const opened = vi.spyOn(window, 'open').mockImplementation(() => tab as unknown as Window);
    await act(async () => link.click());
    await settle();
    expect(opened).toHaveBeenCalledTimes(1);
    expect(calls.find((c) => c.url.startsWith('/api/store/open'))?.url).toBe('/api/store/open?uri=hoard%3A%2F%2Fwriter%2Fnote%2Fa&locator=p2');
    expect(tab.location.href).toBe('http://127.0.0.1:5300/#/notes/a');
    expect(tab.opener).toBeNull();
  });

  it('news draws each URI as a family link', async () => {
    mockFetch({
      '/api/store/recent': {
        items: [{ uri: 'hoard://writer/note/a', title: 'Plan', kind: 'note', app: 'writer', by_app: 'writer', scope: { sphere: 'personal' },
          valid_from: now, recorded_from: now, created_at: now, change: 'new', group: '2026-12-09' }],
        total: 1, has_more: false, offset: 0, group_by: 'day', groups: [{ key: '2026-12-09', count: 1 }],
        facets: { app: { writer: 1 }, kind: { note: 1 }, day: { '2026-12-09': 1 } }, excluded_kinds: [], since: now,
      },
    });
    view = await mount(<RecentScreen />);
    await settle();
    const link = q('[data-testid="recent-item-uri"]') as HTMLAnchorElement;
    expect(link.dataset.hoardUri).toBe('hoard://writer/note/a');
    expect(link.textContent).toBe('writer \u00b7 Plan');
  });
});
