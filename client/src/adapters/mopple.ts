import { ApiError, getJson, responseReason } from './api';
import { obj } from './brain';

/**
 * Mopple's own endpoints: `/api/health` and the store's `/api/store/*`
 * (contract in docs/STORE.md). The Brain screen keeps its own adapter; the
 * refresh plan and vector coverage live in `refresh.ts`.
 */

export type Sphere = 'personal' | 'work' | 'freelance';
export type ScopeMode = 'all' | 'sphere' | 'project';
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
  scope: Scope | null;
  scopeMode?: ScopeMode;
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
  /** The item's dates (a passage's document's); empty when the answer has none (classic recall). */
  validFrom: string;
  recordedFrom: string;
  /** The scope of the item, when the store sends it. */
  scope: Scope | null;
}

export interface RecallResult {
  hits: RecallHit[];
  mode: string;
  vectorStatus: string;
  granularity: Granularity;
  /** True when the server answered the paged form (it then reports `total`). */
  paged: boolean;
  total: number | null;
  totalText: number | null;
  totalSimilar: number | null;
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

export async function postJson<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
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
        validFrom: s(o.valid_from),
        recordedFrom: s(o.recorded_from),
        scope: scopeFrom(o.scope),
      };
    }),
    mode: s(r.mode),
    vectorStatus: statusText(r.vector_status),
    granularity: r.granularity === 'passage' ? 'passage' : 'document',
    paged: total !== null,
    total,
    totalText: typeof r.total_text === 'number' ? r.total_text : null,
    totalSimilar: typeof r.total_similar === 'number' ? r.total_similar : null,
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
  const body: Record<string, unknown> = { query: q.query, ...requestScope(q), limit: q.limit ?? 30 };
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

/** A scope as the store writes it (`project`/`world` null when empty), or null when there is none. */
export function scopeFrom(raw: unknown): Scope | null {
  if (!raw || typeof raw !== 'object') return null;
  const o = obj(raw);
  const sphere = (['personal', 'work', 'freelance'] as Sphere[]).includes(o.sphere as Sphere) ? (o.sphere as Sphere) : 'personal';
  return { sphere, project: s(o.project) || null, world: s(o.world) || null };
}

const DEFAULT_SCOPE: Scope = { sphere: 'personal', project: null, world: null };

/** The query string of a scope (empty parts left out). */
function scopeParams(scope: Scope | null | undefined, params = new URLSearchParams()): URLSearchParams {
  if (!scope) return params;
  const sc = scope;
  params.set('sphere', sc.sphere);
  if (sc.project) params.set('project', sc.project);
  if (sc.world) params.set('world', sc.world);
  return params;
}

/** The address of an item's page in this app: `/item?uri=…` (+ locator and scope when given). */
export function itemHref(uri: string, scope?: Scope | null, locator?: string | null, revision?: string): string {
  const params = new URLSearchParams({ uri });
  if (locator) params.set('locator', locator);
  if (revision) params.set('revision', revision);
  scopeParams(scope, params);
  return `/item?${params.toString()}`;
}

/** The scope named in an item page's query string. */
export function scopeOfParams(params: URLSearchParams): Scope {
  const sphere = params.get('sphere');
  return {
    sphere: sphere === 'work' || sphere === 'freelance' ? sphere : 'personal',
    project: params.get('project') || null,
    world: params.get('world') || null,
  };
}

// ---- recent ------------------------------------------------------------------------------------------------------

export type GroupBy = 'day' | 'app' | 'kind' | 'none';
export type Change = 'new' | 'changed';

export interface RecentQuery {
  scope: Scope | null;
  scopeMode?: ScopeMode;
  /** A duration back from now (`7d`, `24h`) or an ISO date; empty for no lower bound. */
  since: string;
  apps: string[];
  kinds: string[];
  includeOperational: boolean;
  groupBy: GroupBy;
  limit: number;
  offset: number;
  /** Minutes east of UTC for the days (the browser's own by default). */
  tzOffsetMinutes?: number;
}

/** The short card of one item: what a link to it needs. */
export interface ItemCard {
  uri: string;
  title: string;
  kind: string;
  app: string;
  byApp: string;
  scope: Scope;
  validFrom: string;
  validTo: string;
  recordedFrom: string;
  createdAt: string;
  change: Change;
  group: string;
}

export interface RecentGroup {
  key: string;
  count: number;
}

export interface RecentResult {
  items: ItemCard[];
  total: number | null;
  hasMore: boolean;
  offset: number;
  groupBy: GroupBy;
  groups: RecentGroup[];
  facets: { app: Record<string, number>; kind: Record<string, number>; day: Record<string, number> };
  excludedKinds: string[];
  since: string;
}

export function cardFrom(raw: unknown): ItemCard {
  const o = obj(raw);
  return {
    uri: s(o.uri),
    title: s(o.title) || s(o.uri),
    kind: s(o.kind),
    app: s(o.app) || appOf(s(o.uri)),
    byApp: s(o.by_app),
    scope: scopeFrom(o.scope) ?? DEFAULT_SCOPE,
    validFrom: s(o.valid_from),
    validTo: s(o.valid_to),
    recordedFrom: s(o.recorded_from),
    createdAt: s(o.created_at),
    change: o.change === 'changed' ? 'changed' : 'new',
    group: s(o.group),
  };
}

const counts = (v: unknown): Record<string, number> =>
  Object.fromEntries(Object.entries(obj(v)).filter(([, n]) => typeof n === 'number')) as Record<string, number>;

