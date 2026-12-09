import { act } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { LibraryScreen, whyText } from '../screens/Library';
import { SourcesScreen } from '../screens/Sources';
import { EntitiesScreen } from '../screens/Entities';
import { Shell } from '../App';
import { appOf, recallFrom } from '../adapters/mopple';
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
const submit = () => act(async () => (q('form[role="search"]') as HTMLFormElement).requestSubmit());

describe('Library', () => {
  it('starts empty and searches the store with every filter', async () => {
    const calls = mockFetch({
      '/api/store/recall': {
        hits: [
          {
            uri: 'hoard://mopple/note/n1',
            kind: 'note',
            title: 'Meeting with the bank',
            snippet: 'Loan terms agreed',
            score: 0.8,
            by_app: 'mopple',
            locator: 'p2',
            why: { mode: 'text', signals: [{ kind: 'fts' }, { kind: 'graph' }] },
          },
        ],
        mode: 'text',
        vector_status: 'no embedding model configured',
      },
    });
    view = await mount(<LibraryScreen />);
    expect(q('[data-testid="empty-state"]').textContent).toContain('Nothing searched yet');

    setInput(q('[data-testid="library-query"]') as HTMLInputElement, 'bank');
    setInput(q('[data-testid="library-kind"]') as HTMLSelectElement, 'note');
    setInput(q('[data-testid="library-sphere"]') as HTMLSelectElement, 'work');
    setInput(q('[data-testid="library-project"]') as HTMLInputElement, 'house');
    setInput(q('[data-testid="library-app"]') as HTMLInputElement, 'ledger');
    setInput(q('[data-testid="library-asof"]') as HTMLInputElement, '2026-01-31');
    await submit();
    await settle();

    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe('/api/store/recall');
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      query: 'bank',
      kinds: ['note'],
      scope: { sphere: 'work', project: 'house', world: null },
      scope_mode: 'project',
      source_app: 'ledger',
      as_of: '2026-01-31',
      limit: 20,
      match: 'any',
      order: 'relevance',
      offset: 0,
    });
    const hits = document.querySelectorAll('[data-testid="library-hit"]');
    expect(hits).toHaveLength(1);
    expect(hits[0].textContent).toContain('Meeting with the bank');
    expect(hits[0].textContent).toContain('fts · graph');
    expect(q('[data-testid="library-mode"]').textContent).toContain('no embedding model configured');
  });

  it('says so when nothing matches, and shows the server reason on failure', async () => {
    mockFetch({ '/api/store/recall': { hits: [], mode: 'text', vector_status: 'unavailable' } });
    view = await mount(<LibraryScreen />);
    setInput(q('[data-testid="library-query"]') as HTMLInputElement, 'nothing');
    await submit();
    await settle();
    expect(document.body.textContent).toContain('No results');

    mockFetch({});
    await submit();
    await settle();
    expect(q('[data-testid="library-error"]').textContent).toContain('Not Found');
  });
});

describe('Sources', () => {
  it('lists the modules /api/health reports and the family block', async () => {
    mockFetch({
      '/api/health': {
        service: 'mopple-hoard',
        version: '0.1.0',
        modules: { store: true, brain: false },
        hoard_link: { connected: false, hub: 'http://127.0.0.1:8810' },
      },
    });
    view = await mount(<SourcesScreen />);
    await settle();
    expect(q('[data-testid="module-store"]').dataset.on).toBe('true');
    expect(q('[data-testid="module-brain"]').textContent).toContain('not installed in this instance');
    expect(q('[data-testid="sources-link"]').textContent).toContain('http://127.0.0.1:8810');
  });
});

describe('Entities', () => {
  it('shows a real empty state when the brain has none', async () => {
    mockFetch({ '/api/brain/entities': { entities: [] } });
    view = await mount(<EntitiesScreen />);
    await settle(250);
    expect(document.body.textContent).toContain('Entities appear when notes in Brain are extracted.');
  });

  it('lists entities with their relation count', async () => {
    mockFetch({
      '/api/brain/entities': { entities: [{ id: 'e1', name: 'Ada', type: 'person', relations: 2 }] },
    });
    view = await mount(<EntitiesScreen />);
    await settle(250);
    const rows = document.querySelectorAll('[data-testid="entity-row"]');
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).toContain('Ada');
    expect(rows[0].textContent).toContain('2 relations');
  });
});

describe('Shell', () => {
  it('switches the interface to Spanish', async () => {
    mockFetch({ '/api/store/recall': { hits: [] } });
    view = await mount(<Shell />, '/library');
    expect(q('[data-testid="nav-library"]').textContent).toBe('Library');
    await act(async () => setLang('es'));
    expect(q('[data-testid="nav-library"]').textContent).toBe('Biblioteca');
    expect(q('[data-testid="nav-brain"]').textContent).toBe('Cerebro');
    expect(document.body.textContent).toContain('Aún no has buscado nada');
  });
});

describe('adapters', () => {
  it('reads recall results defensively', () => {
    expect(recallFrom({}).hits).toEqual([]);
    const r = recallFrom({ hits: [{ uri: 'hoard://ledger/entry/7' }], vector_status: { reason: 'no model' } });
    expect(r.hits[0].title).toBe('hoard://ledger/entry/7');
    expect(r.vectorStatus).toBe('no model');
    expect(appOf('hoard://ledger/entry/7')).toBe('ledger');
    expect(appOf('note.md')).toBe('');
    expect(whyText({ signals: ['fts', 'fts', 'vector'] })).toBe('fts · vector');
  });
});
