import { useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { postJson, recallBody, type RecallQuery } from '../adapters/mopple';
import { Button } from '../components';
import { t } from '../i18n';
import { searchParams } from '../lib/librarySearch';

interface SavedSearch {
  id: string;
  name: string;
  search: Record<string, unknown>;
}

const PATH = '/api/store/saved_searches';

export function SavedSearches({ current }: { current: RecallQuery | null }) {
  const [items, setItems] = useState<SavedSearch[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [message, setMessage] = useState('');

  async function change(body: Record<string, unknown>, message = '') {
    setBusy(true);
    setError(false);
    setMessage('');
    try {
      if (body.action !== 'list') await postJson(PATH, body);
      const result = await postJson<{items: SavedSearch[]}>(PATH, { action: 'list' });
      setItems(result.items);
      setMessage(message);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!current) return;
    const name = String(new FormData(event.currentTarget).get('name') ?? '').trim();
    if (name) void change({ action: 'save', name, search: recallBody(current) }, t('Search saved.'));
  }

  return (
    <details className="mp-saved-searches" onToggle={event => {
      if (event.currentTarget.open && items === null && !busy) void change({ action: 'list' });
    }}>
      <summary>{t('Saved searches')}</summary>
      {current && <form className="mp-filters" onSubmit={save} key={current.query}>
        <label>{t('Name')} <input name="name" required defaultValue={current.query} /></label>
        <Button type="submit" size="sm" label={t('Save search')} disabled={busy} />
      </form>}
      {busy && <p role="status">{t('Updating saved searches…')}</p>}
      {error && <p role="alert">{t('Saved searches could not be updated.')} <button type="button" onClick={() => void change({ action: 'list' })}>{t('Retry')}</button></p>}
      {message && <p role="status">{message}</p>}
      {items?.length === 0 && !busy && <p className="fs-muted">{t('No saved searches yet.')}</p>}
      {!!items?.length && <ul className="mp-saved-searches__list">
        {items.map(item => (
          <li key={item.id}>
            <Link to={`/library?${searchParams(item.search)}`}>{item.name}</Link>
            <Button size="sm" variant="ghost" label={t('Remove')} disabled={busy}
              aria-label={t('Remove {name}', { name: item.name })} onClick={() => void change({ action: 'remove', id: item.id })} />
          </li>
        ))}
      </ul>}
    </details>
  );
}
