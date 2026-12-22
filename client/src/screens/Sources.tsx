import { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle2, RefreshCw, XCircle } from 'lucide-react';
import { Button, Dialog, EmptyState, Skeleton } from '../components';
import { loadHealth, type Health } from '../adapters/mopple';
import {
  loadRefresh,
  loadVectors,
  nextRunAt,
  runRefresh,
  type RefreshRun,
  type RefreshSource,
  type RefreshStatus,
  type VectorCoverage,
  type VectorTable,
} from '../adapters/refresh';
import { parseStamp, relativeTime } from '../lib/time';
import { locale, t, tn } from '../i18n';
import './sources.css';

const MODULE_LABELS: Record<string, string> = {
  store: 'Store',
  brain: 'Brain',
  embed: 'Embeddings',
  tools: 'Agent tools',
  catalog: 'Source catalog',
  skillbank: 'Skill bank',
  ontology: 'Ontology',
};

/** The filler's `status` (the last `embed_missing` answer) in words. */
const FILLER_STATUS: Record<string, string> = {
  available: 'filling',
  complete: 'up to date',
  embedding_unavailable: 'waiting for the model',
  unavailable: 'waiting for the model',
  idle: 'idle',
  error: 'error',
};

/** How often the panel looks again while a refresh is running. */
export const POLL_MS = 2000;

function show(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

const reason = (err: unknown) => (err instanceof Error ? err.message : String(err));

function absolute(ms: number): string {
  return ms ? new Date(ms).toLocaleString(locale(), { dateStyle: 'medium', timeStyle: 'short' }) : '';
}

/** "4.2 s", "3 min 5 s". */
export function durationText(seconds: number | null): string {
  if (seconds === null) return '—';
  if (seconds < 60) return `${seconds.toLocaleString(locale(), { maximumFractionDigits: 1 })} s`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds % 60);
  return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
}

type Tone = 'ok' | 'failed' | 'skipped' | 'never' | 'running';

function resultOf(run: RefreshRun | null): { tone: Tone; label: string } {
  if (!run) return { tone: 'never', label: t('Never run') };
  if (run.skipped) return { tone: 'skipped', label: t('Skipped') };
  if (!run.ok) return { tone: 'failed', label: run.status && run.status !== 'complete' ? t(run.status) : t('Failed') };
  return { tone: 'ok', label: run.status ? t(run.status) : t('complete') };
}

function Counts({ run }: { run: RefreshRun | null }) {
  const c = run?.counts;
  if (!c || (c.added === null && c.changed === null && c.removed === null)) return <span className="fs-muted">—</span>;
  const part = (value: number | null, sign: string, label: string, tone: string) => (
    <span className="mp-counts__n" data-tone={tone} title={label} aria-label={`${label}: ${value ?? '—'}`}>
      {sign}
      {value ?? '—'}
    </span>
  );
  return (
    <span className="mp-counts" data-testid="refresh-counts">
      {part(c.added, '+', t('added'), 'added')}
      {part(c.changed, '~', t('changed'), 'changed')}
      {part(c.removed, '−', t('removed'), 'removed')}
    </span>
  );
}

function Coverage({ label, table, model }: { label: string; table: VectorTable | null; model: string }) {
  if (!table) return null;
  const done = model ? table.byModel[model] ?? 0 : 0;
  const pct = table.withText ? Math.min(100, Math.round((done / table.withText) * 100)) : 0;
  const others = Object.entries(table.byModel).filter(([k]) => k !== model);
  return (
    <div className="mp-cov" data-testid={`vectors-${label === 'Items' ? 'items' : 'chunks'}`}>
      <div className="mp-cov__head">
        <strong>{t(label)}</strong>
        <span className="mp-cov__n">
          {t('{done} of {total} with a vector', { done: done.toLocaleString(locale()), total: table.withText.toLocaleString(locale()) })}
        </span>
      </div>
      <div
        className="mp-cov__bar"
        role="progressbar"
        aria-label={t('{label} with a vector', { label: t(label) })}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
      >
        <span style={{ width: `${pct}%` }} />
      </div>
      {others.length > 0 && (
        <p className="fs-muted">
          {t('Other models')}: {others.map(([k, v]) => `${k} (${v.toLocaleString(locale())})`).join(', ')}
        </p>
      )}
    </div>
  );
}

