import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router';
import { itemHref } from '../adapters/mopple';
import { listHref, listRequest, type ListSummary, type ReadingList } from '../adapters/readingLists';
import { Button, EmptyState } from '../components';
import { FamilyLink } from '../components/FamilyLinks';
import { Proposals } from '../components/Proposals';
import { t, tn } from '../i18n';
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
  const returnToLibrary = useLocation().state?.library ?? '/library';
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
      return Boolean(result.list);
    } catch {
      setError(t('The reading list could not be updated.'));
      return false;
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
        <Link to={returnToLibrary}>{t('Library')}</Link>
      </header>
      <form className="mp-filters" onSubmit={create}>
        <label>{t('List name')} <input name="name" required /></label>
        <Button type="submit" size="sm" label={t('Create reading list')} loading={saving} />
      </form>
      {(!id || list?.id === id) && <ReferenceImport key={id} list={id ? list : null} saving={saving} change={change} />}
      {loading && <p role="status">{t('Loading reading lists…')}</p>}
      {error && <p role="alert">{error} <button type="button" onClick={() => setReload(value => value + 1)}>{t('Retry')}</button></p>}
      {!!lists.length && <nav aria-label={t('Reading lists')} className="mp-reading-lists__nav">
        {lists.map(option => <Link key={option.id} to={listHref(option.id)} data-hoard-thing={`hoard://mopple/reading-list/${encodeURIComponent(option.id)}`} data-hoard-title={option.name} aria-current={option.id === id ? 'page' : undefined}>
          {option.name} <span className="fs-muted">({option.count})</span>
        </Link>)}
      </nav>}
      {!loading && !error && !list && !lists.length && !id && <EmptyState
        title={t('No reading lists yet.')} body={t('Create a list or add a source from its item page.')} />}
      {!loading && !error && !list && id && <p role="status">{t('Reading list not found.')}</p>}
      {!loading && list && list.id === id && <section data-testid="reading-list-detail">
        <h2 data-proposal-path="name">{list.name}</h2>
        <Proposals key={`p${list.id}`} uri={`hoard://mopple/reading-list/${encodeURIComponent(list.id)}`} root=".mp-reading-lists" onApplied={() => setReload(value => value + 1)} />
        {!!list.entries.length && <ReferenceCopy key={list.id} list={list} />}
        {!!list.entries.length && <ProjectReference key={list.entries.map(entry => entry.id).join('-')} listId={list.id} />}
        {!list.entries.length && <p className="fs-muted">{t('This list has no sources yet.')}</p>}
        <ul className="mp-list" data-proposal-path="entries">
          {list.entries.map(entry => <li className="mp-reading-lists__entry" key={entry.id} data-proposal-path={`entries/${encodeURIComponent(entry.id)}`} data-hoard-thing={entry.uri} data-hoard-title={entry.title}>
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

function ReferenceImport({ list, saving, change }: {
  list: ReadingList | null;
  saving: boolean;
  change: (fields: Record<string, unknown>) => Promise<boolean>;
}) {
  const [error, setError] = useState('');
  const [imported, setImported] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    setError('');
    setImported(false);
    let entries;
    let bundleName;
    try {
      const bundle = JSON.parse(String(values.get('bundle')));
      entries = Array.isArray(bundle) ? bundle : bundle?.entries;
      bundleName = typeof bundle?.name === 'string' ? bundle.name : '';
      if (!Array.isArray(entries)) throw new Error();
    } catch {
      setError(t('Paste a list of references in JSON format.'));
      return;
    }
    const name = String(values.get('name') ?? '').trim() || bundleName;
    if (!list && !name.trim()) {
      setError(t('Enter a name for the imported list.'));
      return;
    }
    if (await change({action: 'import', id: list?.id, name, entries})) {
      form.reset();
      setImported(true);
    }
  }

  return <details className="mp-reading-lists__import">
    <summary>{t('Import references')}</summary>
    <form className="mp-reading-lists__import-form" onSubmit={submit}>
      {list
        ? <p>{t('Add references to {name}', {name: list.name})}</p>
        : <label>{t('List name (optional if included in the references)')} <input name="name" /></label>}
      <label>{t('References in JSON format')} <textarea name="bundle" rows={4} required /></label>
      <Button type="submit" size="sm" label={t('Import')} loading={saving} />
      {error && <p role="alert">{error}</p>}
      {imported && <p role="status">{t('References imported.')}</p>}
    </form>
  </details>;
}

interface Skipped {id: string; title: string; reason: string}

function omission(reason: string) {
  switch (reason) {
    case 'revision': return t('The saved revision is unavailable.');
    case 'locator': return t('The saved passage was not found.');
    case 'select_passage': return t('Add a specific passage from this document.');
    case 'empty': return t('There is no text to quote.');
    case 'too_long': return t('The passage is too long to quote in full.');
    case 'locator_too_long': return t('The locator is too long.');
    case 'uri_too_long': return t('The address is too long.');
    case 'pack_limit': return t('Split the list to fit more passages.');
    default: return t('The source is unavailable in this scope.');
  }
}

function ReferenceCopy({ list }: { list: ReadingList }) {
  const [feedback, setFeedback] = useState('');
  const [busy, setBusy] = useState(false);
  const [skipped, setSkipped] = useState<Skipped[]>([]);
  const [manual, setManual] = useState('');
  const entries = new Map(list.entries.map(entry => [entry.id, entry]));
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function copyEvidence() {
    setFeedback('');
    setManual('');
    setSkipped([]);
    setBusy(true);
    const abort = new AbortController();
    pending.current = abort;
    try {
      const result = await listRequest<{pack: {claims: unknown[]}; skipped: Skipped[]}>(
        {action: 'evidence', id: list.id}, abort.signal,
      );
      if (abort.signal.aborted) return;
      setSkipped(result.skipped);
      const count = result.pack.claims.length;
      if (!count) {
        setFeedback(t('No passages could be copied.'));
        return;
      }
      const text = JSON.stringify(result.pack, null, 2);
      try {
        await navigator.clipboard.writeText(text);
        setFeedback(tn(count, 'Copied one passage for Writer.', 'Copied {n} passages for Writer.'));
      } catch {
        setManual(text);
        setFeedback(t('Select and copy the evidence pack below.'));
      }
    } catch {
      setFeedback(t('The evidence pack could not be prepared.'));
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    setManual('');
    setSkipped([]);
    try {
      const entries = list.entries.map(({uri, title, locator, revision, scope}) => ({uri, title, locator, revision, scope}));
      await navigator.clipboard.writeText(JSON.stringify({name: list.name, entries}, null, 2));
      setFeedback(t('References copied.'));
    } catch {
      setFeedback(t('The references could not be copied.'));
    }
  }

  return <div className="mp-reading-lists__copy">
    <Button size="sm" variant="ghost" label={t('Copy references')} disabled={busy} onClick={() => void copy()} />
    <Button size="sm" label={t('Copy passages for Writer')} loading={busy} onClick={() => void copyEvidence()} />
    {feedback && <span role="status">{feedback}</span>}
    {manual && <textarea readOnly value={manual} aria-label={t('Evidence pack')} rows={4} onFocus={e => e.target.select()} />}
    {!!skipped.length && <details className="mp-reading-lists__omitted">
      <summary>{tn(skipped.length, 'One reference omitted', '{n} references omitted')}</summary>
      <ul>{skipped.map(({id, title, reason}) => {
        const entry = entries.get(id);
        return <li key={id}>
          {entry ? <Link to={itemHref(entry.uri, entry.scope, entry.locator, entry.revision ?? undefined)}
            state={{readingList: listHref(list.id), readingListName: list.name}}>
            {title}{entry.locator && ' · ' + readableLocator(entry.locator)}
          </Link> : title} — {omission(reason)}
        </li>;
      })}</ul>
    </details>}
  </div>;
}
