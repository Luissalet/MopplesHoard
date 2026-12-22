import { useEffect, useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { itemHref, postJson, type Scope } from '../adapters/mopple';
import { Button, Skeleton } from '../components';
import { t } from '../i18n';
import { recordId } from '../lib/recordId';
import { readableLocator } from '../lib/locator';
import { RevisionImpact } from './RevisionImpact';

const RELATIONS = {
  derived_from: 'Derived from',
  cites: 'Cites',
  supersedes: 'Supersedes',
} as const;

type Relation = keyof typeof RELATIONS;

export interface RevisionRef {
  uri: string;
  locator?: string | null;
  revision: string;
}

interface Edge {
  edge_id: string;
  relation: Relation;
  source: RevisionRef;
  source_title: string | null;
  result: RevisionRef;
  result_title: string | null;
}

interface LineageResponse {
  items: Edge[];
  next_cursor: string | null;
}

function RevisionLink({ item, title, scope }: { item: RevisionRef; title: string | null; scope: Scope }) {
  return (
    <Link to={itemHref(item.uri, scope, item.locator, item.revision)}>
      {title || item.uri} · {t('Revision {revision}', { revision: item.revision })}
      {item.locator && ` · ${readableLocator(item.locator)}`}
    </Link>
  );
}

export function RevisionLineage({ uri, locator, revision, currentRevision, scope }: {
  uri: string;
  locator: string;
  revision: string;
  currentRevision: string;
  scope: Scope;
}) {
  const { sphere, project, world } = scope;
  const [results, setResults] = useState<LineageResponse | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const [pageError, setPageError] = useState(false);
  const [paging, setPaging] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [showForm, setShowForm] = useState(false);
  const query = { scope, source: { uri, revision: revision || null }, direction: 'both' };

  useEffect(() => {
    const abort = new AbortController();
    setResults(null);
    setError(false);
    postJson<LineageResponse>('/api/store/derivatives', {
      scope: { sphere, project, world }, source: { uri, revision: revision || null }, direction: 'both',
    }, abort.signal)
      .then(setResults)
      .catch(() => { if (!abort.signal.aborted) setError(true); });
    return () => abort.abort();
  }, [uri, revision, sphere, project, world, retry]);

  async function loadMore() {
    if (!results?.next_cursor) return;
    setPaging(true);
    setPageError(false);
    try {
      const next = await postJson<LineageResponse>('/api/store/derivatives', { ...query, cursor: results.next_cursor });
      setResults({ ...next, items: [...results.items, ...next.items] });
    } catch {
      setPageError(true);
    } finally {
      setPaging(false);
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const field = (name: string) => String(data.get(name) ?? '').trim();
    setSaving(true);
    setSaveError('');
    try {
      await postJson('/api/store/link_revision', {
        scope, request_id: recordId(),
        source: { uri, revision: field('sourceRevision'), locator: field('sourceLocator') || null },
        result: { uri: field('resultUri'), revision: field('resultRevision'), locator: field('resultLocator') || null },
        relation: field('relation'),
      });
      setShowForm(false);
      setRetry((value) => value + 1);
    } catch (reason) {
      setSaveError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="mp-item__links" id="revision-links" tabIndex={-1} data-testid="revision-lineage">
      <h2>{t('Revision links')}</h2>
      {(revision || currentRevision) && <RevisionImpact uri={uri} locator={locator}
        revision={revision || currentRevision} scope={scope} refresh={retry} />}
      {!results && !error && <Skeleton label={t('Loading revision links')} height="36px" />}
      {error && <p role="status">{t('Revision links could not be loaded.')} <button type="button" onClick={() => setRetry(retry + 1)}>{t('Retry')}</button></p>}
      {results && !results.items.length && <p className="fs-muted">{t('No revision links recorded.')}</p>}
      {!!results?.items.length && (
        <ul className="mp-item__linklist">
          {results.items.map(edge => (
            <li key={edge.edge_id}>
              <RevisionLink item={edge.result} title={edge.result_title} scope={scope} />
              <span className="fs-chip">{t(RELATIONS[edge.relation])}</span>
              <RevisionLink item={edge.source} title={edge.source_title} scope={scope} />
            </li>
          ))}
        </ul>
      )}
      {results?.next_cursor && <Button size="sm" label={t(pageError ? 'Retry' : 'Load more')} loading={paging} onClick={() => void loadMore()} />}
      <Button size="sm" label={t(showForm ? 'Cancel' : 'Add revision link')} onClick={() => setShowForm(!showForm)} />
      {showForm && (
        <form className="mp-lineage-form" onSubmit={(event) => void save(event)}>
          <label>{t('Source revision')} <input name="sourceRevision" required defaultValue={revision || currentRevision} /></label>
          <label>{t('Source locator')} <input name="sourceLocator" defaultValue={locator} /></label>
          <label>{t('Relation')} <select name="relation" defaultValue="derived_from">
            {Object.entries(RELATIONS).map(([value, name]) => <option key={value} value={value}>{t(name)}</option>)}
          </select></label>
          <label>{t('Result address')} <input name="resultUri" required placeholder="hoard://" /></label>
          <label>{t('Result revision')} <input name="resultRevision" required /></label>
          <label>{t('Result locator')} <input name="resultLocator" /></label>
          <Button type="submit" variant="primary" label={t('Save link')} loading={saving} />
          {saveError && <p role="alert">{t('The revision link could not be saved.')} {saveError}</p>}
        </form>
      )}
    </section>
  );
}
