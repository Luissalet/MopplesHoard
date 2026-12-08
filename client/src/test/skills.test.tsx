import { act } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { SkillsScreen, unwrap, whyLine } from '../screens/Skills';
import type { SkillSummary } from '../adapters/skills';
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
const click = (el: Element) => act(async () => { (el as HTMLElement).click(); });

const review: SkillSummary = {
  slug: 'code-review-checklist', name: 'code-review-checklist', description: 'Review a change before it is merged.',
  category: 'engineering', tags: ['review', 'git'], auto_tags: ['git'], state: 'shelved', source: 'own', source_label: 'Own library',
  origin_url: '', license: 'own', reuse: 'free', quality: 0.9, flags: [], trust: 0.7, served: 0, uses: 0, helpful: 0, unhelpful: 0,
  duplicate_of: null,
};
const risky: SkillSummary = { ...review, slug: 'risky', name: 'risky', state: 'candidate', flags: ['pipes-remote-script'], reuse: 'check', license: '', source_label: 'someone/pack' };
const stats = {
  skills: 2, shelved: 1, candidates: 1, copies: 0, flagged: 1, sources: 1, apps: 1, tags: 2, open_gaps: 1, unread_candidates: 1, recommendations: 0, feedback: 0,
  meaning_search: false, categories: { engineering: 2 }, settings: { rescan_hours: 12, discovery_feed: true, discovery_batch: 15 },
};
const detail = (s: SkillSummary) => ({ ...s, body: '## Procedure\n\n1. Read the diff.\n', files: [{ path: 'references/severity.md', bytes: 30 }], triggers: [], copies: [], version: '1.0.0', review: { model: 'local', procedure: true, quality: 4, reason: 'Clear steps.' } });

function routes(extra: Record<string, unknown> = {}) {
  return {
    '/api/skillbank/stats': stats,
    '/api/skillbank/tags': { facets: {}, tags: [{ tag: 'review', facet: 'task', label: 'review', count: 2 }, { tag: 'web', facet: 'domain', label: 'web', count: 1 }] },
    '/api/skillbank/skills': { total: 2, offset: 0, items: [review, risky] },
    '/api/skillbank/skills/code-review-checklist': detail(review),
    '/api/skillbank/skills/risky': detail(risky),
    ...extra,
  };
}

