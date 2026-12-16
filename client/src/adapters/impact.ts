import { getJson } from './api';
import { postJson, type Scope } from './mopple';

/** The works made from a source and what each one needs (`/api/store/impact`, docs/STORE.md «Impact»). */
export type WorkState = 'update' | 'after' | 'check' | 'unknown' | 'current' | 'replaced';

export interface ImpactWork {
  uri: string;
  title: string;
  kind: string;
  app: string;
  in_memory: boolean;
  scope: Scope;
  state: WorkState;
  depth: number;
  relation: string;
  via: { uri: string; title: string };
  used_revision: string | null;
  source_revision: string | null;
  revision: string | null;
  locator: string | null;
  made_at: string | null;
  replaced_by: { uri: string; revision: string } | null;
  memory_url: string | null;
  open_url: string | null;
  open_exact: boolean | null;
}

export interface ImpactProject {
  sphere: Scope['sphere'];
  project: string | null;
  name: string | null;
  app: string | null;
  pending: number;
  works: ImpactWork[];
}

export interface ImpactSource {
  uri: string;
  title: string;
  kind: string;
  app: string;
  in_memory: boolean;
  revision: string | null;
  current_revision: string | null;
  changed_at: string | null;
  state: 'current' | 'replaced';
  replaced_by: { uri: string; revision: string } | null;
  versions: { revision: string; state: 'current' | 'replaced'; first_seen: string | null; works: number }[];
}

export interface Impact {
  source: ImpactSource;
  assume_changed: boolean;
  summary: Record<WorkState | 'works' | 'pending', number>;
  projects: ImpactProject[];
  truncated: boolean;
}

export interface Candidate {
  uri: string;
  title: string;
  kind: string;
  app: string;
  scope: Scope;
}

export interface Candidates {
  query: string;
  candidates: Candidate[];
}

export interface StaleSource {
  uri: string;
  title: string;
  kind: string;
  app: string;
  changed_at: string | null;
  works: number;
  sure: number;
}

export function loadImpact(uri: string, options: { revision?: string; changed?: boolean }, signal?: AbortSignal) {
  return postJson<Impact | Candidates>('/api/store/impact', {
    uri, revision: options.revision || null, assume_changed: !!options.changed,
  }, signal);
}

export function loadStale(signal?: AbortSignal) {
  return getJson<{ sources: StaleSource[] }>('/api/store/impact/stale', signal);
}

export function markUpdated(work: string, source: string) {
  return postJson('/api/store/impact/updated', { work_uri: work, source_uri: source });
}
