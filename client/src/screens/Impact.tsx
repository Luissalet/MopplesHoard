import { useEffect, useState, type FormEvent } from 'react';
import { Check, ExternalLink, Search } from 'lucide-react';
import { Link, useSearchParams } from 'react-router';
import { loadImpact, loadStale, markUpdated, type Candidates, type Impact, type ImpactProject, type ImpactWork,
  type StaleSource, type WorkState } from '../adapters/impact';
import { itemHref } from '../adapters/mopple';
import { Button, EmptyState, Skeleton } from '../components';
import { MemoryWait, useFailure } from '../components/MemoryPulse';
import { t, tn } from '../i18n';
import { appName, kindName } from '../lib/names';
import { absoluteTime, relativeTime } from '../lib/time';
import './impact.css';

const STATE: Record<WorkState, string> = {
  update: 'To update',
  after: 'Waits for its source',
  check: 'To check',
  unknown: 'Cannot tell',
  current: 'Up to date',
  replaced: 'Replaced',
};
const WHY: Record<WorkState, string> = {
  update: 'It was made from an earlier revision of its source.',
  after: 'Something before it has to be updated first.',
  check: 'Its source changed after it was made and nobody recorded which revision it used.',
  unknown: 'The memory has no revision or date of its source.',
  current: 'It was made from what the source is now.',
  replaced: 'Another work took its place.',
};
const RELATION: Record<string, string> = {
  derived_from: 'Made from {source}', cites: 'Cites {source}', digest_of: 'Digest of {source}',
  layers_of: 'Text of {source}', article_of: 'Article of {source}', source_of: 'Uses {source} as a source',
  uses_dataset: 'Uses the data of {source}', transcript: 'Transcript of {source}', supported_by: 'Rests on {source}',
  depends_on: 'Depends on {source}', captured_source: 'Captured from {source}', primary_source: 'Captured from {source}',
  source: 'Starts from {source}', proposal: 'Carries out {source}', uses: 'Uses {source}',
};
const PENDING: WorkState[] = ['update', 'after', 'check'];

/** A revision short enough to read: a digest keeps its start, a moment becomes a date. */
export function revisionText(revision: string): string {
  if (/^\d{4}-\d\d-\d\dT/.test(revision)) return absoluteTime(revision);
  const bare = revision.replace(/^sha256:/, '');
  return bare.length > 14 ? `${bare.slice(0, 10)}…` : bare;
}


function projectTitle(group: ImpactProject): string {
  if (group.name) return group.name;
  if (group.app) return appName(group.app);
  return group.project || t('Without a project');
}

function Work({ work, onUpdated }: { work: ImpactWork; onUpdated: () => void }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState('');
  const inMemory = work.in_memory && work.kind !== 'reading-list';
  const href = inMemory ? itemHref(work.uri, work.scope, work.locator)
    : work.kind === 'reading-list' ? `/reading-lists?list=${encodeURIComponent(work.uri.split('/').pop() ?? '')}` : '';
  async function done() {
    setBusy(true);
    setFailed('');
    try {
      await markUpdated(work.uri, work.via.uri);
      onUpdated();
    } catch (reason) {
      setFailed(reason instanceof Error ? reason.message : String(reason));
      setBusy(false);
    }
  }
  return (
    <li className="mp-impact__work hoard-card" data-state={work.state} data-testid="impact-work">
      <span className="mp-impact__state" data-state={work.state} title={t(WHY[work.state])}>{t(STATE[work.state])}</span>
      <div className="mp-impact__what">
        <strong>{href ? <Link to={href}>{work.title}</Link> : work.title}</strong>
        <span className="fs-muted">{kindName(work.kind)}, {appName(work.app)}</span>
        <p>{t(RELATION[work.relation] ?? 'Made from {source}', { source: `«${work.via.title}»` })}
          {work.depth > 1 && <span className="fs-muted">, {t('{n} steps away', { n: work.depth })}</span>}</p>
        {work.state === 'update' && work.used_revision && work.source_revision && work.used_revision !== work.source_revision && (
          <p className="fs-muted">{t('Used {used}; now it is {now}', {
            used: revisionText(work.used_revision), now: revisionText(work.source_revision) })}</p>
        )}
        {(work.state === 'check' || work.state === 'after' || work.state === 'unknown') && <p className="fs-muted">{t(WHY[work.state])}</p>}
        {work.replaced_by && <p className="fs-muted">{t('Replaced by')} <Link to={itemHref(work.replaced_by.uri)}>{work.replaced_by.uri}</Link></p>}
        {failed && <p role="alert">{t('It could not be recorded.')} {failed}</p>}
      </div>
      <div className="mp-impact__go">
        {work.open_url && <a className="fs-btn" data-size="sm" href={work.open_url} target="_blank" rel="noopener noreferrer" data-testid="impact-open">
          <ExternalLink size={14} aria-hidden /> {t('Open in {app}', { app: appName(work.app) })}</a>}
        {(work.state === 'update' || work.state === 'check') && work.kind !== 'reading-list' && (
          <Button size="sm" icon={Check} variant="ghost" label={t('Already updated')} loading={busy} onClick={() => void done()} testId="impact-done" />
        )}
      </div>
    </li>
  );
}

