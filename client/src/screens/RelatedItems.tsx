import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { itemHref, postJson, type Scope } from '../adapters/mopple';
import { Button } from '../components';
import { FamilyLink } from '../components/FamilyLinks';
import { t } from '../i18n';
import { readableLocator } from '../lib/locator';
import { appName, kindName } from '../lib/names';

interface RelatedItem {
  uri: string;
  locator: string | null;
  title: string;
  app: string;
  kind: string | null;
  reason: 'linked' | 'text';
  external: boolean;
}

export function RelatedItems({ uri, scope, onCount }: { uri: string; scope: Scope; onCount: (count: number) => void }) {
  const { sphere, project, world } = scope;
  const [results, setResults] = useState<RelatedItem[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const abort = new AbortController();
    setResults(null);
    setFailed(false);
    postJson<{items: RelatedItem[]}>('/api/store/related', { uri, scope: { sphere, project, world } }, abort.signal)
      .then(reply => {
        if (abort.signal.aborted) return;
        setResults(reply.items);
        onCount(reply.items.length);
      })
      .catch(() => { if (!abort.signal.aborted) setFailed(true); });
    return () => abort.abort();
  }, [uri, sphere, project, world, retry, onCount]);

  return (
    <section className="mp-item__links" id="related-in-family" tabIndex={-1} data-testid="related-family" aria-busy={!results && !failed}>
      <h2>{t('Related across the family')}</h2>
      {!results && !failed && <p className="fs-muted" role="status">{t('Looking in the other apps…')}</p>}
      {failed && <>
        <p role="status">{t('The central memory could not answer.')}</p>
        <Button size="sm" label={t('Retry')} onClick={() => setRetry(retry + 1)} />
      </>}
      {results?.length === 0 && <p className="fs-muted">{t('Nothing related in other apps')}</p>}
      {!!results?.length && (
        <ul className="mp-item__linklist">
          {results.map(item => (
            <li key={item.uri}>
              {item.external ? <span>{item.title}</span> : <Link to={itemHref(item.uri, scope, item.locator)}>{item.title}</Link>}
              <span className="fs-muted">
                {[appName(item.app), item.kind && kindName(item.kind).toLowerCase(), item.locator && readableLocator(item.locator), t(item.reason === 'linked' ? 'Linked' : 'Text match').toLowerCase()].filter(Boolean).join(', ')}
              </span>
              <FamilyLink uri={item.uri} scope={scope} locator={item.locator} testId="related-open">{t('Open in its app')}</FamilyLink>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
