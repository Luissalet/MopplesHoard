import { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router';
import { itemHref, loadItemPage, type ItemPage, type Scope } from '../adapters/mopple';
import { Known } from '../components/Known';
import { Proposals } from '../components/Proposals';
import { World } from '../components/World';
import { FamilyText } from '../components/FamilyLinks';
import { t } from '../i18n';
import { readableLocator } from '../lib/locator';
import { appName, kindName, plain, shortDay } from '../lib/names';
import { AddToReadingList } from './AddToReadingList';
import { OpenInApp } from './Item';
import { scopeLabel } from './ScopeSelect';

const LONG = 1400;

/** The item chosen in a list, beside it: what it says, what is known about it, and where to go on. */
export function Detail({ uri, locator, scope }: { uri: string; locator?: string; scope?: Scope | null }) {
  const location = useLocation();
  const [page, setPage] = useState<ItemPage | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'missing'>('loading');
  const [whole, setWhole] = useState(false);
  const [again, setAgain] = useState(0);

  useEffect(() => {
    const abort = new AbortController();
    setState('loading');
    setWhole(false);
    loadItemPage(uri, null, abort.signal, 'all', locator)
      .then((found) => {
        if (abort.signal.aborted) return;
        setPage(found);
        setState(found ? 'ready' : 'missing');
      })
      .catch(() => {
        if (!abort.signal.aborted) setState('missing');
      });
    return () => abort.abort();
  }, [uri, locator, again]);

  if (state === 'missing') return <div className="h-vacio" data-testid="detail" data-state="missing"><b>{t('Item not found')}</b></div>;
  if (!page) return <div className="mp-d__wait" data-testid="detail" data-state="loading" aria-busy><i className="h-esq" /><i className="h-esq" /><i className="h-esq" /></div>;

  const { card } = page;
  const revision = typeof page.meta.revision === 'string' ? page.meta.revision : page.revision || card.recordedFrom;
  const cited = locator ? page.fragments.find((f) => f.locator === locator) : undefined;
  const parts = cited ? [cited, ...page.fragments.filter((f) => f !== cited)] : page.fragments;
  const size = page.text.length + parts.reduce((sum, f) => sum + f.text.length, 0);
  const href = itemHref(card.uri, card.scope ?? scope, locator);
  return (
    <article className="mp-d" data-testid="detail" data-state="ready" aria-label={card.title}>
      <header className="mp-d__head">
        <h2>{card.title}</h2>
        <dl className="mp-d__of">
          <div><dt>{t('From')}</dt><dd>{appName(card.app)}, {kindName(card.kind).toLowerCase()}</dd></div>
          <div><dt>{t('Date')}</dt><dd>{shortDay(card.validFrom || card.recordedFrom)}</dd></div>
          {(card.scope.sphere !== 'personal' || card.scope.project) && <div><dt>{t('Sphere')}</dt><dd>{scopeLabel(card.scope)}</dd></div>}
        </dl>
        <div className="mp-d__do">
          <OpenInApp uri={card.uri} locator={locator ?? ''} app={card.app} />
          <Link className="fs-btn" data-size="sm" to={href} state={{ library: location.pathname + location.search }} data-testid="detail-open">{t('Open item')}</Link>
        </div>
      </header>
      <div className="mp-d__text" id="mp-detail-text" data-look="content" data-cut={(size > LONG && !whole) || undefined} key={card.uri + card.recordedFrom}>
        {page.text.trim() && <p data-proposal-path="text"><FamilyText text={plain(page.text)} scope={card.scope} /></p>}
        {parts.slice(0, whole ? undefined : 6).map((f) => (
          <section key={f.uri} aria-current={f === cited || undefined}>
            <small>{readableLocator(f.locator)}</small>
            <p><FamilyText text={plain(f.text)} scope={card.scope} /></p>
          </section>
        ))}
      </div>
      {size > LONG && <button type="button" className="h-btn h-btn-0 h-btn-s mp-d__more" onClick={() => setWhole(!whole)}>{t(whole ? 'Show less' : 'Read it all')}</button>}
      <Proposals uri={card.uri} root="#mp-detail-text" onApplied={() => setAgain((n) => n + 1)} />
      <Known uri={card.uri} title={card.title} textFrom="#mp-detail-text" />
      <World uri={card.uri} />
      <AddToReadingList key={`${card.uri}|${locator ?? ''}`} entry={{ uri: card.uri, title: card.title, scope: card.scope, locator, revision }} />
    </article>
  );
}
