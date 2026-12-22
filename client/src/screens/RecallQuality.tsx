import { useCallback, useEffect, useState } from 'react';
import { GitCompare, Play, Trash2 } from 'lucide-react';
import { Button, EmptyState, Skeleton } from '../components';
import * as api from '../adapters/quality';
import type { Comparison, Mode, Run, RunSummary, Summary } from '../adapters/quality';
import { locale, t } from '../i18n';
import './quality.css';

const MODES: Mode[] = ['hybrid', 'text', 'meaning', 'phrase'];
const MODE_LABEL: Record<Mode, string> = { hybrid: 'Hybrid (what agents use)', text: 'Words', meaning: 'Meaning', phrase: 'Exact phrase' };
const METRICS: [keyof Summary, string, (v: number) => string][] = [
  ['hit1', 'Hit@1', (v) => `${Math.round(v * 100)}%`],
  ['hit5', 'Hit@5', (v) => `${Math.round(v * 100)}%`],
  ['recall5', 'Recall@5', (v) => `${Math.round(v * 100)}%`],
  ['mrr', 'MRR', (v) => v.toFixed(2)],
  ['forbidden', 'Forbidden hits', String],
  ['other_sphere', 'From another sphere', String],
  ['ended', 'Expired or superseded', String],
  ['ms_p50', 'Time p50 (ms)', String],
  ['ms_p95', 'Time p95 (ms)', String],
];
const reason = (err: unknown) => (err instanceof Error ? err.message : String(err));
const when = (at: number) => new Date(at * 1000).toLocaleString(locale());

