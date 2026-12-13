import { ApiError, getJson, responseReason } from './api';

/** The skill bank's endpoints, `/api/skillbank/*`. Shapes are the server's own. */

export type SkillState = 'candidate' | 'shelved' | 'retired';
export type Outcome = 'used' | 'helpful' | 'unhelpful';

export interface Why {
  signals: Record<string, number>;
  matched_tags: string[];
  matched_terms: string[];
  coverage: number;
  agreement: number;
}

export interface SkillSummary {
  slug: string;
  name: string;
  description: string;
  category: string;
  tags: string[];
  auto_tags: string[];
  state: SkillState;
  source: string;
  source_label: string;
  origin_url: string;
  license: string;
  reuse: 'free' | 'reference' | 'check';
  quality: number;
  flags: string[];
  trust: number;
  served: number;
  uses: number;
  helpful: number;
  unhelpful: number;
  duplicate_of: string | null;
  score?: number;
  why?: Why;
}

export interface Skill extends SkillSummary {
  body: string;
  files: { path: string; bytes: number }[];
  triggers: string[];
  copies: string[];
  version: string;
  review: { model: string; procedure: boolean; quality: number; reason: string } | null;
}

export interface TagCount {
  tag: string;
  facet: string;
  label: string;
  count: number;
}

export interface Source {
  id: string;
  kind: 'folder' | 'github';
  location: string;
  label: string;
  license: string;
  default_state: string;
  watch: boolean;
  revision: string;
  last_scan: string | null;
  last_result: Record<string, unknown>;
  skills: number;
}

export interface Suggested {
  kind: 'folder' | 'github';
  location: string;
  label: string;
  license?: string;
  state?: 'candidate' | 'shelved';
}

export interface Gap {
  need: string;
  app: string;
  hits: number;
  best_slug: string;
  last_at: string;
}

export interface Stats {
  skills: number;
  shelved: number;
  candidates: number;
  copies: number;
  flagged: number;
  sources: number;
  apps: number;
  tags: number;
  open_gaps: number;
  unread_candidates: number;
  recommendations: number;
  feedback: number;
  meaning_search: boolean;
  categories: Record<string, number>;
  settings: { rescan_hours: number; discovery_feed: boolean; discovery_batch: number };
}

