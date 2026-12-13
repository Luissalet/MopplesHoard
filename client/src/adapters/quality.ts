import { ApiError, getJson, responseReason } from './api';

/** The recall quality bench, `/api/quality/*`. Shapes are the server's own. */

export type Mode = 'hybrid' | 'text' | 'meaning' | 'phrase';

export interface Summary {
  available?: boolean;
  reason?: string;
  questions?: number;
  graded?: number;
  hit1?: number | null;
  hit5?: number | null;
  recall5?: number | null;
  mrr?: number | null;
  forbidden?: number;
  other_sphere?: number;
  ended?: number;
  errors?: number;
  ms_p50?: number | null;
  ms_p95?: number | null;
}

export interface Question {
  key: string;
  query: string;
  expected: string[];
  hit1: boolean;
  hit5: boolean;
  rr: number;
  forbidden: string[];
  other_sphere: string[];
  ended: string[];
  top: string[];
  ms: number;
  error?: string;
}

export interface RunSummary {
  id: string;
  label: string;
  at: number;
  embedder: 'instance' | 'none';
  model: string | null;
  summary: Partial<Record<Mode, Summary>>;
}

export interface Run extends Omit<RunSummary, 'summary'> {
  modes: Partial<Record<Mode, { summary: Summary; questions: Question[] }>>;
}

export interface Metric { before: number | null; after: number | null; delta: number | null; verdict: 'better' | 'worse' | 'same' }
export interface Comparison {
  before: { id: string; label: string };
  after: { id: string; label: string };
  modes: Partial<Record<Mode, { metrics: Record<string, Metric>; changed: { key: string; query: string; verdict: string; before: { top: string[]; rr: number }; after: { top: string[]; rr: number } }[] }>>;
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

export const loadRuns = (signal?: AbortSignal) =>
  getJson<{ runs: RunSummary[]; corpus: { memories: number; questions: number; phrases: number } }>('/api/quality/runs', signal);
export const loadRun = (id: string, signal?: AbortSignal) => getJson<Run>(`/api/quality/runs/${encodeURIComponent(id)}`, signal);
export const startRun = (label: string, embedder: 'instance' | 'none') => send<Run>('POST', '/api/quality/runs', { label, embedder });
export const deleteRun = (id: string) => send<{ deleted: boolean }>('DELETE', `/api/quality/runs/${encodeURIComponent(id)}`);
export const compareRuns = (before: string, after: string) =>
  getJson<Comparison>(`/api/quality/compare?${new URLSearchParams({ before, after })}`);