function SummaryTable({ summary }: { summary: Partial<Record<Mode, Summary>> }) {
  const modes = MODES.filter((m) => summary[m]);
  return (
    <table className="mp-quality__table" data-testid="quality-summary">
      <thead><tr><th>{t('Metric')}</th>{modes.map((m) => <th key={m}>{t(MODE_LABEL[m])}</th>)}</tr></thead>
      <tbody>
        {METRICS.map(([key, label, fmt]) => (
          <tr key={key}>
            <th scope="row">{t(label)}</th>
            {modes.map((m) => {
              const s = summary[m]!;
              const v = s[key];
              const bad = (key === 'forbidden' || key === 'other_sphere' || key === 'ended') && typeof v === 'number' && v > 0;
              return <td key={m} data-bad={bad || undefined}>{s.available === false ? '—' : typeof v === 'number' ? fmt(v) : '—'}</td>;
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function RunDetail({ id }: { id: string }) {
  const [run, setRun] = useState<Run | null>(null);
  const [mode, setMode] = useState<Mode>('hybrid');
  const [error, setError] = useState('');
  useEffect(() => {
    const ctrl = new AbortController();
    setRun(null);
    api.loadRun(id, ctrl.signal).then(setRun).catch((err: unknown) => { if (!ctrl.signal.aborted) setError(reason(err)); });
    return () => ctrl.abort();
  }, [id]);
  if (error) return <p className="fs-notice" role="alert">{error}</p>;
  if (!run) return <Skeleton label={t('Loading run')} count={5} />;
  const current = run.modes[mode];
  const summary = Object.fromEntries(Object.entries(run.modes).map(([m, v]) => [m, v!.summary])) as Partial<Record<Mode, Summary>>;
  return (
    <article className="mp-quality__run" data-testid="quality-run">
      <h2 className="hoard-display">{run.label || run.id}</h2>
      <p className="fs-muted">{when(run.at)} · {run.model ? t('Model {model}', { model: run.model }) : t('No embedding model')}</p>
      <SummaryTable summary={summary} />
      <div className="mp-tabs" role="tablist">
        {MODES.filter((m) => run.modes[m]).map((m) => (
          <button key={m} type="button" role="tab" aria-selected={mode === m} className="mp-tabs__tab" onClick={() => setMode(m)}>{t(MODE_LABEL[m])}</button>
        ))}
      </div>
      {current?.summary.available === false && <p className="fs-muted">{current.summary.reason}</p>}
      {!!current?.questions.length && (
        <table className="mp-quality__table mp-quality__questions" data-testid="quality-questions">
          <thead><tr><th>{t('Question')}</th><th>{t('Expected')}</th><th>{t('First five')}</th><th>RR</th></tr></thead>
          <tbody>
            {current.questions.map((q) => {
              const wrong = (q.expected.length > 0 && !q.hit5) || q.forbidden.length > 0 || q.other_sphere.length > 0 || q.ended.length > 0 || !!q.error;
              return (
                <tr key={q.key} data-bad={wrong || undefined}>
                  <td>{q.query}{q.error && <span className="fs-notice"> {q.error}</span>}</td>
                  <td>{q.expected.join(', ') || <em className="fs-muted">{t('must not find')}</em>}</td>
                  <td>{q.top.map((k) => <span key={k} className="fs-chip" data-tone={q.expected.includes(k) ? 'good' : q.forbidden.includes(k) || q.other_sphere.includes(k) || q.ended.includes(k) ? 'bad' : undefined}>{k}</span>)}</td>
                  <td>{q.rr.toFixed(2)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </article>
  );
}

function CompareView({ data }: { data: Comparison }) {
  return (
    <article className="mp-quality__run" data-testid="quality-compare">
      <h2 className="hoard-display">{t('{before} → {after}', { before: data.before.label || data.before.id, after: data.after.label || data.after.id })}</h2>
      {MODES.filter((m) => data.modes[m]).map((m) => {
        const part = data.modes[m]!;
        return (
          <section key={m}>
            <h3>{t(MODE_LABEL[m])}</h3>
            <table className="mp-quality__table">
              <thead><tr><th>{t('Metric')}</th><th>{t('Before')}</th><th>{t('After')}</th><th>{t('Change')}</th></tr></thead>
              <tbody>
                {METRICS.map(([key, label]) => {
                  const metric = part.metrics[key as string];
                  if (!metric) return null;
                  return (
                    <tr key={key} data-verdict={metric.verdict}>
                      <th scope="row">{t(label)}</th><td>{metric.before ?? '—'}</td><td>{metric.after ?? '—'}</td>
                      <td>{metric.delta === null ? '—' : `${metric.delta > 0 ? '+' : ''}${metric.delta}`} {metric.verdict !== 'same' && t(metric.verdict === 'better' ? 'better' : 'worse')}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {part.changed.length > 0 && (
              <ul className="mp-quality__changed">
                {part.changed.map((c) => (
                  <li key={c.key} data-verdict={c.verdict}>{c.query}: {c.before.top[0] ?? '—'} → {c.after.top[0] ?? '—'} ({c.before.rr} → {c.after.rr})</li>
                ))}
              </ul>
            )}
          </section>
        );
      })}
    </article>
  );
}

/** Recall quality: run the fixed bench against this instance's recall, keep the runs, compare two of them. */
export function RecallQualityScreen() {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [corpus, setCorpus] = useState<{ memories: number; questions: number; phrases: number } | null>(null);
  const [current, setCurrent] = useState('');
  const [label, setLabel] = useState('');
  const [embedder, setEmbedder] = useState<'instance' | 'none'>('instance');
  const [busy, setBusy] = useState(false);
  const [picked, setPicked] = useState<string[]>([]);
  const [comparison, setComparison] = useState<Comparison | null>(null);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    api.loadRuns().then((out) => { setRuns(out.runs); setCorpus(out.corpus); }).catch((err: unknown) => setError(reason(err)));
  }, []);
  useEffect(load, [load]);

  async function run() {
    setBusy(true);
    setError('');
    try {
      const made = await api.startRun(label.trim(), embedder);
      setLabel('');
      setComparison(null);
      setCurrent(made.id);
      load();
    } catch (err) {
      setError(reason(err));
    } finally {
      setBusy(false);
    }
  }

  async function compare() {
    setError('');
    try {
      const [a, b] = [...picked].sort();
      setComparison(await api.compareRuns(a, b));
    } catch (err) {
      setError(reason(err));
    }
  }

  const toggle = (id: string) => setPicked((now) => (now.includes(id) ? now.filter((x) => x !== id) : [...now.slice(-1), id]));

  return (
    <section className="mp-screen mp-quality" data-testid="recall-quality">
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('Recall quality')}</h1>
        {corpus && <span className="fs-muted">{t('{m} fixed memories, {q} questions and {p} phrases, asked in a separate store', { m: corpus.memories, q: corpus.questions, p: corpus.phrases })}</span>}
      </header>
      <div className="mp-skills">
        <div className="mp-skills__left">
          <div className="hoard-card mp-quality__new">
            <p className="fs-muted">{t('Run it before and after changing the embedding model, the index or an import, then compare the two runs.')}</p>
            <label className="mp-drafts__path">{t('What changed')}<input value={label} onChange={(e) => setLabel(e.target.value)} placeholder={t('e.g. before switching the model')} data-testid="quality-label" /></label>
            <label className="mp-drafts__path">{t('Embedding model')}
              <select value={embedder} onChange={(e) => setEmbedder(e.target.value as 'instance' | 'none')} data-testid="quality-embedder">
                <option value="instance">{t("This instance's model")}</option>
                <option value="none">{t('None (words only)')}</option>
              </select>
            </label>
            <Button variant="primary" icon={Play} label={busy ? t('Running…') : t('Run the bench')} loading={busy} onClick={() => void run()} testId="quality-run-btn" />
            <Button icon={GitCompare} label={t('Compare the two ticked runs')} disabled={picked.length !== 2} onClick={() => void compare()} testId="quality-compare-btn" />
          </div>
          {error && <p className="fs-notice" role="alert">{error}</p>}
          {runs === null && !error && <Skeleton label={t('Loading runs')} count={3} />}
          {runs && runs.length === 0 && <EmptyState title={t('No runs yet')} body={t('Run the bench once to get a baseline.')} headingLevel={3} />}
          <ul className="mp-list" data-testid="quality-runs">
            {(runs ?? []).map((r) => (
              <li key={r.id} className="mp-quality__row">
                <input type="checkbox" aria-label={t('Tick to compare')} checked={picked.includes(r.id)} onChange={() => toggle(r.id)} />
                <button type="button" className="mp-skill hoard-card" aria-current={current === r.id} onClick={() => { setCurrent(r.id); setComparison(null); }}>
                  <span className="mp-skill__head"><strong>{r.label || r.id}</strong></span>
                  <span className="mp-skill__meta fs-muted">{when(r.at)} · {r.model ?? t('No embedding model')}</span>
                  <span className="mp-skill__desc">
                    MRR {r.summary.hybrid?.mrr?.toFixed(2) ?? '—'} · Hit@5 {r.summary.hybrid?.hit5 != null ? `${Math.round(r.summary.hybrid.hit5 * 100)}%` : '—'} · {t('leaks')} {(r.summary.hybrid?.other_sphere ?? 0) + (r.summary.hybrid?.forbidden ?? 0)}
                  </span>
                </button>
                <button type="button" className="mp-quality__del" aria-label={t('Delete run')} onClick={() => void api.deleteRun(r.id).then(load)}><Trash2 size={14} /></button>
              </li>
            ))}
          </ul>
        </div>
        <div className="mp-skills__right">
          {comparison ? <CompareView data={comparison} /> : current ? <RunDetail id={current} /> : <p className="fs-muted">{t('Choose a run to see every question.')}</p>}
        </div>
      </div>
    </section>
  );
}
