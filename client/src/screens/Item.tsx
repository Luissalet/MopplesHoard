import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Check, Copy, ExternalLink, Link2 } from 'lucide-react';
import { Link, useLocation, useSearchParams } from 'react-router';
import { ALL_SCOPES, ScopeSelect, scopeLabel, scopeRequest, type ScopeFields } from './ScopeSelect';
import { Button, EmptyState, Skeleton } from '../components';
import {
  appOf,
  itemHref,
  loadItemPage,
  resolveOpen,
  scopeOfParams,
  type ItemLink,
  type ItemPage,
  type OpenTarget,
  type Scope,
  type ScopeMode,
} from '../adapters/mopple';
import { readableLocator } from '../lib/locator';
import { FamilyLink, FamilyText, useFamilyLinks } from '../components/FamilyLinks';
import { Known } from '../components/Known';
import { Proposals } from '../components/Proposals';
import { World } from '../components/World';
import { appName, kindName } from '../lib/names';
import { absoluteTime, relativeTime } from '../lib/time';
import { AddToReadingList } from './AddToReadingList';
import { CaptureNote, type Citation, type NoteDraft } from './CaptureNote';
import { ProjectReference } from './ProjectReference';
import { RelatedItems } from './RelatedItems';
import { RevisionLineage } from './RevisionLineage';
import { t, tn } from '../i18n';
import './item.css';

/** A metadata value as one line of text. */
export function metaText(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return JSON.stringify(value);
}

export const scopeText = scopeLabel;

function focusSection(id: string) {
  const section = document.getElementById(id);
  section?.focus({ preventScroll: true });
  section?.scrollIntoView?.({ block: 'center' });
}

function When({ label, stamp, testId }: { label: string; stamp: string; testId: string }) {
  if (!stamp) return null;
  return (
    <div>
      <dt>{label}</dt>
      <dd data-testid={testId}>
        <time dateTime={stamp} title={stamp}>
          {absoluteTime(stamp)}
        </time>
        <span className="fs-muted">{relativeTime(stamp)}</span>
      </dd>
    </div>
  );
}

