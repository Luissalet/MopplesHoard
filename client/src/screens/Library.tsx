import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { AlertTriangle, ChevronLeft, ChevronRight, Search, SlidersHorizontal } from 'lucide-react';
import { Link, useLocation, useSearchParams } from 'react-router';
import { ALL_SCOPES, ScopeSelect, scopeLabel, scopeRequest } from './ScopeSelect';
import { ApiError } from '../adapters/api';
import { Button, EmptyState, Skeleton } from '../components';
import { MemoryWait, useFailure } from '../components/MemoryPulse';
import {
  appOf,
  buildSubstringIndex,
  itemHref,
  loadSubstringIndex,
  parseMetaFilter,
  parsePrefixes,
  recall,
  recallBody,
  PREFIX_MATCHES,
  SubstringIndexNotReady,
  WITH_TITLE_MATCHES,
  type AppFreshness,
  type Granularity,
  type Match,
  type Order,
  type OrderBy,
  type RecallHit,
  type RecallQuery,
  type RecallResult,
  type SubstringIndex,
  type Terms,
} from '../adapters/mopple';
import { familyAddressHref } from '../lib/familyAddress';
import { readableLocator } from '../lib/locator';
import { FamilyLink, useFamilyLinks } from '../components/FamilyLinks';
import { absoluteTime, parseStamp, relativeTime } from '../lib/time';
import './item.css';
import { metadataInput, searchFromParams, searchParams } from '../lib/librarySearch';
import { ResultPreview } from './ResultPreview';
import { SavedSearches } from './SavedSearches';
import { CaptureNote } from './CaptureNote';
import { KeepSomething } from './KeepSomething';
import { t, tn } from '../i18n';
import './library.css';

const VECTOR_LABELS: Record<string, string> = {
  no_model: 'No vector model',
  no_compatible_vectors: 'No compatible vectors',
  embedding_unavailable: 'Vector model unavailable',
};
const KINDS = ['note', 'document', 'entity', 'item'];
const MATCHES: { value: Match; label: string }[] = [
  { value: 'any', label: 'Any word' },
  { value: 'all', label: 'All the words' },
  { value: 'text', label: 'Only with the text' },
  { value: 'phrase', label: 'Exact phrase' },
  { value: 'substring', label: 'Inside words' },
];
const ORDERS: { value: Order; label: string }[] = [
  { value: 'relevance', label: 'Relevance' },
  { value: 'recent', label: 'Most recent' },
];
const ORDER_BY: { value: OrderBy; label: string }[] = [
  { value: 'valid_from', label: 'Validity' },
  { value: 'recorded_from', label: 'Recorded' },
];
const PER_DOCUMENT = [1, 2, 3, 5];
export const PAGE_SIZE = 20;
/** An app whose newest data or import is older than this gets a warning. */
export const STALE_DAYS = 7;
/** How often the screen asks how far the substring index is while it builds. */
export const INDEX_POLL_MS = 2000;

/** The newest instant among ISO stamps, in ms (0 when none parses). */
function newest(stamps: string[]): number {
  return Math.max(0, ...stamps.filter(Boolean).map(parseStamp));
}

/** What the freshness line of one app says: its newest data, its last import, and whether to warn. */
export function freshnessOf(entry: AppFreshness, now = Date.now()) {
  const lastImport = newest(entry.imports.map((run) => run.finished || run.lastOk));
  const lastOk = newest(entry.imports.map((run) => (run.ok === true ? run.finished || run.lastOk : run.lastOk)));
  const latest = [...entry.imports].sort((a, b) => parseStamp(b.finished || b.lastOk) - parseStamp(a.finished || a.lastOk))[0];
  const failed = latest?.ok === false;
  const freshest = Math.max(lastOk, entry.lastRecorded ? parseStamp(entry.lastRecorded) : 0);
  const stale = !freshest || now - freshest > STALE_DAYS * 86400000;
  return { lastImport, failed, stale };
}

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
              {' \u00b7 '}
              <FamilyLink uri={other.uri} locator={other.locator} testId="library-alsoin-uri">{appOf(other.uri)}</FamilyLink>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** When the hit holds (its valid-from date), relative, with both dates in the tooltip. */
