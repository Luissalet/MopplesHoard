import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { ChevronLeft, ChevronRight, Search } from 'lucide-react';
import { Button, EmptyState, Skeleton } from '../components';
import {
  appOf,
  recall,
  type Granularity,
  type Match,
  type Order,
  type RecallHit,
  type RecallQuery,
  type RecallResult,
  type Sphere,
} from '../adapters/mopple';
import { readableLocator } from '../lib/locator';
import { t, tn } from '../i18n';
import './library.css';

const KINDS = ['note', 'document', 'entity', 'item'];
const SPHERES: Sphere[] = ['personal', 'work', 'freelance'];
const MATCHES: { value: Match; label: string }[] = [
  { value: 'any', label: 'Any word' },
  { value: 'all', label: 'All the words' },
  { value: 'text', label: 'Only with the text' },
];
const ORDERS: { value: Order; label: string }[] = [
  { value: 'relevance', label: 'Relevance' },
  { value: 'recent', label: 'Most recent' },
];
const PER_DOCUMENT = [1, 2, 3, 5];
export const PAGE_SIZE = 20;

/** The signals that put a hit in the list, from the store's `why`. */
export function whyText(why: Record<string, unknown>): string {
  const signals = Array.isArray(why.signals) ? why.signals : [];
  const names = signals
    .map((sig) => (sig && typeof sig === 'object' ? String((sig as Record<string, unknown>).kind ?? (sig as Record<string, unknown>).signal ?? '') : String(sig)))
    .filter(Boolean);
  return [...new Set(names)].join(' · ');
}

/** "1–20 of 153": the slice on screen and the size of the whole list. */
export function rangeText(offset: number, shown: number, total: number): string {
  if (total === 0 || shown === 0) return tn(total, '{n} result', '{n} results');
  return t('{from}–{to} of {total}', { from: offset + 1, to: offset + shown, total });
}

/**
 * A segmented choice that behaves like a radio group: Tab reaches the
 * checked option, arrow keys move between options.
 */
