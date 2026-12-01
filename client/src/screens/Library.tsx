import { useState, type FormEvent } from 'react';
import { Search } from 'lucide-react';
import { Button, EmptyState } from '../components';
import { appOf, recall, type RecallResult, type Sphere } from '../adapters/mopple';
import { t, tn } from '../i18n';

const KINDS = ['note', 'document', 'entity', 'item'];
const SPHERES: Sphere[] = ['personal', 'work', 'freelance'];

/** The signals that put a hit in the list, from the store's `why`. */
export function whyText(why: Record<string, unknown>): string {
  const signals = Array.isArray(why.signals) ? why.signals : [];
  const names = signals
    .map((sig) => (sig && typeof sig === 'object' ? String((sig as Record<string, unknown>).kind ?? (sig as Record<string, unknown>).signal ?? '') : String(sig)))
    .filter(Boolean);
  return [...new Set(names)].join(' · ');
}

/**
 * Library: one search over everything the store holds, narrowed by type,
 * scope (sphere, project, world), the app that wrote it, and a date (what
 * was valid then). Backed by `POST /api/store/recall`.
 */
export function LibraryScreen() {
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('');
  const [sphere, setSphere] = useState<Sphere>('personal');
  const [project, setProject] = useState('');
  const [world, setWorld] = useState('');
  const [app, setApp] = useState('');
  const [asOf, setAsOf] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<RecallResult | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!query.trim()) return;
    setBusy(true);
    setError('');
    try {
      setResult(
        await recall({
          query: query.trim(),
          kinds: kind ? [kind] : [],
          scope: { sphere, project: project.trim() || null, world: world.trim() || null },
          sourceApp: app,
          asOf,
        }),
      );
    } catch (err) {
      setResult(null);
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="mp-screen" data-testid="library">
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('Library')}</h1>
      </header>
      <form className="mp-filters" onSubmit={submit} role="search">
        <label className="mp-filters__query">
          <span className="mp-sr">{t('Search')}</span>
          <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t('Search notes, documents and facts')} data-testid="library-query" />
        </label>
        <label>
          <span>{t('Type')}</span>
          <select value={kind} onChange={(e) => setKind(e.target.value)} data-testid="library-kind">
            <option value="">{t('Any type')}</option>
            {KINDS.map((k) => (
              <option key={k} value={k}>{t(k)}</option>
            ))}
          </select>
        </label>
        <label>
          <span>{t('Sphere')}</span>
          <select value={sphere} onChange={(e) => setSphere(e.target.value as Sphere)} data-testid="library-sphere">
            {SPHERES.map((k) => (
              <option key={k} value={k}>{t(k)}</option>
            ))}
          </select>
        </label>
        <label>
          <span>{t('Project')}</span>
          <input value={project} onChange={(e) => setProject(e.target.value)} data-testid="library-project" />
        </label>
        <label>
          <span>{t('World')}</span>
          <input value={world} onChange={(e) => setWorld(e.target.value)} data-testid="library-world" />
        </label>
        <label>
          <span>{t('Source app')}</span>
          <input value={app} onChange={(e) => setApp(e.target.value)} placeholder="mopple" data-testid="library-app" />
        </label>
        <label>
          <span>{t('Valid on')}</span>
          <input type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} data-testid="library-asof" />
        </label>
        <Button type="submit" variant="primary" icon={Search} label={t('Search')} loading={busy} disabled={!query.trim()} testId="library-submit" />
      </form>

      {error && <p className="fs-notice" role="alert" data-testid="library-error">{error}</p>}

      {!result && !error && <EmptyState title={t('Nothing searched yet')} body={t('Write a query and press Search.')} />}

      {result && (
        <div className="mp-results" data-testid="library-results">
          <p className="fs-muted" data-testid="library-mode">
            {tn(result.hits.length, '{n} result', '{n} results')}
            {result.mode && ` · ${t('mode')}: ${result.mode}`}
            {result.vectorStatus && ` · ${t('vectors')}: ${result.vectorStatus}`}
          </p>
          {result.hits.length === 0 ? (
            <EmptyState title={t('No results')} body={t('Nothing stored matches this query with these filters.')} />
          ) : (
            <ul className="mp-list">
              {result.hits.map((hit) => (
                <li key={hit.uri} className="mp-hit hoard-card" data-testid="library-hit">
                  <div className="mp-hit__head">
                    <strong>{hit.title}</strong>
                    <span className="fs-chip">{t(hit.kind)}</span>
                    <span className="fs-muted">{hit.byApp || appOf(hit.uri)}</span>
                  </div>
                  {hit.snippet && <p className="mp-hit__snippet">{hit.snippet}</p>}
                  <p className="mp-hit__meta fs-muted">
                    <code>{hit.uri}</code>
                    {hit.locator && ` · ${hit.locator}`}
                    {whyText(hit.why) && ` · ${t('why')}: ${whyText(hit.why)}`}
                  </p>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
