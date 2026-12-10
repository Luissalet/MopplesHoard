import { useEffect, useState, type FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router';
import { itemHref } from '../adapters/mopple';
import { listHref, listRequest, type ListSummary, type ReadingList } from '../adapters/readingLists';
import { Button, EmptyState } from '../components';
import { FamilyLink } from '../components/FamilyLinks';
import { t } from '../i18n';
import { readableLocator } from '../lib/locator';
import { absoluteTime } from '../lib/time';
import { ProjectReference } from './ProjectReference';
import './reading-lists.css';

function revisionLabel(value: string) {
  if (value.startsWith('sha256:')) return `${value.slice(0, 19)}…`;
  return /^\d{4}-\d{2}-\d{2}T/.test(value) ? absoluteTime(value) || value : value;
}

export function ReadingLists() {
  const [params, setParams] = useSearchParams();
  const id = params.get('list') ?? '';
  const [lists, setLists] = useState<ListSummary[]>([]);
  const [list, setList] = useState<ReadingList | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const abort = new AbortController();
    setLoading(true);
    setError('');
    Promise.all([
      listRequest<{lists: ListSummary[]}>({action: 'list'}, abort.signal),
      id ? listRequest<{list: ReadingList | null}>({action: 'get', id}, abort.signal) : null,
    ]).then(([all, detail]) => {
      if (abort.signal.aborted) return;
      setLists(all.lists);
      setList(detail?.list ?? null);
    }).catch(() => {
      if (!abort.signal.aborted) setError(t('Reading lists could not be loaded.'));
    }).finally(() => {
      if (!abort.signal.aborted) setLoading(false);
    });
    return () => abort.abort();
  }, [id, reload]);

  async function change(fields: Record<string, unknown>) {
    setSaving(true);
    setError('');
    try {
      const result = await listRequest<{list?: ReadingList | null; deleted?: boolean}>(fields);
      if (result.deleted) setParams({});
      else if (result.list && result.list.id !== id) setParams({list: result.list.id});
      else setReload(value => value + 1);
    } catch {
      setError(t('The reading list could not be updated.'));
    } finally {
      setSaving(false);
    }
  }

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = new FormData(event.currentTarget).get('name');
    void change({action: 'create', name});
  }

  return (
    <section className="mp-screen mp-reading-lists" data-testid="reading-lists">
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('Reading lists')}</h1>
        <Link to="/library">{t('Library')}</Link>
      </header>
      <form className="mp-filters" onSubmit={create}>
        <label>{t('List name')} <input name="name" required /></label>
        <Button type="submit" size="sm" label={t('Create reading list')} loading={saving} />
      </form>
      {loading && <p role="status">{t('Loading reading lists…')}</p>}
      {error && <p role="alert">{error} <button type="button" onClick={() => setReload(value => value + 1)}>{t('Retry')}</button></p>}
      {!!lists.length && <nav aria-label={t('Reading lists')} className="mp-reading-lists__nav">
        {lists.map(option => <Link key={option.id} to={listHref(option.id)} aria-current={option.id === id ? 'page' : undefined}>
          {option.name} <span className="fs-muted">({option.count})</span>
        </Link>)}
      </nav>}
      {!loading && !error && !list && !lists.length && !id && <EmptyState
        title={t('No reading lists yet.')} body={t('Create a list or add a source from its item page.')} />}
      {!loading && !error && !list && id && <p role="status">{t('Reading list not found.')}</p>}
      {!loading && list && list.id === id && <section data-testid="reading-list-detail">
        <h2>{list.name}</h2>
        {!!list.entries.length && <ProjectReference key={list.entries.map(entry => entry.id).join('-')} listId={list.id} />}
        {!list.entries.length && <p className="fs-muted">{t('This list has no sources yet.')}</p>}
        <ul className="mp-list">
          {list.entries.map(entry => <li className="mp-reading-lists__entry" key={entry.id}>
            <Link to={itemHref(entry.uri, entry.scope, entry.locator, entry.revision ?? undefined)}
              state={{readingList: listHref(id), readingListName: list.name}}>{entry.title}</Link>
            {entry.locator && <span className="fs-muted">{readableLocator(entry.locator)}</span>}
            {entry.revision && <span className="fs-muted mp-reading-lists__revision" title={entry.revision}>
              {t('Revision {revision}', {revision: revisionLabel(entry.revision)})}
            </span>}
            <FamilyLink uri={entry.uri} scope={entry.scope} locator={entry.locator}>{t('Open in its app')}</FamilyLink>
            <Button size="sm" variant="ghost" label={t('Remove')} disabled={saving}
              aria-label={t('Remove {name}', {name: entry.title})}
              onClick={() => void change({action: 'remove', id, entry_id: entry.id})} />
          </li>)}
        </ul>
        <Button size="sm" variant="ghost" label={t('Delete reading list')} disabled={saving}
          onClick={() => void change({action: 'delete', id})} />
      </section>}
    </section>
  );
}
