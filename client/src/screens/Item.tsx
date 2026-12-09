import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Check, Copy, ExternalLink, Link2 } from 'lucide-react';
import { Link, useSearchParams } from 'react-router';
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
  type Sphere,
} from '../adapters/mopple';
import { readableLocator } from '../lib/locator';
import { useFamilyLinks } from '../components/FamilyLinks';
import { absoluteTime, relativeTime } from '../lib/time';
import { t, tn } from '../i18n';
import './item.css';

const SPHERES: Sphere[] = ['personal', 'work', 'freelance'];

/** A metadata value as one line of text. */
export function metaText(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return JSON.stringify(value);
}

/** "personal", "work · project p1", "personal · world w1". */
export function scopeText(scope: Scope): string {
  return [t(scope.sphere), scope.project && `${t('project')} ${scope.project}`, scope.world && `${t('world')} ${scope.world}`]
    .filter(Boolean)
    .join(' · ');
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
        <span className="fs-muted"> · {relativeTime(stamp)}</span>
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
            <span className="fs-chip">{link.rel}</span>
            {link.external ? (
              <span className="mp-item__external" title={t('Not in this scope of the memory')}>
                {link.title}
              </span>
            ) : (
              <Link to={itemHref(link.uri, scope)} data-testid="item-link">
                {link.title}
              </Link>
            )}
            <span className="fs-muted">{link.kind ? `${t(link.kind)} · ` : ''}{link.app || appOf(link.uri)}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** «Open in its app»: where the hub says the owning app shows this item (its exact place or its home page). */
function OpenInApp({ uri, locator, app }: { uri: string; locator: string; app: string }) {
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
      <Button size="sm" icon={copied ? Check : Copy} label={copied ? t('Copied') : t('Copy URI')} onClick={() => void copy()} testId="item-copy" />
      <span className="mp-sr" role="status">{copied ? t('URI copied') : ''}</span>
    </>
  );
}