function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
  testId,
}: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
  testId: string;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  function onKey(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const step = event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1 : event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = (index + step + options.length) % options.length;
    onChange(options[next].value);
    refs.current[next]?.focus();
  }
  return (
    <div className="fs-seg mp-seg" role="radiogroup" aria-label={label} data-testid={testId}>
      {options.map((option, index) => (
        <button
          key={option.value}
          ref={(el) => {
            refs.current[index] = el;
          }}
          type="button"
          role="radio"
          aria-checked={value === option.value}
          tabIndex={value === option.value ? 0 : -1}
          onClick={() => onChange(option.value)}
          onKeyDown={(event) => onKey(event, index)}
          data-testid={`${testId}-${option.value}`}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

function AlsoIn({ hit }: { hit: RecallHit }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  if (!hit.alsoIn.length) return null;
  return (
    <div className="mp-alsoin">
      <button
        type="button"
        className="mp-alsoin__toggle"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen(!open)}
        data-testid="library-alsoin-toggle"
      >
        <ChevronRight size={14} aria-hidden className="mp-alsoin__chevron" />
        {tn(hit.alsoIn.length, 'Also in {n} document', 'Also in {n} documents')}
      </button>
      {open && (
        <ul id={id} className="mp-alsoin__list" data-testid="library-alsoin">
          {hit.alsoIn.map((other) => (
            <li key={`${other.uri} ${other.chunkUri}`}>
              <span className="mp-alsoin__title">{other.title}</span>
              {other.locator && (
                <span className="fs-muted" title={other.locator}>
                  {' · '}
                  {readableLocator(other.locator)}
                </span>
              )}
              <code className="mp-alsoin__uri">{other.uri}</code>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Hit({ hit, passages }: { hit: RecallHit; passages: boolean }) {
  const locator = readableLocator(hit.locator);
  const why = whyText(hit.why);
  return (
    <li className="mp-hit hoard-card" data-testid="library-hit" data-granularity={passages ? 'passage' : 'document'}>
      <div className="mp-hit__head">
        <strong>{hit.title}</strong>
        <span className="fs-chip">{t(hit.kind)}</span>
        <span className="fs-muted">{hit.byApp || appOf(hit.uri)}</span>
      </div>
      {passages ? (
        <>
          {hit.snippet && <blockquote className="mp-hit__passage" data-testid="library-passage">{hit.snippet}</blockquote>}
          <p className="mp-hit__meta fs-muted">
            {locator && (
              <span className="mp-hit__locator" title={hit.locator} data-testid="library-locator">
                {locator}
              </span>
            )}
            {locator && ' · '}
            <code>{hit.uri}</code>
            {why && ` · ${t('why')}: ${why}`}
          </p>
          <AlsoIn hit={hit} />
        </>
      ) : (
        <>
          {hit.snippet && <p className="mp-hit__snippet">{hit.snippet}</p>}
          <p className="mp-hit__meta fs-muted">
            <code>{hit.uri}</code>
            {locator && (
              <>
                {' · '}
                <span title={hit.locator}>{locator}</span>
              </>
            )}
            {why && ` · ${t('why')}: ${why}`}
          </p>
        </>
      )}
    </li>
  );
}

/**
 * Library: one search over everything the store holds, by document or by
 * passage, narrowed by type, scope (sphere, project, world), the app that
 * wrote it, and a date (what was valid then). It asks the store for the
 * paged answer (`match`, `order`, `offset`), so the list has an exact
 * total and pages without gaps. Backed by `POST /api/store/recall`.
 */
export function LibraryScreen() {
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('');
  const [sphere, setSphere] = useState<Sphere>('personal');
  const [project, setProject] = useState('');
  const [world, setWorld] = useState('');
  const [app, setApp] = useState('');
  const [asOf, setAsOf] = useState('');
  const [granularity, setGranularity] = useState<Granularity>('document');
  const [match, setMatch] = useState<Match>('any');
  const [order, setOrder] = useState<Order>('relevance');
  const [perDocument, setPerDocument] = useState(2);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<RecallResult | null>(null);
  const [asked, setAsked] = useState<RecallQuery | null>(null);
  const [seenKinds, setSeenKinds] = useState<string[]>([]);
  const [seenApps, setSeenApps] = useState<string[]>([]);
  const latest = useRef(0);
  const summaryRef = useRef<HTMLParagraphElement>(null);
  const focusSummary = useRef(false);
  const appListId = useId();

  async function run(q: RecallQuery) {
    const ticket = ++latest.current;
    setAsked(q);
    setBusy(true);
    setError('');
    try {
      const answer = await recall(q);
      if (ticket !== latest.current) return;
      setResult(answer);
      const kinds = answer.hits.map((h) => h.kind).filter((k) => k && !KINDS.includes(k));
      const apps = answer.hits.map((h) => h.byApp || appOf(h.uri)).filter(Boolean);
      setSeenKinds((prev) => [...new Set([...prev, ...kinds])].sort());
      setSeenApps((prev) => [...new Set([...prev, ...apps])].sort());
    } catch (err) {
      if (ticket !== latest.current) return;
      setResult(null);
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (ticket === latest.current) setBusy(false);
    }
  }

  function fromForm(): RecallQuery {
    return {
      query: query.trim(),
      kinds: kind ? [kind] : [],
      scope: { sphere, project: project.trim() || null, world: world.trim() || null },
      sourceApp: app,
      asOf,
      limit: PAGE_SIZE,
      granularity,
      perDocument: granularity === 'passage' ? perDocument : undefined,
      match,
      order,
      offset: 0,
    };
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!query.trim()) return;
    void run(fromForm());
  }

  /** A view option changed after a search: ask again from the first page. */
  function rerun(patch: Partial<RecallQuery>) {
    if (!asked) return;
    const next = { ...asked, ...patch, offset: 0 };
    if (next.granularity !== 'passage') next.perDocument = undefined;
    void run(next);
  }

  function page(step: 1 | -1) {
    if (!asked || !result) return;
    focusSummary.current = true;
    void run({ ...asked, offset: Math.max(0, result.offset + step * PAGE_SIZE) });
  }

  useEffect(() => {
    if (!busy && focusSummary.current) {
      focusSummary.current = false;
      summaryRef.current?.focus();
    }
  }, [busy, result]);

  const passages = (result?.granularity ?? granularity) === 'passage';
  const kindOptions = [...KINDS, ...seenKinds];
  const pager =
    result && result.paged && result.total !== null && (result.offset > 0 || result.hasMore) ? (
      <nav className="mp-pager" aria-label={t('Pages')} data-testid="library-pager">
        <Button
          size="sm"
          icon={ChevronLeft}
          label={t('Previous')}
          disabled={busy || result.offset === 0}
          onClick={() => page(-1)}
          testId="library-prev"
        />
        <span className="fs-muted" aria-hidden>
          {rangeText(result.offset, result.hits.length, result.total)}
        </span>
        <Button
          size="sm"
          icon={ChevronRight}
          iconPosition="right"
          label={t('Next')}
          disabled={busy || !result.hasMore}
          onClick={() => page(1)}
          testId="library-next"
        />
      </nav>
    ) : null;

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
            {kindOptions.map((k) => (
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
          <input value={app} onChange={(e) => setApp(e.target.value)} placeholder="mopple" list={appListId} data-testid="library-app" />
          <datalist id={appListId}>
            {seenApps.map((a) => (
              <option key={a} value={a} />
            ))}
          </datalist>
        </label>
        <label>
          <span>{t('Valid on')}</span>
          <input type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} data-testid="library-asof" />
        </label>
        <Button type="submit" variant="primary" icon={Search} label={t('Search')} loading={busy} disabled={!query.trim()} testId="library-submit" />
      </form>

      <div className="mp-view" data-testid="library-view">
        <Segmented
          label={t('Search by')}
          value={granularity}
          options={[
            { value: 'document', label: t('Documents') },
            { value: 'passage', label: t('Passages') },
          ]}
          onChange={(value) => {
            setGranularity(value);
            rerun({ granularity: value, perDocument: value === 'passage' ? perDocument : undefined });
          }}
          testId="library-granularity"
        />
        <label>
          <span>{t('Match')}</span>
          <select
            value={match}
            onChange={(e) => {
              const value = e.target.value as Match;
              setMatch(value);
              rerun({ match: value });
            }}
            data-testid="library-match"
          >
            {MATCHES.map((m) => (
              <option key={m.value} value={m.value}>{t(m.label)}</option>
            ))}
          </select>
        </label>
        <label>
          <span>{t('Order')}</span>
          <select
            value={order}
            onChange={(e) => {
              const value = e.target.value as Order;
              setOrder(value);
              rerun({ order: value });
            }}
            data-testid="library-order"
          >
            {ORDERS.map((o) => (
              <option key={o.value} value={o.value}>{t(o.label)}</option>
            ))}
          </select>
        </label>
        {granularity === 'passage' && (
          <label>
            <span>{t('Per document')}</span>
            <select
              value={perDocument}
              onChange={(e) => {
                const value = Number(e.target.value);
                setPerDocument(value);
                rerun({ perDocument: value });
              }}
              data-testid="library-per-document"
            >
              {PER_DOCUMENT.map((n) => (
                <option key={n} value={n}>{tn(n, '{n} passage', '{n} passages')}</option>
              ))}
            </select>
          </label>
        )}
      </div>

      {error && (
        <div data-testid="library-error">
          <EmptyState
            tone="error"
            title={t('The search failed')}
            body={error}
            primaryAction={asked ? { label: t('Try again'), onClick: () => void run(asked) } : undefined}
          />
        </div>
      )}

      {!result && !error && busy && <Skeleton label={t('Searching the library')} height="72px" radius="panel" count={4} />}

      {!result && !error && !busy && <EmptyState title={t('Nothing searched yet')} body={t('Write a query and press Search.')} />}

      {result && (
        <div className="mp-results" data-testid="library-results" aria-busy={busy || undefined} data-busy={busy || undefined}>
          <p className="fs-muted mp-results__summary" data-testid="library-mode" ref={summaryRef} tabIndex={-1} aria-live="polite">
            {result.paged && result.total !== null
              ? rangeText(result.offset, result.hits.length, result.total)
              : tn(result.hits.length, '{n} result', '{n} results')}
            {` · ${passages ? t('passages') : t('documents')}`}
            {result.mode && ` · ${t('mode')}: ${result.mode}`}
            {result.vectorStatus && ` · ${t('vectors')}: ${result.vectorStatus}`}
          </p>
          {result.hits.length === 0 ? (
            <EmptyState
              title={t('No results')}
              body={
                (asked?.match ?? 'any') === 'any'
                  ? t('Nothing stored matches this query with these filters.')
                  : t('Nothing stored matches this query with these filters. Try matching any word.')
              }
            />
          ) : (
            <ul className="mp-list">
              {result.hits.map((hit) => (
                <Hit key={`${hit.uri} ${hit.chunkUri}`} hit={hit} passages={passages} />
              ))}
            </ul>
          )}
          {pager}
        </div>
      )}
    </section>
  );
}
