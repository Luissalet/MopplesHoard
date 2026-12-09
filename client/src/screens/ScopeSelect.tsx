import { useEffect, useId, useState } from 'react';
import { getJson } from '../adapters/api';
import type { Scope, ScopeMode, Sphere } from '../adapters/mopple';
import { t } from '../i18n';

export interface ScopeFields {
  sphere: Sphere | 'all';
  project: string;
  world: string;
}

export const ALL_SCOPES: ScopeFields = { sphere: 'all', project: '', world: '' };

export function scopeRequest(fields: ScopeFields): { scope: Scope | null; scopeMode?: ScopeMode } {
  if (fields.sphere === 'all') return { scope: null, scopeMode: 'all' };
  const scope = { sphere: fields.sphere, project: fields.project.trim() || null, world: fields.world.trim() || null };
  return { scope, scopeMode: scope.world ? undefined : scope.project ? 'project' : 'sphere' };
}

export function scopeLabel(scope: Scope): string {
  return [t(scope.sphere), scope.project && `${t('project')} ${scope.project}`, scope.world && `${t('world')} ${scope.world}`]
    .filter(Boolean).join(' · ');
}

export function ScopeSelect({ value, onChange, prefix, allowAll = true }: {
  value: ScopeFields;
  onChange: (scope: ScopeFields) => void;
  prefix: string;
  allowAll?: boolean;
}) {
  const id = useId();
  const [opened, setOpened] = useState(false);
  const [catalogue, setCatalogue] = useState<Scope[]>([]);
  useEffect(() => {
    if (!opened) return;
    const abort = new AbortController();
    getJson<{ scopes: Scope[] }>('/api/store/scopes', abort.signal)
      .then(reply => setCatalogue(reply.scopes ?? []))
      .catch(() => {});
    return () => abort.abort();
  }, [opened]);
  const inSphere = catalogue.filter(row => row.sphere === value.sphere);
  const projects = [...new Set(inSphere.map(row => row.project).filter(name => name !== null))];
  const worlds = [...new Set(inSphere.filter(row => row.project === (value.project || null)).map(row => row.world).filter(name => name !== null))];
  return <>
    <label>
      <span>{t('Sphere')}</span>
      <select value={value.sphere} data-testid={`${prefix}-sphere`} onFocus={() => setOpened(true)}
        onChange={event => onChange({ ...ALL_SCOPES, sphere: event.target.value as ScopeFields['sphere'] })}>
        {allowAll && <option value="all">{t('All scopes')}</option>}
        {(['personal', 'work', 'freelance'] as const).map(sphere => <option key={sphere} value={sphere}>{t(sphere)}</option>)}
      </select>
    </label>
    <label>
      <span>{t('Project')}</span>
      <input list={`${id}-projects`} disabled={value.sphere === 'all'} value={value.project}
        placeholder={t(allowAll ? 'All projects' : 'No project')} onFocus={() => setOpened(true)} data-testid={`${prefix}-project`}
        onChange={event => onChange({ ...value, project: event.target.value, world: '' })} />
      <datalist id={`${id}-projects`}>{projects.map(name => <option key={name} value={name} />)}</datalist>
    </label>
    <label>
      <span>{t('World')}</span>
      <input list={`${id}-worlds`} disabled={value.sphere === 'all'} value={value.world}
        placeholder={t(allowAll ? 'All worlds' : 'No world')} onFocus={() => setOpened(true)} data-testid={`${prefix}-world`}
        onChange={event => onChange({ ...value, world: event.target.value })} />
      <datalist id={`${id}-worlds`}>{worlds.map(name => <option key={name} value={name} />)}</datalist>
    </label>
  </>;
}
