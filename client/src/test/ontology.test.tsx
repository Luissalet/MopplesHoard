import { act } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { OntologyScreen } from '../screens/Ontology';
import { setLang } from '../i18n';
import { mockFetch, mount, settle, setInput, type Mounted } from './render';

let view: Mounted | null = null;
afterEach(() => { view?.unmount(); view = null; document.body.innerHTML = ''; setLang('en'); });
const q = (sel: string) => document.querySelector(sel) as HTMLElement;
const all = (sel: string) => [...document.querySelectorAll(sel)] as HTMLElement[];
const click = (el: Element) => act(async () => { (el as HTMLElement).click(); });

const term = { id: 'entity:order', name: 'order', name_es: 'pedido', description: 'A purchase.', synonyms: [], kind: 'entity', family: '', state: 'proposed', origin: 'model',
  tables: [{ source: 'shop', table: 'orders', sql_name: 'shop."orders"', columns: [] }] };
const join = { id: 'j1', kind: 'inferred', state: 'proposed', matched_rows: 2, on: 'ledger."entries"."order_id" = shop."orders"."id"',
  left: { source: 'ledger', table: 'entries', column: 'order_id' }, right: { source: 'shop', table: 'orders', column: 'id' } };
const routes = {
  '/api/ontology/stats': { sources: 2, terms: 5, ratified_terms: 0, joins: 1, declared_joins: 0, sql: 1, ratified_sql: 0, meaning_search: true },
  '/api/ontology/terms': { terms: [term] },
  '/api/ontology/joins': { joins: [join, { ...join, id: 'j2', evidence: {
    basis: 'ambiguous', checked_at: '2026-01-01T10:00:00Z', alternatives: ['archive.orders.id'],
    sample: { rows: 4, matched_keys: 1, distinct_keys: 2, null_rows: 1, unmatched_rows: 1, extra_rows: 2 },
  } }] },
  '/api/ontology/sql': { sql: [{ id: 's1', question: 'how many', sql: 'SELECT 1', state: 'proposed', origin: 'model', uses: 2 }] },
  '/api/ontology/review': { state: 'ratified' },
  '/api/ontology/compile': { sources: 2, terms: 5, new_terms: 1, joins: 1, described: 1 },
  '/api/ontology/ask': { ok: true, columns: ['name', 'paid'], rows: [['Ana', 30], ['Blas', null]], truncated: false, ms: 4, sql: 'SELECT name, paid FROM x', sources: ['shop'] },
};

describe('Ontology', () => {
  it('asks, shows the rows and the SQL that answered', async () => {
    const calls = mockFetch(routes);
    setLang('es');
    view = await mount(<OntologyScreen />);
    await settle();
    expect(q('[data-testid="onto-stats"]').textContent).toContain('2 bases declaradas');
    setInput(q('[data-testid="onto-question"]') as HTMLInputElement, 'cuánto pagó cada cliente');
    await click(q('[data-testid="onto-ask"]'));
    await settle();
    expect(q('[data-testid="onto-answer"]').textContent).toContain('2 filas');
    expect(all('[data-testid="onto-answer"] td').map((td) => td.textContent)).toEqual(['Ana', '30', 'Blas', '—']);
    expect((q('[data-testid="onto-sql"]') as HTMLTextAreaElement).value).toBe('SELECT name, paid FROM x');
    expect(JSON.parse(String(calls.find((c) => c.url === '/api/ontology/ask')!.init?.body))).toEqual({ question: 'cuánto pagó cada cliente', sql: '' });
  });

  it('lists terms, joins and statements and sends a verdict', async () => {
    const calls = mockFetch(routes);
    view = await mount(<OntologyScreen />);
    await settle();
    await click(q('[data-testid="onto-tab-terms"]'));
    await new Promise((r) => setTimeout(r, 260));
    await settle();
    expect(q('[data-testid="term-row"]').textContent).toContain('shop."orders"');
    await click(q('[data-testid="term-row"] button'));
    await settle();
    expect(JSON.parse(String(calls.find((c) => c.url === '/api/ontology/review')!.init?.body))).toEqual({ what: 'term', id: 'entity:order', state: 'ratified' });
    await click(q('[data-testid="onto-tab-joins"]'));
    await settle();
    expect(q('[data-testid="join-row"]').textContent).toContain('2 matching rows');
    const evidence = all('[data-testid="join-row"]')[1].textContent;
    expect(evidence).toContain('Several possible targets');
    expect(evidence).toContain('Distinct keys matched 1/2');
    expect(evidence).toContain('archive.orders.id');
    expect(evidence).toContain('Extra rows after joining 2');
    await click(q('[data-testid="onto-tab-sql"]'));
    await settle();
    expect(q('[data-testid="sql-row"]').textContent).toContain('used 2 times');
    await click(q('[data-testid="onto-compile"]'));
    await settle();
    expect(q('[data-testid="onto-note"]').textContent).toContain('5 terms');
  });
});
