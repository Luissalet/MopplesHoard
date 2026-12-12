import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Check, Play, RefreshCw, X } from 'lucide-react';
import { Button, EmptyState, Skeleton } from '../components';
import * as api from '../adapters/ontology';
import type { Answer, Join, OntologyStats, State, Statement, Term } from '../adapters/ontology';
import { t, tn } from '../i18n';
import './skills.css';

type Tab = 'ask' | 'terms' | 'joins' | 'sql';
const reason = (err: unknown) => (err instanceof Error ? err.message : String(err));
const STATE: Record<State, string> = { proposed: 'Proposed', ratified: 'Ratified', rejected: 'Rejected' };

function Verdict({ state, onSet }: { state: State; onSet: (next: State) => void }) {
  return (
    <div className="mp-source__actions">
      <span className="fs-muted">{t(STATE[state])}</span>
      {state !== 'ratified' && <Button size="sm" variant="ghost" icon={Check} label={t('Ratify')} onClick={() => onSet('ratified')} />}
      {state !== 'rejected' && <Button size="sm" variant="ghost" icon={X} label={t('Reject')} onClick={() => onSet('rejected')} />}
    </div>
  );
}

function Ask({ onChanged }: { onChanged: () => void }) {
  const [question, setQuestion] = useState('');
  const [sql, setSql] = useState('');
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!question.trim() && !sql.trim()) return;
    setBusy(true); setError(''); setAnswer(null);
    api.ask(question, sql).then((got) => { setAnswer(got); if (got.sql && !sql.trim()) setSql(got.sql); onChanged(); })
      .catch((err: unknown) => setError(reason(err))).finally(() => setBusy(false));
  };
  return (
    <div className="mp-onto">
      <form onSubmit={submit} className="mp-onto__form">
        <input className="fs-input" value={question} onChange={(e) => setQuestion(e.target.value)} data-testid="onto-question"
          placeholder={t('Ask the declared databases, e.g. how many orders are open')} />
        <textarea className="fs-input mp-onto__sql" value={sql} onChange={(e) => setSql(e.target.value)} data-testid="onto-sql" rows={3}
          placeholder={t('Optional: one SELECT. Left empty, the local model writes it.')} />
        <Button type="submit" icon={Play} label={busy ? t('Asking…') : t('Ask')} disabled={busy} testId="onto-ask" />
      </form>
      {error && <p className="fs-notice" role="alert">{error}</p>}
      {answer && !answer.ok && <p className="fs-notice" role="status" data-testid="onto-refusal">{answer.error}</p>}
      {answer?.ok && (
        <div data-testid="onto-answer">
          <p className="fs-muted">{tn((answer.rows ?? []).length, '{n} row', '{n} rows')}{answer.truncated && ` · ${t('cut at the limit')}`} · {answer.ms} ms · {(answer.sources ?? []).join(', ')}</p>
          <div className="mp-onto__table">
            <table>
              <thead><tr>{(answer.columns ?? []).map((c) => <th key={c}>{c}</th>)}</tr></thead>
              <tbody>{(answer.rows ?? []).map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell === null ? '—' : String(cell)}</td>)}</tr>)}</tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}

