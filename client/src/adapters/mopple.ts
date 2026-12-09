import { ApiError, getJson, responseReason } from './api';
import { obj } from './brain';

/**
 * Mopple's own endpoints: `/api/health` and the store's `/api/store/*`
 * (contract in docs/STORE.md). The Brain screen keeps its own adapter; the
 * refresh plan and vector coverage live in `refresh.ts`.
 */

export type Sphere = 'personal' | 'work' | 'freelance';
export type Granularity = 'document' | 'passage';
export type Match = 'any' | 'all' | 'text' | 'phrase' | 'substring';
export type Order = 'relevance' | 'recent';
/** The date `order: "recent"` sorts by: when it holds (valid time) or when the store recorded it. */
export type OrderBy = 'valid_from' | 'recorded_from';
/** A metadata filter value, compared with its JSON type. */
export type MetaValue = string | number | boolean;

/** The matches where `prefix` applies, and those where `with_title` does (docs/STORE.md). */
export const PREFIX_MATCHES: Match[] = ['all', 'text', 'phrase'];
export const WITH_TITLE_MATCHES: Match[] = ['all', 'phrase', 'substring'];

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
  /** Each word also matches the start of a longer word (`all`, `text`, `phrase` only). */
  prefix?: boolean;
  /** A document's title counts as part of each fragment (`all`, `phrase`, `substring` only). */
  withTitle?: boolean;
  /** Equality on top-level keys of the item's metadata; a list means any of its values. */
  meta?: Record<string, MetaValue | MetaValue[]>;
  /** Only fragments whose locator starts with one of these. */
  locatorPrefix?: string[];
  /** Fragments whose locator starts with one of these are left out. */
  locatorPrefixNot?: string[];
  /** With `order: "recent"` only. */
  orderBy?: OrderBy;
}

/** The words the store looked for, and the ones it left out. */
export interface Terms {
  used: string[];
  dropped: string[];
  tooShort: string[];
  prefixed: string[];
}

/** One periodic import of an app's data (from the refresh state). */
export interface ImportRun {
  importer: string;
  lastOk: string;
  finished: string;
  ok: boolean | null;
}

/** How fresh the store's copy of one app is. */
export interface AppFreshness {
  app: string;
  lastRecorded: string;
  imports: ImportRun[];
}

/** The trigram index behind `match: "substring"`. */
export interface SubstringIndex {
  state: 'absent' | 'building' | 'ready' | 'failed' | 'unknown';
  rowsDone: number;
  rowsTotal: number;
  seconds: number | null;
}

/** The store answered 503: the substring index is not ready yet. */
export class SubstringIndexNotReady extends Error {
  constructor(
    readonly index: SubstringIndex,
    readonly retryAfter: number,
  ) {
    super(`The substring index is ${index.state}`);
    this.name = 'SubstringIndexNotReady';
  }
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
  /** Paged answers only; null otherwise. */
  terms: Terms | null;
  /** Per app of the hits on the page (or of `source_app`), sorted by app. */
  freshness: AppFreshness[];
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
    terms: termsFrom(r.terms),
    freshness: freshnessFrom(r.freshness),
  };
}

const words = (v: unknown): string[] => (Array.isArray(v) ? v.map(s).filter(Boolean) : []);

export function termsFrom(raw: unknown): Terms | null {
  if (!raw || typeof raw !== 'object') return null;
  const o = obj(raw);
  return { used: words(o.used), dropped: words(o.dropped), tooShort: words(o.too_short), prefixed: words(o.prefixed) };
}

export function freshnessFrom(raw: unknown): AppFreshness[] {
  return Object.entries(obj(raw))
    .map(([app, value]) => {
      const o = obj(value);
      const imports = (Array.isArray(o.imports) ? o.imports : []).map((entry) => {
        const run = obj(entry);
        return { importer: s(run.importer), lastOk: s(run.last_ok), finished: s(run.finished), ok: typeof run.ok === 'boolean' ? run.ok : null };
      });
      return { app, lastRecorded: s(o.last_recorded), imports };
    })
    .sort((a, b) => a.app.localeCompare(b.app));
}

