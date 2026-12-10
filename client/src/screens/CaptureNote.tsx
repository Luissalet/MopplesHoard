import { useState, type FormEvent } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { itemHref, postJson, type Scope } from '../adapters/mopple';
import { Button } from '../components';
import { t } from '../i18n';
import { recordId } from '../lib/recordId';
import { ALL_SCOPES, ScopeSelect, scopeRequest, type ScopeFields } from './ScopeSelect';

export interface Citation {
  kind: 'citation';
  uri: string;
  locator?: string | null;
  revision?: string | null;
  scope?: Scope;
}

export interface NoteDraft {
  title: string;
  text: string;
  source: Citation;
}

export function CaptureNote({ draft }: { draft?: NoteDraft }) {
  const navigate = useNavigate();
  const location = useLocation();
  const sourceScope = draft?.source.scope;
  const [scope, setScope] = useState<ScopeFields>({
    ...ALL_SCOPES, sphere: sourceScope?.sphere ?? 'personal',
    project: sourceScope?.project ?? '', world: sourceScope?.world ?? '',
  });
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
        scope: selected, source: draft?.source ?? (source || null),
      });

      const library = location.pathname === '/library'
        ? location.pathname + location.search
        : location.state?.library;
      navigate(itemHref(uri, selected), { state: { library } });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setSaving(false);
    }
  }

  return (
    <details className="mp-capture" open={draft ? true : undefined}>
      <summary>{t(draft ? 'Note from this source' : 'Save a note')}</summary>
      <form className="mp-lineage-form" onSubmit={(event) => void save(event)}>
        <label>{t('Title')} <input name="title" required defaultValue={draft?.title} /></label>
        {!draft && <label>{t('Source address (optional)')} <input name="source" placeholder="hoard://" /></label>}
        <label className="mp-capture__text">{t('Text')} <textarea name="text" rows={4} defaultValue={draft?.text} /></label>
        <ScopeSelect value={scope} onChange={setScope} prefix="capture" allowAll={false} />
        <div><Button type="submit" variant="primary" label={t('Save')} loading={saving} /></div>
        {error && <p role="alert">{t('The note could not be saved.')} {error}</p>}
      </form>
    </details>
  );
}
