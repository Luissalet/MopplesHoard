import { useEffect, useState } from 'react';
import { CheckCircle2, XCircle } from 'lucide-react';
import { Skeleton } from '../components';
import { loadHealth, type Health } from '../adapters/mopple';
import { t } from '../i18n';

const MODULE_LABELS: Record<string, string> = {
  store: 'Store',
  brain: 'Brain',
  embed: 'Embeddings',
  tools: 'Agent tools',
  catalog: 'Source catalog',
  skillbank: 'Skill bank',
};

function show(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

/** Sources: which parts of this instance are running, from `/api/health`. */
export function SourcesScreen() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    const ctrl = new AbortController();
    loadHealth(ctrl.signal)
      .then(setHealth)
      .catch((err: unknown) => {
        if (!ctrl.signal.aborted) setError(err instanceof Error ? err.message : String(err));
      });
    return () => ctrl.abort();
  }, []);

  return (
    <section className="mp-screen" data-testid="sources">
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('Sources')}</h1>
        {health && <span className="fs-muted">{health.service} {health.version}</span>}
      </header>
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
