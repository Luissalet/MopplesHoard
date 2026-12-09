import { getJson } from './api';
import { obj } from './brain';
import { postJson } from './mopple';

/**
 * The periodic refresh of imported sources (`GET /api/refresh`,
 * `POST /api/refresh/run`, docs/REFRESH.md) and the vector coverage of the
 * store (`GET /api/store/vectors`, docs/STORE.md).
 */

export interface RefreshCounts {
  added: number | null;
  changed: number | null;
  removed: number | null;
}

export interface RefreshRun {
  started: string;
  finished: string;
  seconds: number | null;
  ok: boolean;
  skipped: boolean;
  stage: string;
  error: string;
  /** The importer's own status (`complete`, `partial`...), when it reported one. */
  status: string;
  counts: RefreshCounts;
}

export interface RefreshSource {
  name: string;
  source: string;
  everyHours: number;
  files: number;
  trees: number;
  prepare: boolean;
  due: boolean;
  lastOk: string;
  lastRun: RefreshRun | null;
}

export interface RefreshStatus {
  enabled: boolean;
  running: boolean;
  planFile: string;
  background: { status: string; wakes: number; lastWake: string; error: string } | null;
  problems: string[];
  sources: RefreshSource[];
}

export interface StartResult {
  started: boolean;
  reason: string;
}

export interface VectorTable {
  withText: number;
  byModel: Record<string, number>;
}

export interface VectorCoverage {
  items: VectorTable | null;
  chunks: VectorTable | null;
  filler: { status: string; embedded: number; model: string; dim: number | null; error: string } | null;
}

const s = (v: unknown): string => (typeof v === 'string' ? v : v === null || v === undefined ? '' : String(v));
const n = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

/** Added / changed / removed from an importer's report, under the names importers use. */
export function countsFrom(summary: Record<string, unknown>): RefreshCounts {
  const changes = obj(summary.changes);
  const pick = (...values: unknown[]) => values.map(n).find((v) => v !== null) ?? null;
  return {
    added: pick(changes.added, summary.added, summary.created),
    changed: pick(changes.changed, summary.changed, summary.updated),
    removed: pick(changes.removed, summary.removed, summary.deleted),
  };
}

function runFrom(raw: unknown): RefreshRun | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = obj(raw);
  const summary = obj(r.summary);
  return {
    started: s(r.started),
    finished: s(r.finished),
    seconds: n(r.seconds),
    ok: r.ok === true,
    skipped: r.skipped === true,
    stage: s(r.stage),
    error: s(r.error),
    status: s(summary.status),
    counts: countsFrom(summary),
  };
}

export function refreshFrom(raw: unknown): RefreshStatus {
  const r = obj(raw);
  const bg = r.background && typeof r.background === 'object' ? obj(r.background) : null;
  return {
    enabled: r.enabled === true,
    running: r.running === true,
    planFile: s(r.plan_file) || 'refresh-sources.json',
    background: bg
      ? { status: s(bg.status), wakes: n(bg.wakes) ?? 0, lastWake: s(bg.last_wake), error: s(bg.error) }
      : null,
    problems: Array.isArray(r.problems) ? r.problems.map(s) : [],
    sources: (Array.isArray(r.sources) ? r.sources : []).map((entry) => {
      const o = obj(entry);
      return {
        name: s(o.name),
        source: s(o.source),
        everyHours: n(o.every_hours) ?? 24,
        files: n(o.files) ?? 0,
        trees: n(o.trees) ?? 0,
        prepare: o.prepare === true,
        due: o.due === true,
        lastOk: s(o.last_ok),
        lastRun: runFrom(o.last_run),
      };
    }),
  };
}

export async function loadRefresh(signal?: AbortSignal): Promise<RefreshStatus> {
  return refreshFrom(await getJson<unknown>('/api/refresh', signal));
}

/** Start a forced refresh of one source in the background; the server answers at once. */
export async function runRefresh(name: string): Promise<StartResult> {
  const r = obj(await postJson<unknown>('/api/refresh/run', { only: [name], force: true }));
  return { started: r.started === true, reason: s(r.reason) };
}

function tableFrom(raw: unknown): VectorTable | null {
  if (!raw || typeof raw !== 'object') return null;
  const o = obj(raw);
  const byModel: Record<string, number> = {};
  for (const [k, v] of Object.entries(obj(o.by_model))) if (typeof v === 'number') byModel[k] = v;
  return { withText: n(o.with_text) ?? 0, byModel };
}

export function vectorsFrom(raw: unknown): VectorCoverage {
  const r = obj(raw);
  const coverage = obj(r.coverage);
  const f = r.filler && typeof r.filler === 'object' ? obj(r.filler) : null;
  return {
    items: tableFrom(coverage.items),
    chunks: tableFrom(coverage.chunks),
    filler: f ? { status: s(f.status), embedded: n(f.embedded) ?? 0, model: s(f.model), dim: n(f.dim), error: s(f.error) } : null,
  };
}

export async function loadVectors(signal?: AbortSignal): Promise<VectorCoverage> {
  return vectorsFrom(await getJson<unknown>('/api/store/vectors', signal));
}

const HOUR = 3_600_000;
/** A failed source is retried after this long (docs/REFRESH.md). */
const RETRY_MS = 30 * 60_000;

/**
 * When the background refresher will next run a source, in epoch ms; `0`
 * means it is due now (the next wake, every few minutes, picks it up).
 * Mirrors `is_due` in migrate/refresh.py: `every_hours` after the last run
 * finished, or 30 minutes after a failed one if that is sooner.
 */
export function nextRunAt(source: RefreshSource, parse: (stamp: string) => number): number {
  if (source.due) return 0;
  const run = source.lastRun;
  const last = run?.finished ? parse(run.finished) : 0;
  if (!last) return 0;
  const wait = run && !run.ok ? Math.min(source.everyHours * HOUR, RETRY_MS) : source.everyHours * HOUR;
  return last + wait;
}
