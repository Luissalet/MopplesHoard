import { ApiError, getJson, responseReason } from './api';
import { obj } from './brain';

/**
 * Mopple's own endpoints: `/api/health` and the store's `/api/store/*`
 * (contract in docs/STORE.md). The Brain screen keeps its own adapter; the
 * refresh plan and vector coverage live in `refresh.ts`.
 */

export type Sphere = 'personal' | 'work' | 'freelance';
export type Granularity = 'document' | 'passage';
export type Match = 'any' | 'all' | 'text';
export type Order = 'relevance' | 'recent';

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
  /** `passage` ranks fragments instead of documents. */
  granularity?: Granularity;
  /** Passages of one document at most (passage mode only). */
  perDocument?: number;
  /** Any of these three asks for the paged answer (`total`, `has_more`). */
  match?: Match;
  order?: Order;
  offset?: number;
}

/** Another document that holds the same passage (passage mode). */
export interface AlsoIn {
  uri: string;
  title: string;
  chunkUri: string;
  locator: string;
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
  /** The fragment cited, in passage mode; empty for an item without fragments. */
  chunkUri: string;
  alsoIn: AlsoIn[];
}

export interface RecallResult {
  hits: RecallHit[];
  mode: string;
  vectorStatus: string;
  granularity: Granularity;
  /** True when the server answered the paged form (it then reports `total`). */
  paged: boolean;
  total: number | null;
  hasMore: boolean;
  offset: number;
}

export interface Health {
  service: string;
  version: string;
  modules: Record<string, boolean>;
  hoardLink: Record<string, unknown>;
}

const s = (v: unknown): string => (typeof v === 'string' ? v : v === null || v === undefined ? '' : String(v));

export async function postJson<T>(path: string, body: unknown): Promise<T> {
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

function alsoInFrom(v: unknown): AlsoIn[] {
  if (!Array.isArray(v)) return [];
  return v
    .map((entry) => {
      const o = obj(entry);
      return { uri: s(o.uri), title: s(o.title) || s(o.uri), chunkUri: s(o.chunk_uri), locator: s(o.locator) };
    })
    .filter((entry) => entry.uri);
}

export function recallFrom(raw: unknown): RecallResult {
  const r = obj(raw);
  const hits = Array.isArray(r.hits) ? r.hits : Array.isArray(raw) ? (raw as unknown[]) : [];
  const total = typeof r.total === 'number' ? r.total : null;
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
        chunkUri: s(o.chunk_uri),
        alsoIn: alsoInFrom(o.also_in),
      };
    }),
    mode: s(r.mode),
    vectorStatus: statusText(r.vector_status),
    granularity: r.granularity === 'passage' ? 'passage' : 'document',
    paged: total !== null,
    total,
    hasMore: r.has_more === true,
    offset: typeof r.offset === 'number' ? r.offset : 0,
  };
}

export function recallBody(q: RecallQuery): Record<string, unknown> {
  const body: Record<string, unknown> = { query: q.query, scope: q.scope, limit: q.limit ?? 30 };
  if (q.kinds.length) body.kinds = q.kinds;
  if (q.sourceApp.trim()) body.source_app = q.sourceApp.trim();
  if (q.asOf) body.as_of = q.asOf;
  if (q.granularity === 'passage') {
    body.granularity = 'passage';
    if (q.perDocument) body.per_document = q.perDocument;
  }
  if (q.match) body.match = q.match;
  if (q.order) body.order = q.order;
  if (q.offset !== undefined) body.offset = q.offset;
  return body;
}

export async function recall(q: RecallQuery): Promise<RecallResult> {
  return recallFrom(await postJson<unknown>('/api/store/recall', recallBody(q)));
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
