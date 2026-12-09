import { useState, type FormEvent } from 'react';
import { getJson } from '../adapters/api';
import { postJson, type Scope } from '../adapters/mopple';
import { Button } from '../components';
import { FamilyLink } from '../components/FamilyLinks';
import { t } from '../i18n';

interface Project { id: string; name: string }

export function ProjectReference({ uri, locator, scope }: { uri: string; locator: string; scope: Scope }) {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [destination, setDestination] = useState('');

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
      const result = await postJson<{project_uri: string}>('/api/store/send_reference', {
        scope, uri, locator: locator || null, project_id: fields.get('project'),
      });
      setDestination(result.project_uri);
    } catch {
      setError(t('The reference could not be saved in the project.'));
    } finally {
      setSaving(false);
    }
  }

  return (
    <details className="mp-item__project" data-testid="project-reference"
      onToggle={event => { if (event.currentTarget.open && projects === null && !loading) void load(); }}>
      <summary>{t('Save reference in a project')}</summary>
      {loading && <p role="status">{t('Loading projects')}</p>}
      {error && <p role="alert">{error}</p>}
      {error && projects === null && <Button size="sm" label={t('Retry')} onClick={() => void load()} />}
      {projects?.length === 0 && <p className="fs-muted">{t('No projects are available to Mopple.')}</p>}
      {!!projects?.length && (
        <form className="mp-filters" onSubmit={(event) => void send(event)}>
          <label>{t('Project')}
            <select name="project" required defaultValue="">
              <option value="" disabled>{t('Choose a project')}</option>
              {projects.map(({ id, name }) => <option value={id} key={id}>{name}</option>)}
            </select>
          </label>
          <Button type="submit" size="sm" variant="primary" label={t('Save reference')} loading={saving} />
        </form>
      )}
      {destination && <p role="status">{t('Reference saved.')} <FamilyLink uri={destination}>{t('Open project')}</FamilyLink></p>}
    </details>
  );
}
