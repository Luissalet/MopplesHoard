import { ApiError, getJson, responseReason } from './api';

/** The ontology's endpoints, `/api/ontology/*`. Shapes are the server's own. */

export type State = 'proposed' | 'ratified' | 'rejected';
export interface TermTable { source: string; table: string; sql_name: string; columns: { name: string; role: string }[] }
export interface Term {
  id: string; name: string; name_es: string; description: string; synonyms: string[]; kind: 'entity' | 'attribute';
  family: string; state: State; origin: string; tables: TermTable[]; score?: number;
}
export interface Join {
  id: string; kind: 'declared' | 'inferred'; state: State; matched_rows: number; on: string;
  evidence?: {
    basis: 'declared' | 'limited' | 'ambiguous' | 'multiplying' | 'sample'; checked_at: string; alternatives: string[];
    sample: { rows: number; null_rows: number; unmatched_rows: number; distinct_keys: number;
              matched_keys: number; extra_rows: number } | null;
  };
  left: { source: string; table: string; column: string }; right: { source: string; table: string; column: string };
}
export interface Statement { id: string; question: string; sql: string; state: State; origin: string; uses: number }
export interface OntologyStats {
  sources: number; terms: number; ratified_terms: number; joins: number; declared_joins: number; sql: number;
  ratified_sql: number; meaning_search: boolean; undescribed?: number; describing?: boolean;
}
export interface Answer {
  ok: boolean; kind?: string; error?: string; columns?: string[]; rows?: unknown[][]; truncated?: boolean; sql?: string;
  ms?: number; sources?: string[]; tables?: string[];
}

async function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    credentials: 'same-origin',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(await responseReason(response, path), response.status);
  return (await response.json()) as T;
}

const BASE = '/api/ontology';
export const loadStats = (signal?: AbortSignal) => getJson<OntologyStats>(`${BASE}/stats`, signal);
export const loadTerms = (q: string, signal?: AbortSignal) =>
  getJson<{ terms: Term[] }>(`${BASE}/terms${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ''}`, signal);
export const loadJoins = (signal?: AbortSignal) => getJson<{ joins: Join[] }>(`${BASE}/joins`, signal);
export const loadSql = (signal?: AbortSignal) => getJson<{ sql: Statement[] }>(`${BASE}/sql`, signal);
export const compile = () => send<{ sources: number; terms: number; new_terms: number; joins: number; described: number }>('POST', `${BASE}/compile`);
export const ask = (question: string, sql: string) => send<Answer>('POST', `${BASE}/ask`, { question, sql });
export const review = (what: 'term' | 'join' | 'sql', id: string, state: State) => send<{ state: State }>('POST', `${BASE}/review`, { what, id, state });