function Stale() {
  const [sources, setSources] = useState<StaleSource[] | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    loadStale(abort.signal).then(found => setSources(found.sources)).catch(() => { if (!abort.signal.aborted) setSources([]); });
    return () => abort.abort();
  }, []);
  if (!sources) return <Skeleton label={t('Looking for sources that changed')} height="48px" count={3} />;
  if (!sources.length) return <EmptyState title={t('Name a file or an item')} body={t('You will see what was made from it, by project, and what needs updating.')} />;
  return (
    <section data-testid="impact-stale">
      <h2>{t('Sources that changed after something was made from them')}</h2>
      <ul className="mp-list">
        {sources.map(source => (
          <li key={source.uri} className="mp-hit hoard-card">
            <div className="mp-hit__head">
              <Link className="mp-hit__title" to={`/impact?uri=${encodeURIComponent(source.uri)}`}>{source.title}</Link>
              <span className="fs-muted">{kindName(source.kind)}, {appName(source.app)}</span>
            </div>
            <p className="mp-hit__meta fs-muted">
              {tn(source.works, '{n} work to look at', '{n} works to look at')}
              {source.changed_at && `, ${t('changed {when}', { when: relativeTime(source.changed_at) })}`}
            </p>
          </li>
        ))}
      </ul>
    </section>
  );
}

function isChoice(found: Impact | Candidates): found is Candidates {
  return 'candidates' in found;
}