export interface Filters {
  q: string;
  tags: string[];
  category: string;
  state: string;
  source: string;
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

const BASE = '/api/skillbank';

export function browse(filters: Filters, signal?: AbortSignal): Promise<{ total: number; items: SkillSummary[] }> {
  const params = new URLSearchParams({ limit: '100' });
  if (filters.q.trim()) params.set('q', filters.q.trim());
  for (const tag of filters.tags) params.append('tags', tag);
  if (filters.category) params.set('category', filters.category);
  if (filters.state) params.set('state', filters.state);
  if (filters.source) params.set('source', filters.source);
  return getJson(`${BASE}/skills?${params}`, signal);
}

export const recommend = (need: string) =>
  send<{ items: SkillSummary[]; served: boolean; meaning: string }>('POST', `${BASE}/recommend`, { need, limit: 8 });
export const loadSkill = (slug: string, signal?: AbortSignal) => getJson<Skill>(`${BASE}/skills/${encodeURIComponent(slug)}`, signal);
export const loadFile = (slug: string, path: string) =>
  getJson<{ path: string; text: string }>(`${BASE}/skills/${encodeURIComponent(slug)}/file?path=${encodeURIComponent(path)}`);
export const feedback = (slug: string, outcome: Outcome, need: string) =>
  send<Skill>('POST', `${BASE}/skills/${encodeURIComponent(slug)}/feedback`, { outcome, need });
export const curate = (slug: string, change: { state?: SkillState; add_tags?: string[]; remove_tags?: string[] }) =>
  send<Skill>('PATCH', `${BASE}/skills/${encodeURIComponent(slug)}`, change);
export const loadTags = (lang: string, signal?: AbortSignal) =>
  getJson<{ facets: Record<string, string>; tags: TagCount[] }>(`${BASE}/tags?lang=${lang}`, signal);
export const loadStats = (signal?: AbortSignal) => getJson<Stats>(`${BASE}/stats`, signal);
export const loadSources = (signal?: AbortSignal) => getJson<{ sources: Source[]; suggested: Suggested[] }>(`${BASE}/sources`, signal);
export const addSource = (source: Suggested) => send<{ source: Source; scan: { added: number; updated: number } }>('POST', `${BASE}/sources`, source);
export const scanSource = (id: string) => send<{ added: number; updated: number; ok: boolean }>('POST', `${BASE}/sources/${encodeURIComponent(id)}/scan`);
export const removeSource = (id: string) => send<{ retired: number }>('DELETE', `${BASE}/sources/${encodeURIComponent(id)}`);
export const grow = () => send<Record<string, unknown>>('POST', `${BASE}/grow`);
export const saveSettings = (change: Partial<Stats['settings']>) => send<Stats['settings']>('PUT', `${BASE}/settings`, change);
export const loadGaps = (signal?: AbortSignal) => getJson<{ gaps: Gap[] }>(`${BASE}/gaps`, signal);
export const closeGap = (need: string) => send<{ closed: boolean }>('POST', `${BASE}/gaps/close`, { need });
export const reviewCandidates = (limit = 25) =>
  send<{ read: number; shelved: string[]; kept: number; failed: number; stopped: string; left: number }>('POST', `${BASE}/review?limit=${limit}`);

export interface FamilyApp { id: string; name: string; purpose: string; carries: number; seen_at: string }
export interface AppSkill extends SkillSummary { unknown?: boolean; assignable?: boolean; exportable?: boolean }
export interface AppView { id: string; name: string; purpose: string; carries: AppSkill[]; suggested: AppSkill[] }

export const loadApps = (signal?: AbortSignal) => getJson<{ apps: FamilyApp[] }>(`${BASE}/apps`, signal);
export const syncApps = () => send<{ apps: number; with_skills: number; stopped: string }>('POST', `${BASE}/apps/sync`);
export const loadApp = (id: string, signal?: AbortSignal) => getJson<AppView>(`${BASE}/apps/${encodeURIComponent(id)}`, signal);
export const assignSkill = (app: string, slug: string, on: boolean, exportFirst = false) =>
  send<AppView>('POST', `${BASE}/apps/${encodeURIComponent(app)}/assign`, { slug, on, export: exportFirst });

/** Skill drafts written from a saved source (book, notes, video digest, article, podcast). */
export interface DraftSource { uri: string; title?: string; kind?: string; app?: string; origin_app?: string; snippet?: string }
export interface DraftSummary {
  id: string;
  name: string;
  description: string;
  state: 'draft' | 'published' | 'discarded';
  source: { kind: 'item' | 'path'; ref: string; title: string; app: string; item_kind: string };
  slug?: string;
  model: string | null;
  warnings: string[];
  updated_at: number;
}
export interface Draft extends DraftSummary {
  body: string;
  tags: string[];
  focus: string;
  read: { passages: number; of: number; chars: number; total: number };
  history: { at: number; name: string; body: string }[];
  linked?: boolean;
}

export const draftSources = (q: string, signal?: AbortSignal) =>
  getJson<{ sources: DraftSource[] }>(`${BASE}/draft-sources?${new URLSearchParams({ q, limit: '20' })}`, signal);
export const loadDrafts = (signal?: AbortSignal) => getJson<{ drafts: DraftSummary[] }>(`${BASE}/drafts`, signal);
export const loadDraft = (id: string, signal?: AbortSignal) => getJson<Draft>(`${BASE}/drafts/${encodeURIComponent(id)}`, signal);
export const createDraft = (from: { uri?: string; path?: string; focus?: string }) => send<Draft>('POST', `${BASE}/drafts`, from);
export const editDraft = (id: string, change: { name?: string; description?: string; body?: string; tags?: string[] }) =>
  send<Draft>('PATCH', `${BASE}/drafts/${encodeURIComponent(id)}`, change);
export const checkDraft = (id: string) => getJson<{ stale: boolean | null; error?: string }>(`${BASE}/drafts/${encodeURIComponent(id)}/check`);
export const regenerateDraft = (id: string, focus?: string) =>
  send<Draft>('POST', `${BASE}/drafts/${encodeURIComponent(id)}/regenerate`, { focus: focus ?? null });
export const publishDraft = (id: string) => send<{ draft: Draft; skill: Skill }>('POST', `${BASE}/drafts/${encodeURIComponent(id)}/publish`, {});
export const discardDraft = (id: string) => send<Draft>('DELETE', `${BASE}/drafts/${encodeURIComponent(id)}`);
