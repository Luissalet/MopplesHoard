import { ApiError, getJson, responseReason } from './api';
import { obj } from './brain';

/**
 * Mopple's own endpoints: `/api/health` and the store's `/api/store/*`
 * (contract in docs/STORE.md). The Brain screen keeps its own adapter.
 */

export type Sphere = 'personal' | 'work' | 'freelance';

export interface Scope {
  sphere: Sphere;
  project: string | null;
  world: string | null;
}

export interface RecallQuery {
  query: string;
  scope: Scope;
  kinds: string[];
  sourceApp: string;
  asOf: string;
  limit?: number;
}

export interface RecallHit {
  uri: string;
  kind: string;
  title: string;
  snippet: string;
  score: number;
  byApp: string;
  locator: string;
  why: Record<string, unknown>;
}

export interface RecallResult {
  hits: RecallHit[];
  mode: string;
  vectorStatus: string;
}

export interface Health {
  service: string;
  version: string;
  modules: Record<string, boolean>;
  hoardLink: Record<string, unknown>;
}

const s = (v: unknown): string => (typeof v === 'string' ? v : v === null || v === undefined ? '' : String(v));

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(await responseReason(response, path), response.status);
  return (await response.json()) as T;
}

/** `vector_status` may be a word or an object with a reason; either way, one line to show. */
function statusText(v: unknown): string {
  if (typeof v === 'string') return v;
  const o = obj(v);
  return s(o.reason ?? o.status ?? o.state ?? '');
}

export function recallFrom(raw: unknown): RecallResult {
  const r = obj(raw);
  const hits = Array.isArray(r.hits) ? r.hits : Array.isArray(raw) ? (raw as unknown[]) : [];
  return {
    hits: hits.map((h) => {
      const o = obj(h);
      return {
        uri: s(o.uri),
        kind: s(o.kind),
        title: s(o.title) || s(o.uri),
        snippet: s(o.snippet),
        score: typeof o.score === 'number' ? o.score : 0,
        byApp: s(o.by_app),
        locator: s(o.locator),
        why: obj(o.why),
      };
    }),
    mode: s(r.mode),
    vectorStatus: statusText(r.vector_status),
  };
}

export async function recall(q: RecallQuery): Promise<RecallResult> {
  const body: Record<string, unknown> = { query: q.query, scope: q.scope, limit: q.limit ?? 30 };
  if (q.kinds.length) body.kinds = q.kinds;
  if (q.sourceApp.trim()) body.source_app = q.sourceApp.trim();
  if (q.asOf) body.as_of = q.asOf;
  return recallFrom(await postJson<unknown>('/api/store/recall', body));
}

export function healthFrom(raw: unknown): Health {
  const r = obj(raw);
  const modules: Record<string, boolean> = {};
  for (const [k, v] of Object.entries(obj(r.modules))) modules[k] = v === true;
  return { service: s(r.service), version: s(r.version), modules, hoardLink: obj(r.hoard_link) };
}

export async function loadHealth(signal?: AbortSignal): Promise<Health> {
  return healthFrom(await getJson<unknown>('/api/health', signal));
}

/** The app that wrote a `hoard://<app>/<kind>/<id>` URI. */
export function appOf(uri: string): string {
  const m = /^hoard:\/\/([^/]+)\//.exec(uri);
  return m ? m[1] : '';
}
