import { useEffect, useRef, useState } from 'react';
import { RefreshCw, SlidersHorizontal } from 'lucide-react';
import { Link, useLocation } from 'react-router';
import { ALL_SCOPES, ScopeSelect, scopeRequest } from './ScopeSelect';
import { Button, EmptyState, Skeleton } from '../components';
import {
  itemHref,
  loadRecent,
  type GroupBy,
  type ItemCard,
  type RecentQuery,
  type RecentResult,
} from '../adapters/mopple';
import { absoluteTime, dayLabel } from '../lib/time';
import { narrow, Row, RowsHead, rowKeys } from '../components/Rows';
import { kindName, appName, shortDay } from '../lib/names';
import { Detail } from './Detail';
import { t, tn } from '../i18n';
import './item.css';

export const SINCE: { value: string; label: string }[] = [
  { value: '24h', label: 'Last 24 hours' },
  { value: '7d', label: 'Last 7 days' },
  { value: '30d', label: 'Last 30 days' },
  { value: '', label: 'Any time' },
];
const GROUPS: { value: GroupBy; label: string }[] = [
  { value: 'day', label: 'By day' },
  { value: 'app', label: 'By app' },
  { value: 'kind', label: 'By type' },
];
export const RECENT_PAGE = 50;

/** The heading of a group: a day as "Today" or a date, an app or a type as named. */
function groupLabel(groupBy: GroupBy, key: string): string {
  if (groupBy === 'day') return dayLabel(key);
  if (groupBy === 'kind') return kindName(key);
  return appName(key);
}

/** The items in the order they came, cut into runs of the same group (one heading per run). */
export function runsOf(items: ItemCard[]): { key: string; items: ItemCard[] }[] {
  const runs: { key: string; items: ItemCard[] }[] = [];
  for (const item of items) {
    const last = runs[runs.length - 1];
    if (last && last.key === item.group) last.items.push(item);
    else runs.push({ key: item.group, items: [item] });
  }
  return runs;
}

function RecentRow({ item, selected, onSelect }: { item: ItemCard; selected: boolean; onSelect: () => void }) {
  const location = useLocation();
  const href = itemHref(item.uri, item.scope);
  const state = { library: location.pathname + location.search };
  return (
    <Row uri={item.uri} href={href} state={state} app={item.app} kind={item.kind} selected={selected} onSelect={onSelect}
      data-testid="recent-item" data-change={item.change} data-hoard-title={item.title}
      when={<time dateTime={item.recordedFrom} title={absoluteTime(item.recordedFrom)} data-testid="recent-item-when">{shortDay(item.recordedFrom)}</time>}
      link={<Link to={href} state={state} tabIndex={-1} className="mp-r__n" data-testid="recent-item-link">{item.title}</Link>}
      snippet={[item.change === 'changed' && t('Changed'), item.scope.project].filter(Boolean).join(', ')} />
  );
}

/**
 * News: what the memory recorded last, without a query, by day, app or type, in one scope. Filters for the
 * period, apps and types (both from the counts of the window), and the operational kinds left out by default.
 * Backed by `POST /api/store/recent`; each item opens its page.
 */