function VectorsCard({ vectors, error }: { vectors: VectorCoverage | null; error: string }) {
  if (error) return <p className="fs-notice" role="alert" data-testid="vectors-error">{t('Vector coverage is not available: {reason}', { reason: error })}</p>;
  if (!vectors) return <Skeleton label={t('Loading vector coverage')} height="96px" radius="panel" />;
  const filler = vectors.filler;
  const counted = (tbl: VectorTable | null) => Object.entries(tbl?.byModel ?? {});
  const largest = [...counted(vectors.items), ...counted(vectors.chunks)].sort((a, b) => b[1] - a[1])[0]?.[0] ?? '';
  const model = filler?.model ? `${filler.model}:${filler.dim ?? ''}` : largest;
  return (
    <div className="mp-vectors hoard-card" data-testid="vectors">
      <div className="mp-vectors__head">
        <span className="fs-muted">{t('Model')}</span>
        <code data-testid="vectors-model">{model || t('none yet')}</code>
      </div>
      <Coverage label="Items" table={vectors.items} model={model} />
      <Coverage label="Fragments" table={vectors.chunks} model={model} />
      <p className="mp-vectors__filler fs-muted" data-testid="vectors-filler">
        {filler
          ? t('Background filler: {status} · {n} embedded since start', { status: t(FILLER_STATUS[filler.status] ?? (filler.status || 'idle')), n: filler.embedded.toLocaleString(locale()) })
          : t('Background filler: off in this instance')}
        {filler?.error && ` · ${filler.error}`}
      </p>
    </div>
  );
}

interface Pending {
  name: string;
  /** `started` of the run on screen when the button was pressed; a new one means it ran. */
  before: string;
  phase: 'starting' | 'running';
  polls: number;
}

