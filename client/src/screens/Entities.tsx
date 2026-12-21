import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { itemHref } from '../adapters/mopple';
import { Known } from '../components/Known';
import { Proposals } from '../components/Proposals';
import { EmptyState, Skeleton } from '../components';
import { loadEntities, type EntitySummary } from '../adapters/brain';
import { EntityPanel } from './brain/EntityPanel';
import { narrow, rowKeys } from '../components/Rows';
import { t, tn } from '../i18n';
import { kindName } from '../lib/names';

/**
 * Entities: the people, places, organisations and things the brain has
 * recognised, with the selected one's profile on the right (relations,
 * timeline and the "as of" date picker from the Brain screen's panel).
 */
export function EntitiesScreen() {
  const [params, setParams] = useSearchParams();
  const asked = params.get('id') ?? '';
  const [q, setQ] = useState('');
  const [type, setType] = useState('');
  const [items, setItems] = useState<EntitySummary[] | null>(null);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => {
      loadEntities({ q: q.trim() || undefined, type: type || undefined }, ctrl.signal)
        .then((list) => {
          setItems(list);
          setError('');
        })
        .catch((err: unknown) => {
          if (ctrl.signal.aborted) return;
          setItems([]);
          setError(err instanceof Error ? err.message : String(err));
        });
    }, 200);
    return () => {
      ctrl.abort();
      window.clearTimeout(timer);
    };
  }, [q, type, reload]);

  // The first one is open already: the detail never comes out empty when there are entities.
  const selected = asked || (narrow() ? '' : items?.[0]?.id ?? '');
  const current = items?.find((e) => e.id === selected);
  const types = [...new Set((items ?? []).map((e) => e.type))].sort();

  return (
    <section className="mp-split" data-testid="entities" data-open={asked ? '' : undefined}>
      <div className="mp-split__list">
        <h1 className="mp-sr">{t('Entities')}</h1>
        <div className="h-herr">
          <input className="h-campo" type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t('Filter by name')} data-testid="entities-query" />
          <select className="h-sel" value={type} onChange={(e) => setType(e.target.value)} data-testid="entities-type">
            <option value="">{t('Any type')}</option>
            {types.map((k) => (
              <option key={k} value={k}>{kindName(k)}</option>
            ))}
          </select>
        </div>
        {error && <p className="fs-notice" role="alert" data-testid="entities-error">{error}</p>}
        {items === null ? (
          <Skeleton label={t('Loading entities')} count={4} />
        ) : items.length === 0 ? (
          !error && <EmptyState title={t('No entities')} body={q || type ? t('None match this filter.') : t('Entities appear when notes in Brain are extracted.')} />
        ) : (
          <ul className="mp-people h-rueda" data-testid="entities-list" onKeyDown={rowKeys}>
            {items.map((e) => (
              <li key={e.id}>
                <button type="button" className="h-fila" aria-current={e.id === selected} onClick={() => setParams({ id: e.id })} data-testid="entity-row" data-row=""
                  data-hoard-thing={`hoard://mopple/entity/${e.id}`} data-hoard-title={e.name}>
                  <span className="h-crece">{e.name}</span>
                  <small>{kindName(e.type)}</small>
                  <span className="mp-sr">{tn(e.relations, '{n} relation', '{n} relations')}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="mp-split__detail">
        {asked && narrow() && <button type="button" className="h-btn mp-back" onClick={() => setParams({})}>{t('Back')}</button>}
        {selected ? (
          <article className="mp-person" key={selected}>
            {current && <header>
              <h2>{current.name}</h2>
              <span className="fs-muted">{kindName(current.type)}</span>
              <span className="h-crece" />
              <Link className="fs-btn" data-size="sm" to={itemHref(`hoard://mopple/entity/${selected}`)}>{t('Open item')}</Link>
            </header>}
            <div id="mp-person-text"><EntityPanel key={version} entityId={selected} onChanged={() => setReload((n) => n + 1)} /></div>
            <aside>
            <Proposals uri={`hoard://mopple/entity/${selected}`} root="#mp-person-text" onApplied={() => { setReload((n) => n + 1); setVersion((n) => n + 1); }} />
            <Known uri={`hoard://mopple/entity/${selected}`} title={current?.name ?? ''} parts="differs,facts,made,links,mentions,ahead,notes" />
            </aside>
          </article>
        ) : (
          items && items.length > 0 && <EmptyState title={t('No entity selected')} body={t('Pick one from the list to see its relations and history.')} />
        )}
      </div>
    </section>
  );
}