export function recentFrom(raw: unknown): RecentResult {
  const r = obj(raw);
  const facets = obj(r.facets);
  const groupBy = (['day', 'app', 'kind', 'none'] as GroupBy[]).includes(r.group_by as GroupBy) ? (r.group_by as GroupBy) : 'day';
  return {
    items: (Array.isArray(r.items) ? r.items : []).map(cardFrom),
    total: typeof r.total === 'number' ? r.total : null,
    hasMore: r.has_more === true,
    offset: typeof r.offset === 'number' ? r.offset : 0,
    groupBy,
    groups: (Array.isArray(r.groups) ? r.groups : [])
      .map((g) => ({ key: s(obj(g).key), count: typeof obj(g).count === 'number' ? (obj(g).count as number) : 0 }))
      .filter((g) => g.key),
    facets: { app: counts(facets.app), kind: counts(facets.kind), day: counts(facets.day) },
    excludedKinds: words(r.excluded_kinds),
    since: s(r.since),
  };
}

function requestScope(q: { scope: Scope | null; scopeMode?: ScopeMode }) {
  return { ...(q.scope && { scope: q.scope }), ...(q.scopeMode && { scope_mode: q.scopeMode }) };
}

export function recentBody(q: RecentQuery): Record<string, unknown> {
  const body: Record<string, unknown> = {
    ...requestScope(q),
    limit: q.limit,
    offset: q.offset,
    group_by: q.groupBy,
    tz_offset_minutes: q.tzOffsetMinutes ?? -new Date().getTimezoneOffset(),
  };
  if (q.since) body.since = q.since;
  if (q.apps.length) body.source_app = q.apps.length === 1 ? q.apps[0] : q.apps;
  if (q.kinds.length) body.kinds = q.kinds;
  if (q.includeOperational) body.include_operational = true;
  return body;
}

/** `POST /api/store/recent`: what was recorded last, without a query. */
export async function loadRecent(q: RecentQuery): Promise<RecentResult> {
  return recentFrom(await postJson<unknown>('/api/store/recent', recentBody(q)));
}

// ---- the item page -----------------------------------------------------------------------------------------------

export interface Fragment {
  uri: string;
  ordinal: number;
  locator: string;
  text: string;
}

export interface ItemLink {
  uri: string;
  rel: string;
  title: string;
  kind: string;
  app: string;
  external: boolean;
}

export interface ItemPage {
  card: ItemCard;
  text: string;
  meta: Record<string, unknown>;
  source: unknown;
  revision: string;
  fragments: Fragment[];
  fragmentCount: number;
  outgoing: ItemLink[];
  incoming: ItemLink[];
  factCount: number;
  /** The URI came without a scope and the store showed it in the one scope where it lives (not the default one). */
  scopeInferred: boolean;
}

function linksFrom(v: unknown): ItemLink[] {
  return (Array.isArray(v) ? v : []).map((entry) => {
    const o = obj(entry);
    return { uri: s(o.uri), rel: s(o.rel), title: s(o.title) || s(o.uri), kind: s(o.kind), app: s(o.app), external: o.external === true };
  });
}

export function itemPageFrom(raw: unknown): ItemPage {
  const r = obj(raw);
  const item = obj(r.item);
  const links = obj(r.links);
  const fragments = (Array.isArray(r.chunks) ? r.chunks : []).map((c) => {
    const o = obj(c);
    return { uri: s(o.uri), ordinal: typeof o.ordinal === 'number' ? o.ordinal : 0, locator: s(o.locator), text: s(o.text) };
  });
  return {
    card: cardFrom(item),
    text: s(item.text),
    meta: obj(item.meta),
    source: item.source ?? null,
    revision: s(r.revision),
    fragments,
    fragmentCount: typeof r.chunk_count === 'number' ? r.chunk_count : fragments.length,
    outgoing: linksFrom(links.outgoing),
    incoming: linksFrom(links.incoming),
    factCount: typeof r.fact_count === 'number' ? r.fact_count : 0,
    scopeInferred: r.scope_inferred === true,
  };
}

/** `GET /api/store/item_page`: the item in that scope, or null when it is not visible there (404). */
export async function loadItemPage(uri: string, scope: Scope | null, signal?: AbortSignal, mode?: ScopeMode, locator?: string, asOf?: string): Promise<ItemPage | null> {
  const params = scopeParams(scope, new URLSearchParams({ uri }));
  if (mode) params.set('scope_mode', mode);
  if (locator) params.set('locator', locator);
  if (asOf) params.set('as_of', asOf);
  try {
    return itemPageFrom(await getJson<unknown>(`/api/store/item_page?${params.toString()}`, signal));
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return null;
    throw err;
  }
}

/** Where the app that owns a URI opens it, as the hub says (through `GET /api/store/open`). */
export interface OpenTarget {
  ok: boolean;
  url: string;
  app: string;
  appName: string;
  exact: boolean;
  state: string;
  reason: string;
}

export function openTargetFrom(raw: unknown): OpenTarget {
  const o = obj(raw);
  const url = s(o.url);
  return {
    ok: o.ok === true && /^https?:\/\//.test(url),
    url,
    app: s(o.app),
    appName: s(o.app_name),
    exact: o.exact === true,
    state: s(o.state),
    reason: s(o.reason),
  };
}

export async function resolveOpen(uri: string, locator?: string | null, signal?: AbortSignal): Promise<OpenTarget> {
  const params = new URLSearchParams({ uri });
  if (locator) params.set('locator', locator);
  return openTargetFrom(await getJson<unknown>(`/api/store/open?${params.toString()}`, signal));
}