export function substringIndexFrom(raw: unknown): SubstringIndex {
  const o = obj(raw);
  const state = ['absent', 'building', 'ready', 'failed'].includes(s(o.state)) ? (s(o.state) as SubstringIndex['state']) : 'unknown';
  const n = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : 0);
  return { state, rowsDone: n(o.rows_done), rowsTotal: n(o.rows_total), seconds: typeof o.seconds === 'number' ? o.seconds : null };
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
  // The options the store refuses outside their matches are only sent where they apply.
  const match = q.match ?? 'any';
  if (q.prefix && PREFIX_MATCHES.includes(match)) body.prefix = true;
  if (q.withTitle && WITH_TITLE_MATCHES.includes(match)) body.with_title = true;
  if (q.order === 'recent' && q.orderBy) body.order_by = q.orderBy;
  if (q.meta && Object.keys(q.meta).length) body.meta = q.meta;
  if (q.locatorPrefix?.length) body.locator_prefix = q.locatorPrefix;
  if (q.locatorPrefixNot?.length) body.locator_prefix_not = q.locatorPrefixNot;
  return body;
}

export async function recall(q: RecallQuery): Promise<RecallResult> {
  const path = '/api/store/recall';
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(recallBody(q)),
  });
  if (response.status === 503) {
    let detail: Record<string, unknown> = {};
    try {
      detail = obj(obj(await response.clone().json()).detail);
    } catch {
      /* not JSON */
    }
    if (detail.substring_index) {
      const retry = Number(response.headers.get('Retry-After'));
      throw new SubstringIndexNotReady(substringIndexFrom(detail.substring_index), Number.isFinite(retry) && retry > 0 ? retry : 5);
    }
  }
  if (!response.ok) throw new ApiError(await responseReason(response, path), response.status);
  return recallFrom(await response.json());
}

/** `GET /api/store/substring_index`: how far the trigram index is. */
export async function loadSubstringIndex(signal?: AbortSignal): Promise<SubstringIndex> {
  return substringIndexFrom(await getJson<unknown>('/api/store/substring_index', signal));
}

/** `POST /api/store/substring_index`: start (or go on with) the build without a search. */
export async function buildSubstringIndex(): Promise<SubstringIndex> {
  return substringIndexFrom(await postJson<unknown>('/api/store/substring_index', {}));
}

/**
 * `"type=a; year=2021|2022"` as a metadata filter. Values are compared with
 * their JSON type: `2021` is a number, `true`/`false` booleans, and a value
 * in double quotes stays a string (`"2021"`). Returns the filter or the
 * first entry it could not read.
 */
export function parseMetaFilter(text: string): { meta: Record<string, MetaValue | MetaValue[]> } | { error: string } {
  const meta: Record<string, MetaValue | MetaValue[]> = {};
  for (const raw of text.split(';')) {
    const entry = raw.trim();
    if (!entry) continue;
    const at = entry.indexOf('=');
    const key = at > 0 ? entry.slice(0, at).trim() : '';
    if (!key || !/^[\p{L}\p{N} _.:-]{1,64}$/u.test(key)) return { error: entry };
    const values = entry
      .slice(at + 1)
      .split('|')
      .map((v) => v.trim())
      .filter(Boolean)
      .map(metaValue);
    if (!values.length) return { error: entry };
    meta[key] = values.length === 1 ? values[0] : values;
  }
  return { meta };
}

function metaValue(v: string): MetaValue {
  if (v.length >= 2 && v.startsWith('"') && v.endsWith('"')) return v.slice(1, -1);
  if (v === 'true') return true;
  if (v === 'false') return false;
  if (/^-?\d+(\.\d+)?$/.test(v)) return Number(v);
  return v;
}

/** `"layer:, a#"` as a list of locator prefixes. */
export function parsePrefixes(text: string): string[] {
  return text
    .split(',')
    .map((v) => v.trim())
    .filter(Boolean);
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
