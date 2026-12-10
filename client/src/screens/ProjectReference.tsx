import { useState, type FormEvent } from 'react';
import { getJson } from '../adapters/api';
import { postJson, type Scope } from '../adapters/mopple';
import type { ListEntry } from '../adapters/readingLists';
import { Button } from '../components';
import { FamilyLink } from '../components/FamilyLinks';
import { t } from '../i18n';

interface Project { id: string; name: string }

type Source = { uri: string; locator: string; scope: Scope } | { listId: string };

export function ProjectReference(source: Source) {
  const batch = 'listId' in source;
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [destination, setDestination] = useState('');
  const [delivery, setDelivery] = useState<{sent: ListEntry[]; pending: ListEntry[]} | null>(null);

  async function load() {
    setLoading(true);
    setError('');
    try {
      setProjects((await getJson<{projects: Project[]}>('/api/store/reference_projects')).projects);
    } catch {
      setError(t('The project list could not be loaded.'));
    } finally {
      setLoading(false);
    }
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setSaving(true);
    setError('');
    setDestination('');
    try {
      const project_id = fields.get('project');
      if (batch) {
        const result = await postJson<{project_uri: string; sent: ListEntry[]; pending: ListEntry[]}>(
          '/api/store/send_reading_list', {
            list_id: source.listId, project_id, entry_ids: delivery?.pending.length ? delivery.pending.map(entry => entry.id) : null,
          },
        );
        setDelivery(result);
        setDestination(result.project_uri);
      } else {
        const result = await postJson<{project_uri: string}>('/api/store/send_reference', {
          ...source, locator: source.locator || null, project_id,
        });
        setDestination(result.project_uri);
      }
    } catch {
      setError(t(batch ? 'The reading list could not be sent.' : 'The reference could not be saved in the project.'));
    } finally {
      setSaving(false);
    }
  }

  return (
    <details className="mp-item__project" data-testid="project-reference"
      onToggle={event => { if (event.currentTarget.open && projects === null && !loading) void load(); }}>
      <summary>{t(batch ? 'Send list to a project' : 'Save reference in a project')}</summary>
      {loading && <p role="status">{t('Loading projects')}</p>}
      {error && <p role="alert">{error}</p>}
      {error && projects === null && <Button size="sm" label={t('Retry')} onClick={() => void load()} />}
      {projects?.length === 0 && <p className="fs-muted">{t('No projects are available to Mopple.')}</p>}
      {!!projects?.length && (
        <form className="mp-filters" onSubmit={(event) => void send(event)}>
          <label>{t('Project')}
            <select name="project" required defaultValue="" disabled={saving}
              onChange={() => { setDelivery(null); setDestination(''); }}>
              <option value="" disabled>{t('Choose a project')}</option>
              {projects.map(({ id, name }) => <option value={id} key={id}>{name}</option>)}
            </select>
          </label>
          <Button type="submit" size="sm" variant="primary" label={t(batch ? (delivery?.pending.length ? 'Retry pending sources' : 'Send sources') : 'Save reference')} loading={saving} />
        </form>
      )}

      {delivery && <div role="status">
        <p>{t('{sent} sent, {pending} pending', {sent: delivery.sent.length, pending: delivery.pending.length})}</p>
        {!!delivery.pending.length && <ul>
          {delivery.pending.map(entry => <li key={entry.id}>{entry.title}</li>)}
        </ul>}
      </div>}
      {destination && <p role="status">{!batch && t('Reference saved.')} <FamilyLink uri={destination}>{t('Open project')}</FamilyLink></p>}
    </details>
  );
}
