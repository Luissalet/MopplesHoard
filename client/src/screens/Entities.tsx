import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router';
import { EmptyState, Skeleton } from '../components';
import { loadEntities, type EntitySummary } from '../adapters/brain';
import { EntityPanel } from './brain/EntityPanel';
import { Known } from '../components/Known';
import { Proposals } from '../components/Proposals';
import { t, tn } from '../i18n';

/**
 * Entities: the people, places, organisations and things the brain has
 * recognised, with the selected one's profile on the right (relations,
 * timeline and the "as of" date picker from the Brain screen's panel).
 */
export function EntitiesScreen() {
  const [params, setParams] = useSearchParams();
  const selected = params.get('id') ?? '';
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

  const types = [...new Set((items ?? []).map((e) => e.type))].sort();

  return (
    <section className="mp-screen mp-split" data-testid="entities">
      <div className="mp-split__list">
        <header className="mp-screen__head">
          <h1 className="hoard-display">{t('Entities')}</h1>
        </header>
        <div className="mp-filters mp-filters--stack">
          <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t('Filter by name')} data-testid="entities-query" />
          <select value={type} onChange={(e) => setType(e.target.value)} data-testid="entities-type">
            <option value="">{t('Any type')}</option>
            {types.map((k) => (
              <option key={k} value={k}>{t(k)}</option>
            ))}
          </select>
        </div>
        {error && <p className="fs-notice" role="alert" data-testid="entities-error">{error}</p>}
        {items === null ? (
          <Skeleton label={t('Loading entities')} count={4} />
        ) : items.length === 0 ? (
          !error && <EmptyState title={t('No entities')} body={q || type ? t('None match this filter.') : t('Entities appear when notes in Brain are extracted.')} />
        ) : (
          <ul className="mp-list" data-testid="entities-list">
            {items.map((e) => (
              <li key={e.id} data-hoard-thing={`hoard://mopple/entity/${e.id}`} data-hoard-type="text" data-hoard-title={e.name}>
                <button type="button" className="mp-row" aria-current={e.id === selected} onClick={() => setParams({ id: e.id })} data-testid="entity-row">
                  <strong>{e.name}</strong>
                  <span className="fs-chip">{t(e.type)}</span>
                  <span className="fs-muted">{tn(e.relations, '{n} relation', '{n} relations')}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="mp-split__detail">
        {selected ? (
          <>
            <Proposals key={`p${selected}`} uri={`hoard://mopple/entity/${selected}`} root="#mp-person-text" onApplied={() => { setReload((n) => n + 1); setVersion((n) => n + 1); }} />
            <div id="mp-person-text"><EntityPanel key={`${selected}|${version}`} entityId={selected} onChanged={() => setReload((n) => n + 1)} /></div>
            <Known key={selected} uri={`hoard://mopple/entity/${selected}`} title={items?.find((e) => e.id === selected)?.name ?? ''} parts="differs,facts,made,links,mentions,ahead,notes" />
          </>
        ) : (
          items && items.length > 0 && <EmptyState title={t('No entity selected')} body={t('Pick one from the list to see its relations and history.')} />
        )}
      </div>
    </section>
  );
}