export function HitDate({ hit }: { hit: RecallHit }) {
  const stamp = hit.validFrom || hit.recordedFrom;
  if (!stamp) return null;
  const title = [
    hit.validFrom && `${t('Valid from')}: ${absoluteTime(hit.validFrom)}`,
    hit.recordedFrom && `${t('Recorded')}: ${absoluteTime(hit.recordedFrom)}`,
  ]
    .filter(Boolean)
    .join('\n');
  return (
    <time className="fs-muted mp-hit__when" dateTime={stamp} title={title} data-testid="library-hit-date">
      {relativeTime(stamp)}
    </time>
  );
}

function Hit({ hit, passages, preview, onPreview, asOf }: {
  hit: RecallHit; passages: boolean; preview: boolean; onPreview: () => void; asOf: string;
}) {
  const previewId = useId();
  const locator = readableLocator(hit.locator);
  const location = useLocation();
  const why = whyText(hit.why);
  return (
    <li className="mp-hit hoard-card" data-hoard-thing={hit.uri} data-hoard-title={hit.title} data-testid="library-hit" data-granularity={passages ? 'passage' : 'document'}>
      <div className="mp-hit__head">
        <Link to={itemHref(hit.uri, hit.scope, hit.locator)} state={{ library: location.pathname + location.search }} className="mp-hit__title" data-testid="library-hit-link">
          {hit.title}
        </Link>
        <span className="fs-chip">{t(hit.kind)}</span>
        <span className="fs-muted">{hit.byApp || appOf(hit.uri)}</span>
        {hit.scope && <span className="fs-chip">{scopeLabel(hit.scope)}</span>}
        <HitDate hit={hit} />
      </div>
      {passages ? (
        <>
          {!preview && hit.snippet && <blockquote className="mp-hit__passage" data-testid="library-passage">{hit.snippet}</blockquote>}
          <p className="mp-hit__meta fs-muted">
            {locator && (
              <span className="mp-hit__locator" title={hit.locator} data-testid="library-locator">
                {locator}
              </span>
            )}
            {locator && ' · '}
            <FamilyLink uri={hit.uri} locator={hit.locator} scope={hit.scope} testId="library-hit-uri">{`${hit.byApp || appOf(hit.uri)} \u00b7 ${hit.title}`}</FamilyLink>
            {why && ` · ${t('why')}: ${why}`}
          </p>
          <AlsoIn hit={hit} />
        </>
      ) : (
        <>
          {!preview && hit.snippet && <p className="mp-hit__snippet">{hit.snippet}</p>}
          <p className="mp-hit__meta fs-muted">
            <FamilyLink uri={hit.uri} locator={hit.locator} scope={hit.scope} testId="library-hit-uri">{`${hit.byApp || appOf(hit.uri)} \u00b7 ${hit.title}`}</FamilyLink>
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
      <Button size="sm" variant="ghost" label={t(preview ? 'Hide preview' : 'Preview')} onClick={onPreview}
        aria-controls={previewId} aria-expanded={preview} />
      {preview && <ResultPreview id={previewId} uri={hit.uri} locator={hit.locator} scope={hit.scope} asOf={asOf}
        returnTo={location.pathname + location.search} />}
    </li>
  );
}

function WordList({ words, prefixed = [] }: { words: string[]; prefixed?: string[] }) {
  return (
    <>
      {words.map((word, index) => (
        <span key={`${word} ${index}`}>
          {index > 0 && ', '}
          <span className="mp-term">{prefixed.includes(word) ? `${word}…` : word}</span>
        </span>
      ))}
    </>
  );
}

/** One line under the search box: the words looked for and the ones left out. */
function TermsLine({ terms }: { terms: Terms }) {
  if (!terms.used.length && !terms.dropped.length && !terms.tooShort.length) return null;
  return (
    <p className="fs-muted mp-terms" data-testid="library-terms">
      {terms.used.length > 0 && (
        <span data-testid="library-terms-used">
          {t('Searched for')}: <WordList words={terms.used} prefixed={terms.prefixed} />
        </span>
      )}
      {terms.dropped.length > 0 && (
        <span data-testid="library-terms-dropped">
          {t('Left out as common words')}: <WordList words={terms.dropped} />
        </span>
      )}
      {terms.tooShort.length > 0 && (
        <span data-testid="library-terms-short">
          {t('Too short to search inside words')}: <WordList words={terms.tooShort} />
        </span>
      )}
    </p>
  );
}

/** How fresh the store's copy of each app on the page is. */
function FreshnessList({ entries }: { entries: AppFreshness[] }) {
  if (!entries.length) return null;
  return (
    <ul className="mp-fresh" aria-label={t('How fresh each app is')} data-testid="library-freshness">
      {entries.map((entry) => {
        const { lastImport, failed, stale } = freshnessOf(entry);
        const warn = failed || stale;
        return (
          <li key={entry.app} className="mp-fresh__app" data-stale={warn || undefined} data-testid="library-fresh-app">
            {warn && <AlertTriangle size={13} aria-hidden className="mp-fresh__icon" />}
            <strong>{entry.app}</strong>
            <span title={entry.lastRecorded || undefined}>
              {t('last data')}: {entry.lastRecorded ? relativeTime(entry.lastRecorded) : t('none')}
            </span>
            <span title={entry.imports.map((run) => `${run.importer}: ${run.finished || run.lastOk || '?'}`).join('\n') || undefined}>
              {t('last import')}: {lastImport ? relativeTime(lastImport / 1000) : t('none recorded')}
            </span>
            {failed && <span className="mp-fresh__warn">{t('the last import failed')}</span>}
            {!failed && stale && <span className="mp-fresh__warn">{tn(STALE_DAYS, 'older than {n} day', 'older than {n} days')}</span>}
          </li>
        );
      })}
    </ul>
  );
}

/** The state of the trigram index behind "inside words", while that match is chosen. */
function SubstringPanel({
  index,
  waiting,
  onBuild,
}: {
  index: SubstringIndex | null;
  waiting: boolean;
  onBuild: () => void;
}) {
  if (!index || index.state === 'unknown') return null;
  if (index.state === 'ready') {
    return (
      <p className="fs-muted mp-index" role="status" data-testid="library-substring" data-state="ready">
        {t('The inside-word index is ready.')}
      </p>
    );
  }
  if (index.state === 'failed') {
    return (
      <div className="fs-notice mp-index" data-tone="warning" role="alert" data-testid="library-substring" data-state="failed">
        <p>{t('The inside-word index could not be built.')}</p>
        <Button size="sm" label={t('Try again')} onClick={onBuild} testId="library-substring-retry" />
      </div>
    );
  }
  if (index.state === 'absent') {
    return (
      <div className="fs-notice mp-index" role="status" data-testid="library-substring" data-state="absent">
        <p>{t('Searching inside words needs an index of its own. It is built the first time you search this way, in the background; the rest of the screen keeps working.')}</p>
        <Button size="sm" label={t('Build it now')} onClick={onBuild} testId="library-substring-build" />
      </div>
    );
  }
  const share = index.rowsTotal ? Math.min(100, Math.round((100 * index.rowsDone) / index.rowsTotal)) : 0;
  return (
    <div className="fs-notice mp-index" role="status" data-testid="library-substring" data-state="building">
      <p>
        {index.rowsTotal
          ? t('Building the inside-word index: {done} of {total} rows', {
              done: index.rowsDone.toLocaleString(),
              total: index.rowsTotal.toLocaleString(),
            })
          : t('Starting the inside-word index…')}
        {waiting && ` · ${t('the search runs by itself when it is ready')}`}
      </p>
      <div
        className="mp-index__bar"
        role="progressbar"
        aria-label={t('Inside-word index')}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={share}
        data-testid="library-substring-progress"
      >
        <span style={{ inlineSize: `${share}%` }} />
      </div>
    </div>
  );
}

/**
 * Library: one search over everything the store holds, by document or by
 * passage, narrowed by type, scope (sphere, project, world), the app that
 * wrote it, a date (what was valid then) and, folded away, metadata and
 * locator filters. It asks the store for the paged answer (`match`,
 * `order`, `offset` and the search options of docs/STORE.md), so the list
 * has an exact total and pages without gaps; it shows the words the store
 * used and how fresh each app's data is. "Inside words" needs a trigram
 * index the store builds on first use: the screen follows the build and
 * runs the search when it is ready. Backed by `POST /api/store/recall`.
 */
export function LibraryScreen() {
  const [params, setParams] = useSearchParams();
  const address = params.toString();
  const location = useLocation();
  const submitted = useRef<string | null>(null);
  const linksRef = useFamilyLinks({ describe: false });
  const [query, setQuery] = useState('');
  const directHref = familyAddressHref(query);
  const [kind, setKind] = useState('');
  const [scope, setScope] = useState(ALL_SCOPES);
  const [app, setApp] = useState('');
  const [asOf, setAsOf] = useState('');
  const [granularity, setGranularity] = useState<Granularity>('document');
  const [match, setMatch] = useState<Match>('any');
  const [order, setOrder] = useState<Order>('relevance');
  const [perDocument, setPerDocument] = useState(2);
  const [prefix, setPrefix] = useState(false);
  const [withTitle, setWithTitle] = useState(false);
  const [orderBy, setOrderBy] = useState<OrderBy>('valid_from');
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [metaText, setMetaText] = useState('');
  const [locatorIn, setLocatorIn] = useState('');
  const [locatorOut, setLocatorOut] = useState('');
  const [metaError, setMetaError] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [failed, setFailed] = useState<unknown>(null);
  const failure = useFailure(failed);
  const [result, setResult] = useState<RecallResult | null>(null);
  const [previewKey, setPreviewKey] = useState('');
  const [mobileFilters, setMobileFilters] = useState(false);
  const [asked, setAsked] = useState<RecallQuery | null>(null);
  const [seenKinds, setSeenKinds] = useState<string[]>([]);
  const [seenApps, setSeenApps] = useState<string[]>([]);
  const [index, setIndex] = useState<SubstringIndex | null>(null);
  /** The search that met an index still building; it runs again when the index is ready. */
  const [waiting, setWaiting] = useState<RecallQuery | null>(null);
  const latest = useRef(0);
  const summaryRef = useRef<HTMLParagraphElement>(null);
  const focusSummary = useRef(false);
  const appListId = useId();
  const advancedId = useId();
  const filterId = useId();
  const viewId = useId();
  const metaHintId = useId();

  async function run(q: RecallQuery) {
    const ticket = ++latest.current;
    setAsked(q);
    setPreviewKey('');
    setBusy(true);
    setError('');
    setFailed(null);
    setWaiting(null);
    try {
      const answer = await recall(q);
      if (ticket !== latest.current) return;
      setResult(answer);
      if (q.match === 'substring') setIndex((prev) => (prev && prev.state !== 'ready' ? { ...prev, state: 'ready' } : prev));
      const kinds = answer.hits.map((h) => h.kind).filter((k) => k && !KINDS.includes(k));
      const apps = answer.hits.map((h) => h.byApp || appOf(h.uri)).filter(Boolean);
      setSeenKinds((prev) => [...new Set([...prev, ...kinds])].sort());
      setSeenApps((prev) => [...new Set([...prev, ...apps])].sort());
    } catch (err) {
      if (ticket !== latest.current) return;
      setResult(null);
      if (err instanceof SubstringIndexNotReady) {
        setIndex(err.index);
        setWaiting(q);
      } else {
        setFailed(err);
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (ticket === latest.current) setBusy(false);
    }
  }


  function search(q: RecallQuery) {
    const next = searchParams(recallBody(q));
    if (next.toString() !== address) {
      submitted.current = next.toString();
      queueMicrotask(() => setParams(next));
    }
    void run(q);
  }

  useEffect(() => {
    if (submitted.current === address) {
      submitted.current = null;
      return;
    }
    const restored = searchFromParams(new URLSearchParams(address), PAGE_SIZE);
    setQuery(restored?.query ?? '');
    setKind(restored?.kinds[0] ?? '');
    setApp(restored?.sourceApp ?? '');
    setAsOf(restored?.asOf ?? '');
    setScope(restored?.scope ? {
      sphere: restored.scope.sphere, project: restored.scope.project ?? '', world: restored.scope.world ?? '',
    } : ALL_SCOPES);
    setMatch(restored?.match ?? 'any');
    setGranularity(restored?.granularity ?? 'document');
    setOrder(restored?.order ?? 'relevance');
    setOrderBy(restored?.orderBy ?? 'valid_from');
    setPerDocument(restored?.perDocument ?? 2);
    setPrefix(restored?.prefix ?? false);
    setWithTitle(restored?.withTitle ?? false);
    setMetaText(metadataInput(restored?.meta));
    setLocatorIn(restored?.locatorPrefix?.join(', ') ?? '');
    setLocatorOut(restored?.locatorPrefixNot?.join(', ') ?? '');
    if (restored) {
      void run(restored);
    } else {
      latest.current += 1;
      setAsked(null);
      setResult(null);
      setWaiting(null);
      setError('');
      setBusy(false);
    }
    // A visited address submits its own form snapshot.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [address]);

  // "Inside words" chosen: say whether its index is there, without blocking anything.
  useEffect(() => {
    if (match !== 'substring' || index) return;
    const abort = new AbortController();
    loadSubstringIndex(abort.signal)
      .then((state) => setIndex(state))
      .catch(() => {
        /* the search itself reports */
      });
    return () => abort.abort();
  }, [match, index]);

  // While the index builds, follow it; when it is ready, run the search that waited for it.
  useEffect(() => {
    if (!index || (index.state !== 'building' && !(index.state === 'absent' && waiting))) return;
    if (match !== 'substring' && !waiting) return;
    let gone = false;
    const timer = window.setTimeout(async () => {
      try {
        const next = index.state === 'absent' ? await buildSubstringIndex() : await loadSubstringIndex();
        if (gone) return;
        setIndex(next);
        if (next.state === 'ready' && waiting) void run(waiting);
      } catch {
        if (!gone) setIndex({ ...index });
      }
    }, INDEX_POLL_MS);
    return () => {
      gone = true;
      window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [index, waiting, match]);

  async function buildIndex() {
    try {
      setIndex(await buildSubstringIndex());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  /** The folded-away filters, or null (with the reason shown) when the metadata cannot be read. */
  function advanced(): Pick<RecallQuery, 'meta' | 'locatorPrefix' | 'locatorPrefixNot'> | null {
    const parsed = parseMetaFilter(metaText);
    if ('error' in parsed) {
      setMetaError(parsed.error);
      setAdvancedOpen(true);
      setMobileFilters(true);
      return null;
    }
    setMetaError('');
    return { meta: parsed.meta, locatorPrefix: parsePrefixes(locatorIn), locatorPrefixNot: parsePrefixes(locatorOut) };
  }

  const advancedCount = [metaText.trim(), locatorIn.trim(), locatorOut.trim()].filter(Boolean).length;

  function fromForm(): RecallQuery | null {
    const extra = advanced();
    if (!extra) return null;
    return {
      ...extra,
      prefix,
      withTitle,
      orderBy: order === 'recent' ? orderBy : undefined,
      query: query.trim(),
      kinds: kind ? [kind] : [],
      ...scopeRequest(scope),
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
    const q = fromForm();
    if (q) search(q);
  }

  /** A view option changed after a search: ask again from the first page. */
  function rerun(patch: Partial<RecallQuery>) {
    if (!asked) return;
    const next = { ...asked, ...patch, offset: 0 };
    if (next.granularity !== 'passage') next.perDocument = undefined;
    search(next);
  }

  function page(step: 1 | -1) {
    if (!asked || !result) return;
    focusSummary.current = true;
    search({ ...asked, offset: Math.max(0, result.offset + step * (asked.limit ?? PAGE_SIZE)) });
  }

  useEffect(() => {
    if (!busy && focusSummary.current) {
      focusSummary.current = false;
      summaryRef.current?.focus();
    }
  }, [busy, result]);

  const passages = (result?.granularity ?? granularity) === 'passage';
  const prefixApplies = PREFIX_MATCHES.includes(match);
  const withTitleApplies = WITH_TITLE_MATCHES.includes(match);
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
    <section className="mp-screen" data-testid="library" data-mobile-filters={mobileFilters || undefined}>
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('Library')}</h1>
      </header>
      <div className="mp-library-tools"><CaptureNote /><KeepSomething /><SavedSearches current={result ? asked : null} /><Link to="/reading-lists">{t('Reading lists')}</Link></div>
      <form className="mp-filters" onSubmit={submit} role="search">
        <label className="mp-filters__query">
          <span className="mp-sr">{t('Search')}</span>
          <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t('Search notes, documents and facts')} data-testid="library-query" />
        </label>
        {directHref && <Link className="fs-btn mp-library-open-address" to={directHref}
          state={{library: location.pathname + location.search}}>{t('Open address')}</Link>}
        <button type="button" className="fs-btn mp-library-filter-toggle" aria-expanded={mobileFilters}
          aria-controls={`${filterId} ${viewId}`} onClick={() => setMobileFilters(!mobileFilters)}
          data-testid="library-filters-toggle">
          <SlidersHorizontal size={16} aria-hidden />
          {t('Filters')}
        </button>
        <div className="mp-library-fields" id={filterId}>
        <label>
          <span>{t('Type')}</span>
          <select value={kind} onChange={(e) => setKind(e.target.value)} data-testid="library-kind">
            <option value="">{t('Any type')}</option>
            {kindOptions.map((k) => (
              <option key={k} value={k}>{t(k)}</option>
            ))}
          </select>
        </label>
        <ScopeSelect value={scope} onChange={setScope} prefix="library" />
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
        </div>
        <Button type="submit" variant="primary" icon={Search} label={t('Search')} loading={busy} disabled={!query.trim()} testId="library-submit" />
        <div className="mp-advanced mp-library-advanced">
          <button
            type="button"
            className="mp-alsoin__toggle mp-advanced__toggle"
            aria-expanded={advancedOpen}
            aria-controls={advancedId}
            onClick={() => setAdvancedOpen(!advancedOpen)}
            data-testid="library-advanced-toggle"
          >
            <ChevronRight size={14} aria-hidden className="mp-alsoin__chevron" />
            {t('Advanced filters')}
            {advancedCount > 0 && <span className="fs-chip mp-advanced__count">{advancedCount}</span>}
          </button>
          {advancedOpen && (
            <div id={advancedId} className="mp-advanced__body" data-testid="library-advanced">
              <label className="mp-advanced__meta">
                <span>{t('Metadata')}</span>
                <input
                  value={metaText}
                  onChange={(e) => {
                    setMetaText(e.target.value);
                    setMetaError('');
                  }}
                  placeholder='type=invoice; year=2025|2026'
                  aria-invalid={metaError ? true : undefined}
                  aria-describedby={metaHintId}
                  spellCheck={false}
                  data-testid="library-meta"
                />
                <small id={metaHintId} className={metaError ? 'mp-advanced__error' : 'fs-muted'} data-testid="library-meta-hint">
                  {metaError
                    ? t('Cannot read “{entry}”: write key=value, values separated by |.', { entry: metaError })
                    : t('key=value, several separated by ; and alternatives by |. Numbers and true/false keep their type; quote a value to keep it as text.')}
                </small>
              </label>
              <label>
                <span>{t('Locator starts with')}</span>
                <input value={locatorIn} onChange={(e) => setLocatorIn(e.target.value)} placeholder="page:, layer:" spellCheck={false} data-testid="library-locator-prefix" />
              </label>
              <label>
                <span>{t('Leave out locators starting with')}</span>
                <input value={locatorOut} onChange={(e) => setLocatorOut(e.target.value)} placeholder="a#" spellCheck={false} data-testid="library-locator-prefix-not" />
              </label>
            </div>
          )}
        </div>
      </form>

      {result?.terms && <TermsLine terms={result.terms} />}

      <div className="mp-view mp-library-options" id={viewId} data-testid="library-view">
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
        <div className="mp-opts">
          <label className="mp-opt" title={prefixApplies ? undefined : t('Only with all the words, only with the text or exact phrase')}>
            <input
              type="checkbox"
              checked={prefix && prefixApplies}
              disabled={!prefixApplies}
              onChange={(e) => {
                setPrefix(e.target.checked);
                rerun({ prefix: e.target.checked });
              }}
              data-testid="library-prefix"
            />
            <span>{t('Word starts')}</span>
          </label>
          <label className="mp-opt" title={withTitleApplies ? undefined : t('Only with all the words, exact phrase or inside words')}>
            <input
              type="checkbox"
              checked={withTitle && withTitleApplies}
              disabled={!withTitleApplies}
              onChange={(e) => {
                setWithTitle(e.target.checked);
                rerun({ withTitle: e.target.checked });
              }}
              data-testid="library-with-title"
            />
            <span>{t('Count the title')}</span>
          </label>
        </div>
        <label>
          <span>{t('Order')}</span>
          <select
            value={order}
            onChange={(e) => {
              const value = e.target.value as Order;
              setOrder(value);
              rerun({ order: value, orderBy: value === 'recent' ? orderBy : undefined });
            }}
            data-testid="library-order"
          >
            {ORDERS.map((o) => (
              <option key={o.value} value={o.value}>{t(o.label)}</option>
            ))}
          </select>
        </label>
        {order === 'recent' && (
          <label>
            <span>{t('By date of')}</span>
            <select
              value={orderBy}
              onChange={(e) => {
                const value = e.target.value as OrderBy;
                setOrderBy(value);
                rerun({ orderBy: value });
              }}
              data-testid="library-order-by"
            >
              {ORDER_BY.map((o) => (
                <option key={o.value} value={o.value}>{t(o.label)}</option>
              ))}
            </select>
          </label>
        )}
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

      {(match === 'substring' || waiting) && <SubstringPanel index={index} waiting={!!waiting} onBuild={() => void buildIndex()} />}

      {error && (
        <div data-testid="library-error">
          <EmptyState
            tone="error"
            title={failed && !(failed instanceof ApiError) ? failure.title : t('The search failed')}
            body={failed ? failure.body : error}
            primaryAction={asked ? { label: t('Try again'), onClick: () => void run(asked) } : undefined}
          />
        </div>
      )}

      <MemoryWait busy={busy} />
      {!result && !error && busy && <Skeleton label={t('Searching the library')} height="72px" radius="panel" count={4} />}

      {!result && !error && !busy && !waiting && <EmptyState title={t('Nothing searched yet')} body={t('Write a query and press Search.')} />}

      {result && (
        <div className="mp-results" ref={linksRef} data-testid="library-results" aria-busy={busy || undefined} data-busy={busy || undefined}>
          <p className="fs-muted mp-results__summary" data-testid="library-mode" ref={summaryRef} tabIndex={-1} aria-live="polite">
            {result.paged && result.total !== null
              ? rangeText(result.offset, result.hits.length, result.total)
              : tn(result.hits.length, '{n} result', '{n} results')}
            {` · ${passages ? t('passages') : t('documents')}`}
            {result.totalText !== null && result.totalSimilar !== null && result.totalSimilar > 0
              && ` · ${t('{text} text matches, {similar} by meaning or relation', {
                text: result.totalText, similar: result.totalSimilar,
              })}`}
            {result.mode && ` · ${t('mode')}: ${t(result.mode)}`}
            {result.vectorStatus && ` · ${t('vectors')}: ${t(VECTOR_LABELS[result.vectorStatus] ?? result.vectorStatus)}`}
          </p>
          <FreshnessList entries={result.freshness} />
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
              {result.hits.map(hit => {
                const key = `${hit.uri} ${hit.chunkUri}`;
                return <Hit key={key} hit={hit} passages={passages} asOf={asked?.asOf ?? ''}
                  preview={previewKey === key} onPreview={() => setPreviewKey(previewKey === key ? '' : key)} />;
              })}
            </ul>
          )}
          {pager}
        </div>
      )}
    </section>
  );
}