/** `/impact?uri=…[&revision=…][&changed=1][&all=1]`: what was made from a file or an item, by project. */
export function ImpactScreen() {
  const [params, setParams] = useSearchParams();
  const uri = params.get('uri') ?? '';
  const revision = params.get('revision') ?? '';
  const changed = params.get('changed') === '1';
  const pendingOnly = params.get('pending') === '1';
  const [text, setText] = useState(uri);
  const [found, setFound] = useState<Impact | Candidates | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [retry, setRetry] = useState(0);
  const failure = useFailure(error);
  const busy = !!uri && !found && !error;

  useEffect(() => {
    setText(uri);
    setFound(null);
    setError(null);
    if (!uri) return;
    const abort = new AbortController();
    loadImpact(uri, { revision, changed }, abort.signal).then(answer => {
      if (!abort.signal.aborted) setFound(answer);
    }).catch(reason => { if (!abort.signal.aborted) setError(reason); });
    return () => abort.abort();
  }, [uri, revision, changed, retry]);

  function patch(changes: Record<string, string>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setParams(next);
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    if (text.trim() === uri) setRetry(retry + 1);
    else patch({ uri: text.trim(), revision: '' });
  }

  const impact = found && !isChoice(found) ? found : null;
  const projects = impact?.projects.map(group => ({
    ...group, works: pendingOnly ? group.works.filter(work => PENDING.includes(work.state)) : group.works,
  })).filter(group => group.works.length) ?? [];
  return (
    <section className="mp-screen mp-impact" data-testid="impact">
      <header className="mp-screen__head"><h1 className="hoard-display">{t('Impact')}</h1></header>
      <form className="mp-filters" onSubmit={submit}>
        <label className="mp-filters__query">{t('File, title or address')}
          <input value={text} onChange={event => setText(event.target.value)} placeholder="hoard://…, informe.xlsx" data-testid="impact-query" /></label>
        <Button type="submit" variant="primary" icon={Search} label={t('See what depends on it')} testId="impact-go" />
      </form>

      {!uri && <Stale />}
      {busy && <><Skeleton label={t('Following what was made from it')} height="64px" radius="panel" count={3} /><MemoryWait busy /></>}
      {!!error && <EmptyState tone="error" title={failure.title} body={failure.body}
        primaryAction={{ label: t('Try again'), onClick: () => setRetry(retry + 1) }} />}

      {found && isChoice(found) && (found.candidates.length ? (
        <section data-testid="impact-candidates">
          <h2>{t('Which one do you mean?')}</h2>
          <ul className="mp-list">
            {found.candidates.map(item => <li key={item.uri} className="mp-hit hoard-card">
              <div className="mp-hit__head"><Link className="mp-hit__title" to={`/impact?uri=${encodeURIComponent(item.uri)}`}>{item.title}</Link>
                <span className="fs-muted">{kindName(item.kind)}, {appName(item.app)}</span></div>
            </li>)}
          </ul>
        </section>
      ) : <EmptyState title={t('The memory does not know that source')} body={t('Try the name of the file, its title or its hoard:// address.')} />)}

      {impact && <>
        <section className="mp-impact__source hoard-card" data-testid="impact-source">
          <h2>{impact.source.in_memory ? <Link to={itemHref(impact.source.uri)}>{impact.source.title}</Link> : impact.source.title}</h2>
          <p className="fs-muted">{kindName(impact.source.kind)}, {appName(impact.source.app)}
            {impact.source.changed_at && <>, {t('changed {when}', { when: relativeTime(impact.source.changed_at) })}</>}</p>
          {impact.source.state === 'replaced' && <p className="fs-notice" data-tone="warning">
            {impact.source.replaced_by
              ? <>{t('Another item took its place:')} <Link to={`/impact?uri=${encodeURIComponent(impact.source.replaced_by.uri)}`}>{impact.source.replaced_by.uri}</Link></>
              : t('Revision {revision} was replaced by a later one.', { revision: revisionText(impact.source.revision ?? '') })}
          </p>}
          {impact.source.versions.length > 1 && <ul className="mp-impact__versions" aria-label={t('Versions')}>
            {impact.source.versions.map(version => <li key={version.revision}>
              <button type="button" className="fs-chip" title={version.revision} aria-pressed={revision === version.revision}
                data-state={version.state} onClick={() => patch({ revision: revision === version.revision ? '' : version.revision })}>
                {revisionText(version.revision)}, {version.state === 'current' ? t('current version') : t('replaced version')}
                {version.works > 0 && `, ${tn(version.works, '{n} work', '{n} works')}`}
              </button>
            </li>)}
          </ul>}
          <p className="mp-impact__total" role="status" data-testid="impact-total">
            {impact.summary.works === 0 ? t('Nothing recorded was made from it.')
              : impact.summary.pending === 0
                ? tn(impact.summary.works, '{n} work made from it, up to date.', '{n} works made from it, none to update.')
                : t('{pending} of {works} to look at: {update} to update, {after} that wait for another, {check} to check.', impact.summary)}
          </p>
          <div className="mp-impact__options">
            <label><input type="checkbox" checked={changed} onChange={event => patch({ changed: event.target.checked ? '1' : '' })} data-testid="impact-changed" /> {t('Suppose I change it now')}</label>
            <label><input type="checkbox" checked={pendingOnly} onChange={event => patch({ pending: event.target.checked ? '1' : '' })} /> {t('Only what needs something')}</label>
          </div>
        </section>
        {projects.map(group => (
          <section key={`${group.sphere}|${group.project}`} data-testid="impact-project">
            <h2>{projectTitle(group)} <span className="fs-muted">{t(group.sphere)}, {tn(group.works.length, '{n} work', '{n} works')}</span></h2>
            <ul className="mp-impact__works">
              {group.works.map(work => <Work key={work.uri} work={work} onUpdated={() => setRetry(retry + 1)} />)}
            </ul>
          </section>
        ))}
        {impact.truncated && <p className="fs-notice">{t('There are more works further along the chain; open one of these to go on from it.')}</p>}
      </>}
    </section>
  );
}
