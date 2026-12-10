import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { itemHref, postJson, type Scope } from '../adapters/mopple';
import type { ListReference } from '../adapters/readingLists';
import { Button, Skeleton } from '../components';
import { FamilyLink, FamilyText } from '../components/FamilyLinks';
import { t } from '../i18n';
import { readableLocator } from '../lib/locator';
import { AddToReadingList } from './AddToReadingList';

interface Preview extends ListReference {
  scope: Scope;
  app: string;
  excerpt: string;
  missing_locator: boolean;
  truncated: boolean;
}

export function ResultPreview({ id, uri, locator, scope, asOf, returnTo }: {
  id: string;
  uri: string;
  locator: string;
  scope: Scope | null;
  asOf: string;
  returnTo: string;
}) {
  const [reply, setReply] = useState<{item: Preview | null} | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const abort = new AbortController();
    setError(false);
    setReply(null);
    postJson<{item: Preview | null}>('/api/store/preview', { uri, locator: locator || null, scope, as_of: asOf || null }, abort.signal)
      .then(result => { if (!abort.signal.aborted) setReply(result); })
      .catch(() => { if (!abort.signal.aborted) setError(true); });
    return () => abort.abort();
  }, [uri, locator, scope, asOf, retry]);

  const item = reply?.item;
  const anchor = item?.locator ?? (locator || null);
  const itemLink = itemHref(uri, item?.scope ?? scope, anchor, item?.revision ?? undefined);
  const href = asOf ? `${itemLink}&as_of=${encodeURIComponent(asOf)}` : itemLink;
  return (
    <section id={id} className="mp-result-preview" aria-label={t('Preview')} data-testid="library-preview">
      {!reply && !error && <Skeleton label={t('Loading preview…')} height="52px" />}
      {error && <p role="status">{t('The preview could not be loaded.')} <Button size="sm" label={t('Retry')} onClick={() => setRetry(retry + 1)} /></p>}
      {reply && !item && <p className="fs-muted">{t('This source is unavailable in memory.')}</p>}
      {item && <>
        {item.locator && <p className="fs-muted">{readableLocator(item.locator)}</p>}
        {item.excerpt && <p className="mp-item__text" data-testid="preview-text">
          <FamilyText text={item.excerpt} scope={item.scope} />{item.truncated && '…'}
        </p>}
        {item.missing_locator
          ? <p className="fs-muted">{t('The cited passage is unavailable.')}</p>
          : !item.excerpt && <p className="fs-muted">{t('No excerpt is available.')}</p>}
        <AddToReadingList entry={{uri, title: item.title, scope: item.scope, locator: anchor, revision: item.revision}} />
      </>}
      <div className="mp-result-preview__links">
        <Link to={href} state={{library: returnTo}}>{t('Open item')}</Link>
        {item?.app !== 'mopple' && <FamilyLink uri={uri} locator={anchor} scope={scope}>{t('Open in its app')}</FamilyLink>}
      </div>
    </section>
  );
}