export function RecentScreen() {
  const [since, setSince] = useState('7d');
  const [groupBy, setGroupBy] = useState<GroupBy>('day');
  const [app, setApp] = useState('');
  const [kind, setKind] = useState('');
  const [scope, setScope] = useState(ALL_SCOPES);
  const [operational, setOperational] = useState(false);
  const [result, setResult] = useState<RecentResult | null>(null);
  const [items, setItems] = useState<ItemCard[]>([]);
  const [apps, setApps] = useState<Record<string, number>>({});
  const [kinds, setKinds] = useState<Record<string, number>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const latest = useRef(0);
  const [chosen, setChosen] = useState<ItemCard | null>(null);
  const [more, setMore] = useState(false);
  const wide = !narrow();

  const query = (offset: number): RecentQuery => ({
    since,
    groupBy,
    apps: app ? [app] : [],
    kinds: kind ? [kind] : [],
    includeOperational: operational,
    ...scopeRequest(scope),
    limit: RECENT_PAGE,
    offset,
  });

  async function run(offset: number) {
    const ticket = ++latest.current;
    setBusy(true);
    setError('');
    try {
      const answer = await loadRecent(query(offset));
      if (ticket !== latest.current) return;
      setResult(answer);
      setItems((prev) => (offset ? [...prev, ...answer.items] : answer.items));
      if (!offset) setChosen((now) => answer.items.find((item) => item.uri === now?.uri) ?? answer.items[0] ?? null);
      // The app and type lists come from a window without that filter, so the other choices stay offered.
      if (!app) setApps(answer.facets.app);
      if (!kind) setKinds(answer.facets.kind);
    } catch (err) {
      if (ticket !== latest.current) return;
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (ticket === latest.current) setBusy(false);
    }
  }

  useEffect(() => {
    void run(0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [since, groupBy, app, kind, scope, operational]);

  const counts = new Map((result?.groups ?? []).map((g) => [g.key, g.count]));
  const appNames = Object.keys(apps).sort();
  const kindNames = Object.keys(kinds).sort();
  return (
    <section className="mp-lib" data-testid="recent">
      <div className="mp-lib__main">
        <h1 className="mp-sr">{t('News')}</h1>
        <form
          className="mp-lib__bar"
          data-more={more || undefined}
          onSubmit={(e) => {
            e.preventDefault();
            void run(0);
          }}
          data-testid="recent-filters"
        >
          <div className="mp-fields">
        <label>
          <span>{t('Period')}</span>
          <select value={since} onChange={(e) => setSince(e.target.value)} data-testid="recent-since">
            {SINCE.map((o) => (
              <option key={o.value} value={o.value}>{t(o.label)}</option>
            ))}
          </select>
        </label>
        <label>
          <span>{t('Group')}</span>
          <select value={groupBy} onChange={(e) => setGroupBy(e.target.value as GroupBy)} data-testid="recent-group">
            {GROUPS.map((o) => (
              <option key={o.value} value={o.value}>{t(o.label)}</option>
            ))}
          </select>
        </label>
        <label>
          <span>{t('App')}</span>
          <select value={app} onChange={(e) => setApp(e.target.value)} data-testid="recent-app">
            <option value="">{t('All apps')}</option>
            {appNames.map((name) => (
              <option key={name} value={name}>{`${appName(name)} (${apps[name]})`}</option>
            ))}
            {app && !appNames.includes(app) && <option value={app}>{app}</option>}
          </select>
        </label>
        <label>
          <span>{t('Type')}</span>
          <select value={kind} onChange={(e) => setKind(e.target.value)} data-testid="recent-kind">
            <option value="">{t('Any type')}</option>
            {kindNames.map((name) => (
              <option key={name} value={name}>{`${kindName(name)} (${kinds[name]})`}</option>
            ))}
            {kind && !kindNames.includes(kind) && <option value={kind}>{t(kind)}</option>}
          </select>
        </label>
          </div>
          <div className="mp-lib__bar2">
            <button type="button" className="h-btn" aria-pressed={more} aria-expanded={more} onClick={() => setMore(!more)} data-testid="recent-more-filters">
              <SlidersHorizontal size={15} aria-hidden /><span>{t('Filters')}</span>{scope.sphere !== 'all' && <span className="h-ins h-ins-on">1</span>}
            </button>
            <label className="mp-opt">
              <input type="checkbox" className="h-cas" checked={operational} onChange={(e) => setOperational(e.target.checked)} data-testid="recent-operational" />
              <span>{t('Show operational records')}</span>
            </label>
            <span className="h-crece" />
            <Button type="submit" size="sm" variant="ghost" icon={RefreshCw} label={t('Refresh')} loading={busy} testId="recent-refresh" />
          </div>
          <div className="mp-fields" hidden={!more}><ScopeSelect value={scope} onChange={setScope} prefix="recent" /></div>
        </form>

        <div className="h-rueda">
          {error && (
            <div data-testid="recent-error">
              <EmptyState tone="error" title={t('News could not be read')} body={error} primaryAction={{ label: t('Try again'), onClick: () => void run(0) }} />
            </div>
          )}
          {!result && !error && <Skeleton label={t('Reading the news')} height="30px" count={8} />}

          {result && (
            <div className="mp-results" data-testid="recent-results" aria-busy={busy || undefined} data-busy={busy || undefined} onKeyDown={rowKeys}>
              {items.length === 0 ? (
                <EmptyState title={t('Nothing new')} body={t('Nothing was recorded in this period with these filters.')} />
              ) : (
                <>
                  <RowsHead date={t('Recorded')} />
                  {runsOf(items).map((run, index) => (
                    <section key={`${run.key} ${index}`} className="mp-run" data-testid="recent-group-section" data-key={run.key}>
                      <h2>
                        {groupLabel(groupBy, run.key)} <small>{counts.get(run.key) ?? run.items.length}</small>
                      </h2>
                      <ul className="mp-rows">
                        {run.items.map((item) => (
                          <RecentRow key={item.uri} item={item} selected={chosen?.uri === item.uri} onSelect={() => setChosen(item)} />
                        ))}
                      </ul>
                    </section>
                  ))}
                </>
              )}
              {result.hasMore && (
                <div className="mp-pager">
                  <Button size="sm" label={t('Show more')} loading={busy} onClick={() => void run(items.length)} testId="recent-more" />
                </div>
              )}
            </div>
          )}
        </div>
        {result && (
          <footer className="mp-lib__foot">
            <p className="mp-results__summary" data-testid="recent-summary" aria-live="polite">
              {[
                result.total !== null ? tn(result.total, '{n} item', '{n} items') : '',
                result.since ? t('since {when}', { when: absoluteTime(result.since) }) : t('any time'),
                !operational && result.excludedKinds.length > 0 ? t('operational records hidden') : '',
              ].filter(Boolean).join(', ')}
            </p>
            {groupBy !== 'day' && result.groups.length > 1 && (
              <ul className="mp-fresh" aria-label={t('Groups')} data-testid="recent-groups">
                {result.groups.map((g) => (
                  <li key={g.key}>
                    <button type="button" className="h-btn h-btn-0 h-btn-s" onClick={() => (groupBy === 'app' ? setApp(g.key) : setKind(g.key))} data-testid="recent-group-chip">
                      {groupLabel(groupBy, g.key)} <small>{g.count}</small>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </footer>
        )}
      </div>
      {wide && (
        <aside className="h-panel mp-lib__side" aria-label={t('The chosen item')}>
          {chosen && <Detail key={chosen.uri} uri={chosen.uri} scope={chosen.scope} />}
        </aside>
      )}
    </section>
  );
}
