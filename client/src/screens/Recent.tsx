import { useEffect, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { Link } from 'react-router';
import { Button, EmptyState, Skeleton } from '../components';
import {
  itemHref,
  loadRecent,
  type GroupBy,
  type ItemCard,
  type RecentQuery,
  type RecentResult,
  type Sphere,
} from '../adapters/mopple';
import { absoluteTime, dayLabel, relativeTime } from '../lib/time';
import { FamilyLink } from '../components/FamilyLinks';
import { t, tn } from '../i18n';
import './item.css';

const SPHERES: Sphere[] = ['personal', 'work', 'freelance'];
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
  if (groupBy === 'kind') return t(key);
  return key;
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

function Row({ item }: { item: ItemCard }) {
  return (
    <li className="mp-hit hoard-card mp-recent__item" data-testid="recent-item" data-change={item.change}>
      <div className="mp-hit__head">
        <Link to={itemHref(item.uri, item.scope)} className="mp-hit__title" data-testid="recent-item-link">
          {item.title}
        </Link>
        <span className="fs-chip">{t(item.kind)}</span>
        <span className="fs-muted">{item.app}</span>
        <span className="fs-chip mp-change" data-change={item.change}>{item.change === 'new' ? t('New') : t('Changed')}</span>
      </div>
      <p className="mp-hit__meta fs-muted">
        <time dateTime={item.recordedFrom} title={absoluteTime(item.recordedFrom)} data-testid="recent-item-when">
          {relativeTime(item.recordedFrom)}
        </time>
        {' · '}
        <FamilyLink uri={item.uri} scope={item.scope} testId="recent-item-uri">{`${item.app} \u00b7 ${item.title}`}</FamilyLink>
      </p>
    </li>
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
  const [sphere, setSphere] = useState<Sphere>('personal');
  const [project, setProject] = useState('');
  const [world, setWorld] = useState('');
  const [operational, setOperational] = useState(false);
  const [result, setResult] = useState<RecentResult | null>(null);
  const [items, setItems] = useState<ItemCard[]>([]);
  const [apps, setApps] = useState<Record<string, number>>({});
  const [kinds, setKinds] = useState<Record<string, number>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const latest = useRef(0);

  const query = (offset: number): RecentQuery => ({
    since,
    groupBy,
    apps: app ? [app] : [],
    kinds: kind ? [kind] : [],
    includeOperational: operational,
    scope: { sphere, project: project.trim() || null, world: world.trim() || null },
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
  }, [since, groupBy, app, kind, sphere, operational]);

  const counts = new Map((result?.groups ?? []).map((g) => [g.key, g.count]));
  const appNames = Object.keys(apps).sort();
  const kindNames = Object.keys(kinds).sort();
  return (
    <section className="mp-screen" data-testid="recent">
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('News')}</h1>
        <span className="fs-muted">{t('What the memory recorded last')}</span>
      </header>
      <form
        className="mp-filters"
        onSubmit={(e) => {
          e.preventDefault();
          void run(0);
        }}
        data-testid="recent-filters"
      >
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
              <option key={name} value={name}>{`${name} (${apps[name]})`}</option>
            ))}
            {app && !appNames.includes(app) && <option value={app}>{app}</option>}
          </select>
        </label>
        <label>
          <span>{t('Type')}</span>
          <select value={kind} onChange={(e) => setKind(e.target.value)} data-testid="recent-kind">
            <option value="">{t('Any type')}</option>
            {kindNames.map((name) => (
              <option key={name} value={name}>{`${t(name)} (${kinds[name]})`}</option>
            ))}
            {kind && !kindNames.includes(kind) && <option value={kind}>{t(kind)}</option>}
          </select>
        </label>
        <label>
          <span>{t('Sphere')}</span>
          <select value={sphere} onChange={(e) => setSphere(e.target.value as Sphere)} data-testid="recent-sphere">
            {SPHERES.map((k) => (
              <option key={k} value={k}>{t(k)}</option>
            ))}
          </select>
        </label>
        <label>
          <span>{t('Project')}</span>
          <input value={project} onChange={(e) => setProject(e.target.value)} data-testid="recent-project" />
        </label>
        <label>
          <span>{t('World')}</span>
          <input value={world} onChange={(e) => setWorld(e.target.value)} data-testid="recent-world" />
        </label>
        <label className="mp-opt mp-recent__opt">
          <input type="checkbox" checked={operational} onChange={(e) => setOperational(e.target.checked)} data-testid="recent-operational" />
          <span>{t('Show operational records')}</span>
        </label>
        <Button type="submit" icon={RefreshCw} label={t('Refresh')} loading={busy} testId="recent-refresh" />
      </form>

      {error && (
        <div data-testid="recent-error">
          <EmptyState tone="error" title={t('News could not be read')} body={error} primaryAction={{ label: t('Try again'), onClick: () => void run(0) }} />
        </div>
      )}
      {!result && !error && <Skeleton label={t('Reading the news')} height="56px" radius="panel" count={4} />}

      {result && (
        <div className="mp-results" data-testid="recent-results" aria-busy={busy || undefined} data-busy={busy || undefined}>
          <p className="fs-muted mp-results__summary" data-testid="recent-summary" aria-live="polite">
            {result.total !== null ? tn(result.total, '{n} item', '{n} items') : ''}
            {result.since ? ` · ${t('since {when}', { when: absoluteTime(result.since) })}` : ` · ${t('any time')}`}
            {!operational && result.excludedKinds.length > 0 && ` · ${t('operational records hidden')}`}
          </p>
          {result.groups.length > 1 && (
            <ul className="mp-recent__groups" aria-label={t('Groups')} data-testid="recent-groups">
              {result.groups.map((g) => (
                <li key={g.key}>
                  {groupBy === 'day' ? (
                    <span className="fs-chip">{`${groupLabel(groupBy, g.key)} · ${g.count}`}</span>
                  ) : (
                    <button
                      type="button"
                      className="fs-chip mp-recent__group"
                      onClick={() => (groupBy === 'app' ? setApp(g.key) : setKind(g.key))}
                      data-testid="recent-group-chip"
                    >
                      {`${groupLabel(groupBy, g.key)} · ${g.count}`}
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {items.length === 0 ? (
            <EmptyState title={t('Nothing new')} body={t('Nothing was recorded in this period with these filters.')} />
          ) : (
            runsOf(items).map((run, index) => (
              <section key={`${run.key} ${index}`} className="mp-recent__run" data-testid="recent-group-section" data-key={run.key}>
                <h2>
                  {groupLabel(groupBy, run.key)} <span className="fs-muted">{counts.get(run.key) ?? run.items.length}</span>
                </h2>
                <ul className="mp-list">
                  {run.items.map((item) => (
                    <Row key={item.uri} item={item} />
                  ))}
                </ul>
              </section>
            ))
          )}
          {result.hasMore && (
            <div className="mp-pager">
              <Button
                size="sm"
                label={t('Show more')}
                loading={busy}
                onClick={() => void run(items.length)}
                testId="recent-more"
              />
            </div>
          )}
        </div>
      )}
    </section>
  );
}