function RefreshPanel() {
  const [status, setStatus] = useState<RefreshStatus | null>(null);
  const [error, setError] = useState('');
  const [confirm, setConfirm] = useState<RefreshSource | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [notice, setNotice] = useState<{ tone: 'ok' | 'warning'; text: string } | null>(null);
  const pendingRef = useRef<Pending | null>(null);
  pendingRef.current = pending;

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const next = await loadRefresh(signal);
      setStatus(next);
      setError('');
      const p = pendingRef.current;
      if (p) {
        const source = next.sources.find((s) => s.name === p.name);
        const ran = (source?.lastRun?.started ?? '') !== p.before;
        if ((!next.running && ran) || (!next.running && p.polls >= 3)) {
          setPending(null);
          const result = resultOf(source?.lastRun ?? null);
          setNotice({
            tone: result.tone === 'ok' ? 'ok' : 'warning',
            text: t('{name}: {result}', { name: p.name, result: result.label }),
          });
        } else {
          setPending({ ...p, phase: next.running ? 'running' : p.phase, polls: p.polls + 1 });
        }
      }
    } catch (err) {
      if (!signal?.aborted) setError(reason(err));
    }
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const live = Boolean(pending) || Boolean(status?.running);
  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(timer);
  }, [live, load]);

  async function start(source: RefreshSource) {
    setConfirm(null);
    setNotice(null);
    const p: Pending = { name: source.name, before: source.lastRun?.started ?? '', phase: 'starting', polls: 0 };
    setPending(p);
    try {
      const answer = await runRefresh(source.name);
      if (!answer.started) {
        setPending(null);
        setNotice({ tone: 'warning', text: answer.reason || t('The refresh did not start.') });
        return;
      }
      void load();
    } catch (err) {
      setPending(null);
      setNotice({ tone: 'warning', text: t('The refresh did not start: {reason}', { reason: reason(err) }) });
    }
  }

  if (error && !status) {
    return (
      <EmptyState
        tone="error"
        headingLevel={3}
        title={t('The refresh state could not be read')}
        body={error}
        primaryAction={{ label: t('Try again'), onClick: () => void load() }}
      />
    );
  }
  if (!status) return <Skeleton label={t('Loading the refresh plan')} height="40px" count={3} />;

  const bg = status.background;
  return (
    <div className="mp-refresh" data-testid="refresh">
      <p className="fs-muted" data-testid="refresh-background">
        {bg
          ? t('Background refresher: {status} · last wake {when}', {
              status: t(bg.status),
              when: bg.lastWake ? relativeTime(bg.lastWake) : t('not yet'),
            })
          : t('Background refresher: off in this instance')}
        {status.running && ` · ${t('a refresh is running')}`}
      </p>
      {notice && (
        <p className="fs-notice" data-tone={notice.tone === 'warning' ? 'warning' : undefined} role="status" data-testid="refresh-notice">
          {notice.text}
        </p>
      )}
      {status.problems.length > 0 && (
        <div className="fs-notice" data-tone="warning" data-testid="refresh-problems">
          <strong>{t('Entries left out of the plan')}</strong>
          <ul>
            {status.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      )}
      {!status.enabled ? (
        <EmptyState
          headingLevel={3}
          title={t('No refresh plan')}
          body={t('This instance has no {file} in its data folder, so nothing is refreshed.', { file: status.planFile })}
        />
      ) : status.sources.length === 0 ? (
        <EmptyState headingLevel={3} title={t('No sources in the plan')} body={t('The plan file lists no valid source.')} />
      ) : (
        <div className="mp-tablewrap">
          <table className="mp-table" data-testid="refresh-table">
            <caption className="mp-sr">{t('Imported sources and their last refresh')}</caption>
            <thead>
              <tr>
                <th scope="col">{t('Source')}</th>
                <th scope="col">{t('Last run')}</th>
                <th scope="col">{t('Result')}</th>
                <th scope="col">{t('Duration')}</th>
                <th scope="col">{t('Added / changed / removed')}</th>
                <th scope="col">{t('Next run')}</th>
                <th scope="col"><span className="mp-sr">{t('Actions')}</span></th>
              </tr>
            </thead>
            <tbody>
              {status.sources.map((source) => {
                const run = source.lastRun;
                const mine = pending?.name === source.name;
                const result = mine ? { tone: 'running' as Tone, label: pending?.phase === 'starting' ? t('Starting…') : t('Running…') } : resultOf(run);
                const last = run?.finished || run?.started || '';
                const next = nextRunAt(source, parseStamp);
                return (
                  <tr key={source.name} data-testid={`refresh-row-${source.name}`}>
                    <th scope="row" data-label={t('Source')}>
                      <span className="mp-table__cell">
                        <span className="mp-table__name">{source.name}</span>
                        <span className="fs-muted mp-table__sub">
                          {source.source !== source.name && `${source.source} · `}
                          {tn(source.everyHours, 'every {n} hour', 'every {n} hours')}
                        </span>
                      </span>
                    </th>
                    <td data-label={t('Last run')}>
                      {last ? <time dateTime={last} title={absolute(parseStamp(last))}>{relativeTime(last)}</time> : <span className="fs-muted">—</span>}
                    </td>
                    <td data-label={t('Result')}>
                      <span className="mp-table__cell">
                      <span className="mp-state" data-tone={result.tone} data-testid="refresh-result" aria-live={mine ? 'polite' : undefined}>
                        {result.label}
                      </span>
                      {!mine && run && !run.ok && (run.error || run.stage) && (
                        <span className="mp-table__error fs-muted" title={run.error}>
                          {run.stage && t('at {stage}', { stage: t(run.stage) })}
                          {run.error && `${run.stage ? ': ' : ''}${run.error}`}
                        </span>
                      )}
                      </span>
                    </td>
                    <td data-label={t('Duration')}>{durationText(run?.seconds ?? null)}</td>
                    <td data-label={t('Added / changed / removed')}><Counts run={run} /></td>
                    <td data-label={t('Next run')}>
                      {next === 0 ? (
                        <span>{t('Due now')}</span>
                      ) : (
                        <time dateTime={new Date(next).toISOString()} title={absolute(next)}>{relativeTime(next / 1000)}</time>
                      )}
                    </td>
                    <td className="mp-table__action">
                      <Button
                        size="sm"
                        icon={RefreshCw}
                        label={t('Refresh now')}
                        loading={mine}
                        disabled={Boolean(pending) || status.running}
                        onClick={() => setConfirm(source)}
                        testId={`refresh-run-${source.name}`}
                        aria-label={t('Refresh {name} now', { name: source.name })}
                      />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <Dialog
        open={confirm !== null}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={t('Refresh {name} now?', { name: confirm?.name ?? '' })}
        description={t('Mopple takes a fresh snapshot of this source and imports it again, whatever its schedule says. It runs in the background; other sources wait until it ends.')}
        testId="refresh-confirm"
        footer={
          <>
            <Button variant="ghost" label={t('Cancel')} onClick={() => setConfirm(null)} testId="refresh-cancel" />
            <Button variant="primary" icon={RefreshCw} label={t('Refresh now')} onClick={() => confirm && void start(confirm)} testId="refresh-confirm-run" />
          </>
        }
      />
    </div>
  );
}

/**
 * Sources: the periodic refresh of the sources imported from the other
 * apps (`/api/refresh`), how much of the store has a vector
 * (`/api/store/vectors`), and which parts of this instance are running
 * (`/api/health`).
 */
export function SourcesScreen() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState('');
  const [vectors, setVectors] = useState<VectorCoverage | null>(null);
  const [vectorsError, setVectorsError] = useState('');

  useEffect(() => {
    const ctrl = new AbortController();
    loadHealth(ctrl.signal)
      .then(setHealth)
      .catch((err: unknown) => {
        if (!ctrl.signal.aborted) setError(reason(err));
      });
    loadVectors(ctrl.signal)
      .then(setVectors)
      .catch((err: unknown) => {
        if (!ctrl.signal.aborted) setVectorsError(reason(err));
      });
    return () => ctrl.abort();
  }, []);

  return (
    <section className="mp-screen" data-testid="sources">
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('Sources')}</h1>
        {health && <span className="fs-muted">{health.service} {health.version}</span>}
      </header>

      <h2>{t('Periodic refresh')}</h2>
      <RefreshPanel />

      <h2>{t('Search by meaning')}</h2>
      <VectorsCard vectors={vectors} error={vectorsError} />

      {error && <p className="fs-notice" role="alert" data-testid="sources-error">{t('The server did not answer: {reason}', { reason: error })}</p>}
      {!health && !error && <Skeleton label={t('Loading module state')} count={5} />}
      {health && (
        <>
          <h2>{t('Modules')}</h2>
          <ul className="mp-list" data-testid="sources-modules">
            {Object.entries(health.modules).map(([name, on]) => (
              <li key={name} className="mp-module hoard-card" data-testid={`module-${name}`} data-on={on}>
                {on ? <CheckCircle2 size={16} aria-hidden /> : <XCircle size={16} aria-hidden />}
                <strong>{t(MODULE_LABELS[name] ?? name)}</strong>
                <span className="fs-muted">{on ? t('loaded') : t('not installed in this instance')}</span>
              </li>
            ))}
          </ul>
          <h2>{t('Family connection')}</h2>
          {Object.keys(health.hoardLink).length === 0 ? (
            <p className="fs-muted">{t('No family connection data reported.')}</p>
          ) : (
            <dl className="mp-kv" data-testid="sources-link">
              {Object.entries(health.hoardLink).map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{show(v)}</dd>
                </div>
              ))}
            </dl>
          )}
        </>
      )}
    </section>
  );
}