function Terms({ onChanged }: { onChanged: () => void }) {
  const [q, setQ] = useState('');
  const [terms, setTerms] = useState<Term[] | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(() => { api.loadTerms(q).then((r) => setTerms(r.terms)).catch((err: unknown) => setError(reason(err))); }, [q]);
  useEffect(() => { const timer = setTimeout(load, 200); return () => clearTimeout(timer); }, [load]);
  const set = (id: string, state: State) => api.review('term', id, state).then(() => { load(); onChanged(); }).catch((err: unknown) => setError(reason(err)));
  if (terms === null) return error ? <p className="fs-notice" role="alert">{error}</p> : <Skeleton label={t('Loading terms')} count={5} />;
  return (
    <div>
      <input className="fs-input" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t('Find a term in any of its names')} data-testid="onto-find" />
      {error && <p className="fs-notice" role="alert">{error}</p>}
      {terms.length === 0 && <EmptyState title={t('No terms')} body={t('Apps declare their tables; compiling turns them into terms and joins.')} />}
      <ul className="mp-list" data-testid="term-list">
        {terms.map((term) => (
          <li key={term.id} className="mp-source hoard-card" data-testid="term-row">
            <div>
              <strong>{term.name}</strong>{term.name_es && <span className="fs-muted"> · {term.name_es}</span>}
              <span className="fs-muted"> · {t(term.kind === 'entity' ? 'Thing' : 'Shared attribute')}</span>
              {term.description && <p className="fs-muted">{term.description}</p>}
              <p className="fs-muted"><code>{term.tables.map((tb) => tb.sql_name).join('  ·  ')}</code></p>
            </div>
            <Verdict state={term.state} onSet={(next) => set(term.id, next)} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function JoinEvidence({ join }: { join: Join }) {
  const { evidence } = join;
  const labels = {
    declared: 'Declared by the database', ambiguous: 'Several possible targets',
    limited: 'Limited evidence', sample: 'All sampled keys matched',
    multiplying: 'Multiple matches per key',
  };
  const sample = evidence?.sample;
  const fallback = join.kind === 'declared' ? 'Declared by the database' : 'Suggested by the names';
  return (
    <div className="mp-join__evidence">
      <strong>{t(evidence ? labels[evidence.basis] : fallback)}</strong>
      <code>{join.on}</code>
      {sample ? (
        <p>{t('Distinct keys matched')} {sample.matched_keys}/{sample.distinct_keys} · {t('Rows matched')} {join.matched_rows}/{sample.rows}</p>
      ) : <p className="fs-muted">{evidence ? t('No current sample') : tn(join.matched_rows, '{n} matching row', '{n} matching rows')}</p>}
      {sample && <p className="fs-muted">{t('Null values')} {sample.null_rows} · {t('Unmatched rows')} {sample.unmatched_rows} · {t('Extra rows after joining')} {sample.extra_rows}</p>}
      {!!evidence?.alternatives.length && <p>{t('Other targets')} · {evidence.alternatives.join(', ')}</p>}
      {join.state === 'proposed' && evidence && ['limited', 'ambiguous', 'multiplying'].includes(evidence.basis) &&
        <p>{t('Excluded from query suggestions until reviewed.')}</p>}
      {evidence && <time className="fs-muted" dateTime={evidence.checked_at}>{t('Last checked')} · {new Date(evidence.checked_at).toLocaleString()}</time>}
    </div>
  );
}

function Joins({ onChanged }: { onChanged: () => void }) {
  const [joins, setJoins] = useState<Join[] | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(() => { api.loadJoins().then((r) => setJoins(r.joins)).catch((err: unknown) => setError(reason(err))); }, []);
  useEffect(load, [load]);
  if (joins === null) return error ? <p className="fs-notice" role="alert">{error}</p> : <Skeleton label={t('Loading joins')} count={4} />;
  if (joins.length === 0) return <EmptyState title={t('No joins')} body={t('A join is kept only when the two columns share values in the data.')} />;
  return (
    <ul className="mp-list" data-testid="join-list">
      {joins.map((join) => (
        <li key={join.id} className="mp-source mp-join hoard-card" data-testid="join-row">
          <JoinEvidence join={join} />
          <Verdict state={join.state} onSet={(next) => api.review('join', join.id, next).then(() => { load(); onChanged(); }).catch((err: unknown) => setError(reason(err)))} />
        </li>
      ))}
    </ul>
  );
}

function Statements({ onChanged }: { onChanged: () => void }) {
  const [rows, setRows] = useState<Statement[] | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(() => { api.loadSql().then((r) => setRows(r.sql)).catch((err: unknown) => setError(reason(err))); }, []);
  useEffect(load, [load]);
  if (rows === null) return error ? <p className="fs-notice" role="alert">{error}</p> : <Skeleton label={t('Loading statements')} count={3} />;
  if (rows.length === 0) return <EmptyState title={t('No SQL yet')} body={t('A statement that answered a question is kept here until someone reviews it.')} />;
  return (
    <ul className="mp-list" data-testid="sql-list">
      {rows.map((row) => (
        <li key={row.id} className="mp-source hoard-card" data-testid="sql-row">
          <div>
            <strong>{row.question}</strong>
            <p><code>{row.sql}</code></p>
            <p className="fs-muted">{tn(row.uses, 'used {n} time', 'used {n} times')} · {row.origin}</p>
          </div>
          <Verdict state={row.state} onSet={(next) => api.review('sql', row.id, next).then(() => { load(); onChanged(); }).catch((err: unknown) => setError(reason(err)))} />
        </li>
      ))}
    </ul>
  );
}

/**
 * Ontology: the business terms of the declared databases, where they live, how their tables join and the SQL that was
 * reviewed. Ask a question, read the rows, and decide what to trust. Backed by `/api/ontology/*`.
 */
export function OntologyScreen() {
  const [tab, setTab] = useState<Tab>('ask');
  const [stats, setStats] = useState<OntologyStats | null>(null);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const refresh = useCallback(() => { api.loadStats().then(setStats).catch(() => undefined); }, []);
  useEffect(refresh, [refresh]);
  const compile = () => {
    setBusy(true); setNote('');
    api.compile().then((r) => { setNote(`${r.terms} ${t('terms')} · ${r.new_terms} ${t('new')} · ${r.joins} ${t('joins')}`); refresh(); })
      .catch((err: unknown) => setNote(reason(err))).finally(() => setBusy(false));
  };
  const tabs: [Tab, string, number | null][] = [['ask', 'Ask', null], ['terms', 'Terms', stats?.terms ?? null], ['joins', 'Joins', stats?.joins ?? null], ['sql', 'Reviewed SQL', stats?.sql ?? null]];
  return (
    <section className="mp-screen mp-skillscreen" data-testid="ontology">
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('Ontology')}</h1>
        {stats && (
          <span className="fs-muted" data-testid="onto-stats">
            {tn(stats.sources, '{n} declared database', '{n} declared databases')} · {stats.terms} {t('terms')} · {stats.joins} {t('joins')} · {stats.ratified_terms + stats.ratified_sql} {t('ratified')}{stats.describing ? ` · ${t('wording the terms…')}` : ''}
          </span>
        )}
        <Button size="sm" variant="ghost" icon={RefreshCw} label={busy ? t('Compiling…') : t('Compile')} disabled={busy} onClick={compile} testId="onto-compile" />
        {note && <span className="fs-muted" role="status" data-testid="onto-note">{note}</span>}
        <div className="mp-tabs" role="tablist">
          {tabs.map(([id, label, count]) => (
            <button key={id} type="button" role="tab" aria-selected={tab === id} className="mp-tabs__tab" onClick={() => setTab(id)} data-testid={`onto-tab-${id}`}>
              {t(label)}{count !== null && count > 0 && <span className="mp-tags__n">{count}</span>}
            </button>
          ))}
        </div>
      </header>
      {tab === 'ask' && <Ask onChanged={refresh} />}
      {tab === 'terms' && <Terms onChanged={refresh} />}
      {tab === 'joins' && <Joins onChanged={refresh} />}
      {tab === 'sql' && <Statements onChanged={refresh} />}
    </section>
  );
}