function Links({ title, links, scope, testId }: { title: string; links: ItemLink[]; scope: Scope; testId: string }) {
  if (!links.length) return null;
  return (
    <section className="mp-item__links" data-testid={testId}>
      <h2>
        {title} <span className="fs-muted">({links.length})</span>
      </h2>
      <ul className="mp-item__linklist">
        {links.map((link) => (
          <li key={`${link.rel} ${link.uri}`}>
            <span className="mp-item__rel">{t(link.rel)}</span>
            {link.external ? (
              <FamilyLink uri={link.uri} scope={scope}>{link.title}</FamilyLink>
            ) : (
              <Link to={itemHref(link.uri, scope)} data-testid="item-link">
                {link.title}
              </Link>
            )}
            <span className="fs-muted">{[link.kind && kindName(link.kind).toLowerCase(), appName(link.app || appOf(link.uri))].filter(Boolean).join(', ')}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** «Open in its app»: where the hub says the owning app shows this item (its exact place or its home page). */
export function OpenInApp({ uri, locator, app }: { uri: string; locator: string; app: string }) {
  const [target, setTarget] = useState<OpenTarget | null>(null);
  useEffect(() => {
    if (app === 'mopple') return;
    const abort = new AbortController();
    setTarget(null);
    resolveOpen(uri, locator, abort.signal)
      .then(setTarget)
      .catch(() => setTarget({ ok: false, url: '', app, appName: '', exact: false, state: '', reason: 'error' }));
    return () => abort.abort();
  }, [uri, locator, app]);
  if (app === 'mopple') return null;
  if (!target) return <Button size="sm" icon={ExternalLink} label={t('Open in its app')} loading disabled testId="item-open" />;
  if (!target.ok) {
    return (
      <span className="mp-item__open-off" data-testid="item-open-off" title={target.reason}>
        <Button size="sm" icon={ExternalLink} label={t('Open in its app')} disabled testId="item-open" />
        <small className="fs-muted">{t('The Hub does not say where to open it.')}</small>
      </span>
    );
  }
  return (
    <span className="mp-item__open">
      <a className="fs-btn" data-size="sm" href={target.url} target="_blank" rel="noopener noreferrer" data-testid="item-open-link" data-exact={target.exact || undefined}>
        <ExternalLink size={14} aria-hidden />
        {t('Open in {app}', { app: target.appName || target.app || app })}
      </a>
      {!target.exact && <small className="fs-muted">{t('its home page: the app has no address for this item')}</small>}
      {target.state && target.state !== 'running' && <small className="fs-muted">{t('the app is not running')}</small>}
    </span>
  );
}

function CopyUri({ uri }: { uri: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(uri);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      window.prompt(t('Copy the URI'), uri);
    }
  }
  return (
    <>
      <Button size="sm" icon={copied ? Check : Copy} label={copied ? t('Copied') : t('Copy address')} onClick={() => void copy()} testId="item-copy" />
      <span className="mp-sr" role="status">{copied ? t('Address copied') : ''}</span>
    </>
  );
}

function ScopePicker({ initial, onPick }: { initial: ScopeFields; onPick: (value: ScopeFields) => void }) {
  const [scope, setScope] = useState(initial);
  function submit(event: FormEvent) {
    event.preventDefault();
    onPick(scope);
  }
  return (
    <form className="mp-filters" onSubmit={submit} data-testid="item-scope">
      <ScopeSelect value={scope} onChange={setScope} prefix="item-scope" />
      <Button type="submit" label={t('Look in this scope')} testId="item-scope-go" />
    </form>
  );
}

/**
 * The page of one item of the memory, at `/item?uri=…[&locator=…][&sphere=…&project=…&world=…]`: what it is,
 * where it comes from, its dates and metadata, its text and fragments (with `locator` the page scrolls to that
 * fragment), the links it has in its scope, and a way to open it in the app that owns it. Any `hoard://` URI the
 * memory holds has this address, so the family can open here what its own app cannot.
 */
export function ItemScreen() {
  const origin = useLocation().state;
  const returnToLibrary = origin?.library ?? '/library';
  const [params, setParams] = useSearchParams();
  const uri = params.get('uri') ?? '';
  const locator = params.get('locator') ?? '';
  const asOf = params.get('as_of') ?? '';
  const revision = params.get('revision') ?? '';
  const scopeKey = `${params.get('sphere') ?? ''}|${params.get('project') ?? ''}|${params.get('world') ?? ''}`;
  const scope = scopeOfParams(params);
  const mode = params.get('scope_mode') as ScopeMode | null;
  const scopeMode = mode ?? (params.has('sphere') || params.has('project') || params.has('world') ? undefined : 'all');
  const initial = scopeMode === 'all' ? ALL_SCOPES : { ...scope, project: scope.project ?? '', world: scope.world ?? '' };
  const [page, setPage] = useState<ItemPage | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'missing' | 'error'>('loading');
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [relatedCount, setRelatedCount] = useState(0);
  const [draft, setDraft] = useState<NoteDraft | null>(null);
  const draftBox = useRef<HTMLDivElement>(null);
  const headerRef = useRef<HTMLElement>(null);
  const fragmentRefs = useRef<Record<string, HTMLLIElement | null>>({});
  const linksRef = useFamilyLinks();

  useEffect(() => {
    if (!uri) {
      setState('missing');
      return;
    }
    const abort = new AbortController();
    setState('loading');
    setRelatedCount(0);
    setDraft(null);
    loadItemPage(uri, scopeMode === 'all' ? null : scope, abort.signal, scopeMode, locator, asOf)
      .then((found) => {
        if (abort.signal.aborted) return;
        setPage(found);
        setState(found ? 'ready' : 'missing');
      })
      .catch((err) => {
        if (abort.signal.aborted) return;
        setError(err instanceof Error ? err.message : String(err));
        setState('error');
      });
    return () => abort.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [uri, scopeKey, scopeMode, locator, asOf, retry]);

  const current = page?.fragments.find((f) => f.locator === locator) ?? null;
  const pageRevision = metaText(page?.meta.revision) || page?.revision || page?.card.recordedFrom;
  const viewingOldRevision = Boolean(revision && revision !== pageRevision);
  useEffect(() => {
    if (state !== 'ready') return;
    const element = (!viewingOldRevision && current && fragmentRefs.current[current.locator]) || headerRef.current;
    if (!element) return;
    element.scrollIntoView?.({ block: current && !viewingOldRevision ? 'center' : 'nearest' });
    element.focus({ preventScroll: true });
    element.setAttribute('data-hoard-arrived', '');
    const timer = window.setTimeout(() => element.removeAttribute('data-hoard-arrived'), 4000);
    return () => {
      window.clearTimeout(timer);
      element.removeAttribute('data-hoard-arrived');
    };
  }, [state, current, page, viewingOldRevision]);

  useEffect(() => {
    if (!draft) return;
    draftBox.current?.querySelector('input')?.focus({ preventScroll: true });
    draftBox.current?.scrollIntoView?.({ block: 'center' });
  }, [draft]);

  function withParams(patch: Record<string, string | null>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(patch)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setParams(next);
  }

  const picker = <ScopePicker key={`${scopeKey}|${scopeMode}`} initial={initial} onPick={fields => {
    const selection = scopeRequest(fields);
    withParams({ sphere: selection.scope?.sphere ?? null, project: selection.scope?.project ?? null,
      world: selection.scope?.world ?? null, scope_mode: selection.scopeMode ?? null });
  }} />;

  if (state === 'loading') {
    return (
      <section className="mp-screen" data-testid="item" data-state="loading">
        <Skeleton label={t('Loading the item')} height="64px" radius="panel" count={3} />
      </section>
    );
  }
  if (state === 'error') {
    return (
      <section className="mp-screen" data-testid="item" data-state="error">
        <EmptyState tone="error" title={t('The item could not be read')} body={error}
          primaryAction={{ label: t('Try again'), onClick: () => setRetry(retry + 1) }} />
      </section>
    );
  }
  if (state === 'missing' || !page) {
    const missingBody = scopeMode === 'all'
      ? t('There is no visible item at this URI.')
      : t('The memory has nothing visible at this URI in {scope}. It may live in another scope, be hidden or no longer valid.', { scope: scopeText(scope) });
    return (
      <section className="mp-screen" data-testid="item" data-state="missing">
        <header className="mp-screen__head">
          <h1 className="hoard-display">{t('Item')}</h1>
        </header>
        <EmptyState
          title={uri ? t('Item not found') : t('No item named')}
          body={uri ? missingBody : t('Open an item from the Library or from News.')}
        />
        {uri && <code className="mp-item__uri" data-testid="item-uri">{uri}</code>}
        {uri && picker}
        <Link to={returnToLibrary}>{t('Back to Library')}</Link>
      </section>
    );
  }

  const { card } = page;
  const currentRevision = pageRevision || '';
  const citation = page.source && typeof page.source === 'object' && 'kind' in page.source
    && page.source.kind === 'citation' ? page.source as Citation : null;

  function draftFrom(text: string, anchor?: string) {
    setDraft({
      title: anchor ? `${card.title}, ${readableLocator(anchor)}` : card.title,
      text,
      source: { kind: 'citation', uri: card.uri, locator: anchor ?? null, revision: currentRevision, scope: card.scope },
    });
  }

  const metaEntries = Object.entries(page.meta).filter(([key, v]) => key !== 'indexed' && metaText(v) !== '' && metaText(v) !== '[]');
  return (
    <section key={`${card.uri}|${page.revision}`} ref={linksRef} className="mp-item" data-testid="item" data-state="ready">
      <div className="mp-item__main">
        <header className="mp-item__head" tabIndex={-1} ref={headerRef}>
          <p className="mp-sr" role="status">{t('Opened from the family: {title}', { title: card.title })}</p>
          <p className="mp-item__crumbs">
            <Link to={returnToLibrary}>{t(returnToLibrary.startsWith('/recent') ? 'News' : 'Library')}</Link>
            {origin?.readingList && <> / <Link to={origin.readingList}>{origin.readingListName || t('Reading list')}</Link></>}
          </p>
          <h1 data-testid="item-title" data-proposal-path="title">{card.title}</h1>
          <p className="mp-item__of">
            <span data-testid="item-app">{appName(card.app)}</span>, <span data-testid="item-kind">{kindName(card.kind).toLowerCase()}</span>, <span data-testid="item-scope-chip">{scopeText(card.scope)}</span>
            <span className="mp-sr" data-change={card.change} data-testid="item-change">{card.change === 'new' ? t('New') : t('Changed')}</span>
          </p>
        {page.scopeInferred && (
          <p className="fs-notice" data-tone="info" role="status" data-testid="item-scope-inferred">
            {t('Shown in the scope where it lives: {scope}', { scope: scopeText(card.scope) })}
          </p>
        )}
        {viewingOldRevision && (
          <p className="fs-notice" data-tone="warning" role="status" data-testid="item-revision-warning">
            {t('Revision {revision} is unavailable in memory.', { revision })}{' '}
            <Link to={itemHref(card.uri, card.scope, locator, currentRevision)}>{t('Open current revision')}</Link>
          </p>
        )}
          <div className="mp-item__actions">
          {!viewingOldRevision && <OpenInApp uri={card.uri} locator={locator} app={card.app} />}
          <CopyUri uri={card.uri} />
          {!viewingOldRevision && <Button size="sm" label={t('Save as note')}
            onClick={() => draftFrom(current?.text ?? page.text, current?.locator)} />}
          <a href="#revision-links" onClick={(event) => {
            event.preventDefault();
            focusSection('revision-links');
          }}>{t('Revision links')}</a>
          <Link to={`/impact?uri=${encodeURIComponent(card.uri)}`} data-testid="item-impact">{t('What depends on this')}</Link>
          {relatedCount > 0 && <a href="#related-in-family" onClick={(event) => {
            event.preventDefault();
            focusSection('related-in-family');
          }}>{t('Related ({n})', { n: relatedCount })}</a>}
          </div>
        </header>

        {draft && <div ref={draftBox} data-testid="item-note-draft">
          <CaptureNote key={draft.source.locator ?? ''} draft={draft} />
        </div>}
        <Proposals uri={card.uri} root=".mp-item__main" onApplied={() => setRetry((n) => n + 1)} />
        <div id="mp-item-text" data-look="content">
      {!viewingOldRevision && page.text.trim() && (
        <section data-testid="item-text">
          <p className="mp-item__text" data-proposal-path="text"><FamilyText text={page.text} scope={card.scope} /></p>
        </section>
      )}

      {citation && typeof citation.uri === 'string' && (
        <p data-testid="item-citation">
          {t('Source')}: <Link to={itemHref(citation.uri, citation.scope, citation.locator, citation.revision ?? undefined)}>
            {t('Open cited source')}{citation.locator && ` (${readableLocator(citation.locator)})`}
          </Link>
          {appOf(citation.uri) !== 'mopple' && <>, <FamilyLink uri={citation.uri} locator={citation.locator}>
            {t('Open in its app')}
          </FamilyLink></>}
        </p>
      )}
      {typeof page.source === 'string' && page.source !== card.uri && page.source.startsWith('hoard://') && (
        <p>{t('Source')}: <FamilyLink uri={page.source}>{page.source}</FamilyLink></p>
      )}
      {!viewingOldRevision && locator && !current && (
        <p className="fs-notice" data-tone="warning" role="status" data-testid="item-locator-missing">
          {t('No fragment here has the locator “{locator}”.', { locator: readableLocator(locator) })}
        </p>
      )}
      {!viewingOldRevision && page.fragments.length > 0 && (
        <section data-testid="item-fragments">
          <h2>
            {t('Fragments')}{' '}
            <span className="fs-muted">
              {page.fragmentCount > page.fragments.length
                ? t('({shown} of {total})', { shown: page.fragments.length, total: page.fragmentCount })
                : `(${page.fragmentCount})`}
            </span>
          </h2>
          <ol className="mp-item__fragments">
            {page.fragments.map((fragment) => (
              <li
                key={fragment.uri}
                id={`fragment-${fragment.ordinal}`}
                ref={(el) => {
                  fragmentRefs.current[fragment.locator] = el;
                }}
                tabIndex={-1}
                className="mp-fragment"
                data-current={fragment.locator === locator || undefined}
                aria-current={fragment.locator === locator ? 'location' : undefined}
                data-testid="item-fragment"
              >
                <div className="mp-fragment__head">
                  <Link
                    to={itemHref(card.uri, card.scope, fragment.locator)}
                    replace
                    className="mp-fragment__locator"
                    title={fragment.locator}
                    data-testid="item-fragment-link"
                  >
                    <Link2 size={13} aria-hidden />
                    {readableLocator(fragment.locator) || t('fragment {n}', { n: fragment.ordinal + 1 })}
                  </Link>
                  <Button size="sm" variant="ghost" label={t('Save as note')}
                    onClick={() => draftFrom(fragment.text, fragment.locator)} />
                </div>
                <p className="mp-fragment__text"><FamilyText text={fragment.text} scope={card.scope} /></p>
              </li>
            ))}
          </ol>
        </section>
      )}
        </div>
      <Links title={t('Links to')} links={page.outgoing} scope={card.scope} testId="item-outgoing" />
      <Links title={t('Linked from')} links={page.incoming} scope={card.scope} testId="item-incoming" />
      <RevisionLineage key={`${card.uri}|${revision}|${scopeKey}`} uri={card.uri} scope={card.scope}
        locator={locator} revision={revision} currentRevision={currentRevision} />
        <RelatedItems key={`${card.uri}|${scopeKey}`} uri={card.uri} scope={card.scope} onCount={setRelatedCount} />
      </div>
      <aside className="h-panel mp-item__side">
        <Known uri={card.uri} title={card.title} textFrom="#mp-item-text" parts="differs,facts,names,ahead,notes" />
        <World uri={card.uri} />
        <section className="mp-item__data">
          <h2>{t('Data')}</h2>
          <dl className="mp-kv" data-testid="item-dates">
        <When label={t('Valid from')} stamp={card.validFrom} testId="item-valid-from" />
        <When label={t('Valid until')} stamp={card.validTo} testId="item-valid-to" />
        <When label={t('Recorded')} stamp={card.recordedFrom} testId="item-recorded" />
        {card.createdAt !== card.recordedFrom && <When label={t('First recorded')} stamp={card.createdAt} testId="item-created" />}
        {card.byApp && card.byApp !== card.app && (
          <div>
            <dt>{t('Written by')}</dt>
            <dd>{card.byApp}</dd>
          </div>
        )}
          </dl>
          {metaEntries.length > 0 && (
            <dl className="mp-kv" data-testid="item-meta">
            {metaEntries.map(([key, value]) => (
              <div key={key}>
                <dt>{t(key)}</dt>
                <dd>{metaText(value)}</dd>
              </div>
            ))}
            </dl>
          )}
          {page.factCount > 0 && (
            <p className="fs-muted" data-testid="item-facts">
              {tn(page.factCount, '{n} dated fact about this item', '{n} dated facts about this item')}
            </p>
          )}
          <code className="mp-item__uri" data-testid="item-uri">{card.uri}</code>
        </section>
        <section className="mp-item__data">
          <h2>{t('Take it to')}</h2>
        <AddToReadingList key={`${card.uri}|${locator}|${revision}`} entry={{
          uri: card.uri, title: card.title, scope: card.scope, locator, revision: revision || currentRevision,
        }} />
        {!viewingOldRevision && <ProjectReference key={`${card.uri}|${locator}|${scopeKey}`}
          uri={card.uri} locator={locator} scope={card.scope} />}
          <details><summary>{t('See it from another scope')}</summary>{picker}</details>
        </section>
      </aside>
    </section>
  );
}
