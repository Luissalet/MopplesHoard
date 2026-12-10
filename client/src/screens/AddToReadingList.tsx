import { useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { listHref, listRequest, type ListReference, type ListSummary, type ReadingList } from '../adapters/readingLists';
import { Button } from '../components';
import { t } from '../i18n';

export function AddToReadingList({ entry }: { entry: ListReference }) {
  const [lists, setLists] = useState<ListSummary[] | null>(null);
  const [selected, setSelected] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState<ReadingList | null>(null);

  async function load() {
    setBusy(true);
    setError('');
    try {
      const result = await listRequest<{lists: ListSummary[]}>({action: 'list'});
      setLists(result.lists);
      setSelected(result.lists[0]?.id ?? '');
    } catch {
      setError(t('Reading lists could not be loaded.'));
    } finally {
      setBusy(false);
    }
  }

  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError('');
    setSaved(null);
    try {
      const result = await listRequest<{list: ReadingList | null}>({
        action: 'add', id: selected, name: String(form.get('name') ?? ''), entry,
      });
      if (!result.list) throw new Error('Missing list');
      const list = result.list;
      setSaved(list);
      setSelected(list.id);
      setLists(current => [...(current ?? []).filter(option => option.id !== list.id), list]);
    } catch {
      setError(t('The source could not be added.'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="mp-list-add" data-testid="add-to-reading-list" onToggle={event => {
      if (event.currentTarget.open && lists === null && !busy) void load();
    }}>
      <summary>{t('Add to reading list')}</summary>
      {!lists && busy && <p role="status">{t('Loading reading lists…')}</p>}
      {error && <p role="alert">{error}</p>}
      {error && !lists && <Button size="sm" label={t('Retry')} onClick={() => void load()} />}
      {lists && (
        <form className="mp-filters" onSubmit={(event) => void add(event)}>
          {!!lists.length && <label><span>{t('Reading list')}</span>
            <select value={selected} onChange={(event) => setSelected(event.target.value)}>
              {lists.map(list => <option value={list.id} key={list.id}>{list.name}</option>)}
              <option value="">{t('New reading list')}</option>
            </select>
          </label>}
          {!selected && <label>{t('List name')} <input name="name" required /></label>}
          <Button type="submit" size="sm" label={t('Add source')} loading={busy} />
        </form>
      )}
      {saved && <p role="status">{t('Source added.')} <Link to={listHref(saved.id)}>{t('Open reading list')}</Link></p>}
    </details>
  );
}
