import { useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router';
import { itemHref, postJson } from '../adapters/mopple';
import { Button } from '../components';
import { t } from '../i18n';
import { recordId } from '../lib/recordId';
import { ALL_SCOPES, ScopeSelect, scopeRequest, type ScopeFields } from './ScopeSelect';

export function CaptureNote() {
  const navigate = useNavigate();
  const [scope, setScope] = useState<ScopeFields>({ ...ALL_SCOPES, sphere: 'personal' });
  const [id] = useState(recordId);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const title = String(data.get('title') ?? '').trim();
    if (!title) return;
    const source = String(data.get('source') ?? '').trim();
    const uri = `hoard://mopple/note/${id}`;
    const { scope: selected } = scopeRequest(scope);
    setSaving(true);
    setError('');
    try {
      await postJson('/api/store/put_item', {
        uri, kind: 'note', title, text: String(data.get('text') ?? ''),
        scope: selected, source: source || null,
      });
      navigate(itemHref(uri, selected));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setSaving(false);
    }
  }

  return (
    <details className="mp-capture">
      <summary>{t('Save a note')}</summary>
      <form className="mp-lineage-form" onSubmit={(event) => void save(event)}>
        <label>{t('Title')} <input name="title" required /></label>
        <label>{t('Source address (optional)')} <input name="source" placeholder="hoard://" /></label>
        <label className="mp-capture__text">{t('Text')} <textarea name="text" rows={4} /></label>
        <ScopeSelect value={scope} onChange={setScope} prefix="capture" allowAll={false} />
        <div><Button type="submit" variant="primary" label={t('Save')} loading={saving} /></div>
        {error && <p role="alert">{t('The note could not be saved.')} {error}</p>}
      </form>
    </details>
  );
}