describe('Skills', () => {
  it('lists the bank, filters by tag and shows a skill with its warnings', async () => {
    const calls = mockFetch(routes());
    view = await mount(<SkillsScreen />);
    await settle();
    expect(q('[data-testid="skills-stats"]').textContent).toContain('2 skills');
    expect(q('[data-testid="skills-stats"]').textContent).toContain('no embedding model');
    expect(all('[data-testid="skill-row"]')).toHaveLength(2);

    await click(q('[data-testid="tag-web"]'));
    await settle();
    expect(calls.at(-1)!.url).toContain('tags=web');

    await click(all('[data-testid="skill-row"]')[1]);
    await settle();
    expect(q('[data-testid="skill-flags"]').textContent).toContain('pipes-remote-script');
    expect(q('[data-testid="skill-detail"]').textContent).toContain('Licence not checked');
    expect(q('[data-testid="skill-body"]').textContent).toContain('Read the diff.');
    expect(q('[data-testid="skill-shelve"]')).toBeTruthy();
    expect(q('[data-testid="skill-review"]').textContent).toContain('4/5 · Clear steps.');
  });

  it('recommends for a need, explains why, records feedback and reports a gap', async () => {
    const suggestion = { ...review, score: 1.2, why: { signals: { text: 1, tags: 0.7 }, matched_tags: ['review'], matched_terms: ['pull', 'request'], coverage: 0.7, agreement: 1 } };
    const calls = mockFetch(routes({
      '/api/skillbank/recommend': (_url: string, init?: RequestInit) =>
        String(init?.body).includes('renta') ? { items: [], served: false, meaning: 'no_model' } : { items: [suggestion], served: true, meaning: 'no_model' },
      '/api/skillbank/skills/code-review-checklist/feedback': { ...detail(review), helpful: 1, uses: 1, trust: 0.76 },
    }));
    view = await mount(<SkillsScreen />);
    await settle();
    setInput(q('[data-testid="skills-need"]') as HTMLInputElement, 'review a pull request');
    await act(async () => (q('form[role="search"]') as HTMLFormElement).requestSubmit());
    await settle();
    expect(q('[data-testid="skills-count"]').textContent).toContain('1 suggestion');
    expect(q('[data-testid="skill-row"]').textContent).toContain('tags: review');
    expect(q('[data-testid="skill-detail"]')).toBeTruthy();

    await click(q('[data-testid="skill-helpful"]'));
    await settle();
    const sent = calls.find((c) => c.url.endsWith('/feedback'))!;
    expect(JSON.parse(String(sent.init?.body))).toEqual({ outcome: 'helpful', need: 'review a pull request' });
    expect(q('[data-testid="skill-detail"]').textContent).toContain('76%');

    setInput(q('[data-testid="skills-need"]') as HTMLInputElement, 'hacer la renta');
    await act(async () => (q('form[role="search"]') as HTMLFormElement).requestSubmit());
    await settle();
    expect(q('[data-testid="skills-gap"]')).toBeTruthy();
  });

  it('manages sources and gaps, in Spanish too', async () => {
    const source = { id: 'own', kind: 'folder', location: 'C:/skills', label: 'Own library', license: 'own', default_state: 'shelved', watch: true, revision: '', last_scan: null, last_result: {}, skills: 2 };
    const calls = mockFetch(routes({
      '/api/skillbank/sources': (_url: string, init?: RequestInit) =>
        init?.method === 'POST' ? { source: { ...source, id: 'a-b', label: 'a/b' }, scan: { added: 3, updated: 0 } }
          : { sources: [source], suggested: [{ kind: 'github', location: 'a/b', label: 'A pack' }] },
      '/api/skillbank/gaps': { gaps: [{ need: 'hacer la renta', app: '', hits: 2, best_slug: '', last_at: '' }] },
      '/api/skillbank/gaps/close': { closed: true },
      '/api/skillbank/review': { read: 1, shelved: ['risky'], kept: 0, failed: 0, stopped: '', left: 0 },
    }));
    setLang('es');
    view = await mount(<SkillsScreen />);
    await settle();
    await click(q('[data-testid="skills-tab-sources"]'));
    await settle();
    expect(q('[data-testid="source-row"]').textContent).toContain('2 skills');
    await click(q('[data-testid="source-suggested"] button'));
    await settle();
    const post = calls.find((c) => c.url === '/api/skillbank/sources' && c.init?.method === 'POST')!;
    expect(JSON.parse(String(post.init?.body))).toEqual({ kind: 'github', location: 'a/b', label: 'A pack' });
    expect(q('[data-testid="source-note"]').textContent).toBe('a/b: 3 skills añadidas');

    await click(q('[data-testid="source-review"]'));
    await settle();
    expect(q('[data-testid="source-note"]').textContent).toBe('1 leídas, 1 aprobadas, quedan 0');

    await click(q('[data-testid="skills-tab-gaps"]'));
    await settle();
    expect(q('[data-testid="gap-row"]').textContent).toContain('pedida 2 veces');
    await click(q('[data-testid="gap-row"] button'));
    await settle();
    expect(calls.some((c) => c.url === '/api/skillbank/gaps/close')).toBe(true);
  });

  it('shows what a family app carries and puts a suggested skill on its shelf', async () => {
    const app = { id: 'vulcan', name: "Vulcan's Hoard", purpose: 'Printing figures.' };
    const calls = mockFetch(routes({
      '/api/skillbank/apps': { apps: [{ ...app, carries: 1, seen_at: '' }] },
      '/api/skillbank/apps/vulcan': { ...app, carries: [review], suggested: [{ ...review, slug: 'mesh', name: 'mesh', assignable: true }, { ...risky, assignable: false }] },
      '/api/skillbank/apps/vulcan/assign': { ...app, carries: [], suggested: [] },
    }));
    setLang('es');
    view = await mount(<SkillsScreen />);
    await settle();
    await click(q('[data-testid="skills-tab-apps"]'));
    await settle();
    expect(q('[data-testid="app-row"]').textContent).toContain('lleva 1 skill');
    await click(q('[data-testid="app-row"]'));
    await settle();
    expect(all('[data-testid="app-carried"]')).toHaveLength(1);
    const suggested = all('[data-testid="app-suggested"]');
    expect(suggested[1].textContent).toContain('Fuera de la biblioteca de la familia');
    await click(suggested[0].querySelector('button')!);
    await settle();
    const sent = calls.find((c) => c.url === '/api/skillbank/apps/vulcan/assign')!;
    expect(JSON.parse(String(sent.init?.body))).toEqual({ slug: 'mesh', on: true, export: false });
  });

  it('joins hard-wrapped paragraphs and leaves structure alone', () => {
    const body = ['# Title', 'one line', 'continues here', '', '- item', '  still the item', '1. step', 'text after', 'a break  ', 'kept', '```', 'code', 'lines', '```', '| a | b |', 'tail'].join('\n');
    expect(unwrap(body).split('\n')).toEqual([
      '# Title', 'one line continues here', '', '- item still the item', '1. step text after a break  ', 'kept', '```', 'code', 'lines', '```', '| a | b |', 'tail',
    ]);
  });

  it('says nothing when there is no reason to give', () => {
    expect(whyLine(review)).toBe('');
  });
});
