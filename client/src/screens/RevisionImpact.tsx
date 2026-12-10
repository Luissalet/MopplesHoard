import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { itemHref, postJson, type Scope } from '../adapters/mopple';
import { Button, Skeleton } from '../components';
import { t } from '../i18n';
import { readableLocator } from '../lib/locator';
import type { RevisionRef } from './RevisionLineage';

interface Impact {
  reference: RevisionRef;
  title: string | null;
  depth: number;
  via: RevisionRef;
  via_title: string | null;
}

export function RevisionImpact({ uri, locator, revision, scope, refresh }: {
  uri: string; locator: string; revision: string; scope: Scope; refresh: number;
}) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Impact[] | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const { sphere, project, world } = scope;

  useEffect(() => {
    if (!open) return;
    const abort = new AbortController();
    setItems(null);
    setError(false);
    postJson<{items: Impact[]}>('/api/store/revision_impact', {
      source: { uri, revision, locator: locator || null }, scope: { sphere, project, world },
    }, abort.signal).then(result => {
      if (!abort.signal.aborted) setItems(result.items);
    }).catch(() => {
      if (!abort.signal.aborted) setError(true);
    });
    return () => abort.abort();
  }, [open, uri, locator, revision, sphere, project, world, refresh, retry]);

  return (
    <details className="mp-revision-impact" data-testid="revision-impact" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{t('Revision impact')}</summary>
      {open && !items && !error && <Skeleton label={t('Tracing revision impact…')} height="36px" />}
      {error && <p role="status">{t('Revision impact could not be loaded.')} <Button size="sm" label={t('Retry')} onClick={() => setRetry(retry + 1)} /></p>}
      {items?.length === 0 && <p className="fs-muted">{t('No dependent references were recorded for this revision.')}</p>}
      {!!items?.length && <ul className="mp-item__linklist">
        {items.map(({ reference, title, depth, via, via_title }) => (
          <li key={JSON.stringify(reference)}>
            <Link to={itemHref(reference.uri, scope, reference.locator, reference.revision)}>{title || reference.uri}</Link>
            {reference.locator && <span className="fs-muted">{readableLocator(reference.locator)}</span>}
            {depth === 1 ? <span className="fs-muted">{t('Direct dependency')}</span> : <>
              <span className="fs-muted">{t('{count} links via', { count: depth })}</span>
              <Link to={itemHref(via.uri, scope, via.locator, via.revision)}>{via_title || via.uri}</Link>
            </>}
          </li>
        ))}
      </ul>}
    </details>
  );
}