/** Asks again in another scope: the page shows an item only in the scope it lives in. */
function ScopePicker({ scope, onPick }: { scope: Scope; onPick: (scope: Scope) => void }) {
  const [sphere, setSphere] = useState<Sphere>(scope.sphere);
  const [project, setProject] = useState(scope.project ?? '');
  const [world, setWorld] = useState(scope.world ?? '');
  function submit(event: FormEvent) {
    event.preventDefault();
    onPick({ sphere, project: project.trim() || null, world: world.trim() || null });
  }
  return (
    <form className="mp-filters" onSubmit={submit} data-testid="item-scope">
      <label>
        <span>{t('Sphere')}</span>
        <select value={sphere} onChange={(e) => setSphere(e.target.value as Sphere)} data-testid="item-scope-sphere">
          {SPHERES.map((k) => (
            <option key={k} value={k}>{t(k)}</option>
          ))}
        </select>
      </label>
      <label>
        <span>{t('Project')}</span>
        <input value={project} onChange={(e) => setProject(e.target.value)} data-testid="item-scope-project" />
      </label>
      <label>
        <span>{t('World')}</span>
        <input value={world} onChange={(e) => setWorld(e.target.value)} data-testid="item-scope-world" />
      </label>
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
  const [params, setParams] = useSearchParams();
  const uri = params.get('uri') ?? '';
  const locator = params.get('locator') ?? '';
  const scopeKey = `${params.get('sphere') ?? ''}|${params.get('project') ?? ''}|${params.get('world') ?? ''}`;
  const scope = scopeOfParams(params);
  const [page, setPage] = useState<ItemPage | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'missing' | 'error'>('loading');
  const [error, setError] = useState('');
  const fragmentRefs = useRef<Record<string, HTMLLIElement | null>>({});
  const linksRef = useFamilyLinks();

  useEffect(() => {
    if (!uri) {
      setState('missing');
      return;
    }
    const abort = new AbortController();
    setState('loading');
    loadItemPage(uri, scope, abort.signal)
      .then((found) => {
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
  }, [uri, scopeKey]);

  const current = page?.fragments.find((f) => f.locator === locator) ?? null;
  useEffect(() => {
    if (state !== 'ready' || !current) return;
    const el = fragmentRefs.current[current.locator];
    if (el) {
      el.scrollIntoView?.({ block: 'center' });
      el.focus({ preventScroll: true });
    }
  }, [state, current]);

  function withParams(patch: Record<string, string | null>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(patch)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setParams(next);
  }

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
        <EmptyState tone="error" title={t('The item could not be read')} body={error} />
      </section>
    );
  }
  if (state === 'missing' || !page) {
    return (
      <section className="mp-screen" data-testid="item" data-state="missing">
        <header className="mp-screen__head">
          <h1 className="hoard-display">{t('Item')}</h1>
        </header>
        <EmptyState
          title={uri ? t('Not in this scope') : t('No item named')}
          body={uri ? t('The memory has nothing visible at this URI in {scope}. It may live in another scope, be hidden or no longer valid.', { scope: scopeText(scope) }) : t('Open an item from the Library or from News.')}
        />
        {uri && <code className="mp-item__uri" data-testid="item-uri">{uri}</code>}
        {uri && <ScopePicker scope={scope} onPick={(sc) => withParams({ sphere: sc.sphere === 'personal' ? null : sc.sphere, project: sc.project, world: sc.world })} />}
      </section>
    );
  }

  const { card } = page;
  const metaEntries = Object.entries(page.meta).filter(([, v]) => metaText(v) !== '');
  return (
    <section key={`${card.uri}|${page.revision}`} ref={linksRef} className="mp-screen mp-item" data-testid="item" data-state="ready">
      <header className="mp-item__head">
        <p className="mp-item__crumbs fs-muted">
          <Link to="/library">{t('Library')}</Link> / <Link to="/recent">{t('News')}</Link>
        </p>
        <h1 className="hoard-display" data-testid="item-title">{card.title}</h1>
        <p className="mp-item__chips">
          <span className="fs-chip" data-testid="item-kind">{t(card.kind)}</span>
          <span className="fs-chip" data-testid="item-app">{card.app}</span>
          <span className="fs-chip" data-testid="item-scope-chip">{scopeText(card.scope)}</span>
          <span className="fs-chip mp-change" data-change={card.change} data-testid="item-change">
            {card.change === 'new' ? t('New') : t('Changed')}
          </span>
        </p>
        <code className="mp-item__uri" data-testid="item-uri">{card.uri}</code>
        {page.scopeInferred && (
          <p className="fs-notice" data-tone="info" role="status" data-testid="item-scope-inferred">
            {t('Shown in the scope where it lives: {scope}', { scope: scopeText(card.scope) })}
          </p>
        )}
        <div className="mp-item__actions">
          <OpenInApp uri={card.uri} locator={locator} app={card.app} />
          <CopyUri uri={card.uri} />
        </div>
      </header>

      <dl className="mp-kv mp-item__dates" data-testid="item-dates">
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
        <section data-testid="item-meta">
          <h2>{t('Metadata')}</h2>
          <dl className="mp-kv">
            {metaEntries.map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{metaText(value)}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}

      {page.text.trim() && (
        <section data-testid="item-text">
          <h2>{t('Text')}</h2>
          <p className="mp-item__text">{page.text}</p>
        </section>
      )}

      {page.fragments.length > 0 && (
        <section data-testid="item-fragments">
          <h2>
            {t('Fragments')}{' '}
            <span className="fs-muted">
              {page.fragmentCount > page.fragments.length
                ? t('({shown} of {total})', { shown: page.fragments.length, total: page.fragmentCount })
                : `(${page.fragmentCount})`}
            </span>
          </h2>
          {locator && !current && (
            <p className="fs-notice" data-tone="warning" data-testid="item-locator-missing">
              {t('No fragment here has the locator “{locator}”.', { locator })}
            </p>
          )}
          <ol className="mp-item__fragments">
            {page.fragments.map((fragment) => (
              <li
                key={fragment.uri}
                id={`fragment-${fragment.ordinal}`}
                ref={(el) => {
                  fragmentRefs.current[fragment.locator] = el;
                }}
                tabIndex={-1}
                className="mp-fragment hoard-card"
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
                </div>
                <p className="mp-fragment__text">{fragment.text}</p>
              </li>
            ))}
          </ol>
        </section>
      )}

      <Links title={t('Links to')} links={page.outgoing} scope={card.scope} testId="item-outgoing" />
      <Links title={t('Linked from')} links={page.incoming} scope={card.scope} testId="item-incoming" />
      {page.factCount > 0 && (
        <p className="fs-muted" data-testid="item-facts">
          {tn(page.factCount, '{n} dated fact about this item', '{n} dated facts about this item')}
        </p>
      )}
    </section>
  );
}
