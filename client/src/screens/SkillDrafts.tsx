import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { BookMarked, Check, FileText, RefreshCw, Search, Trash2, Wand2 } from 'lucide-react';
import { Button, EmptyState, Skeleton } from '../components';
import * as api from '../adapters/skills';
import type { Draft, DraftSource, DraftSummary } from '../adapters/skills';
import { NoteMarkdown } from './brain/NoteMarkdown';
import { t } from '../i18n';
import './quality.css';

const NO_INDEX = new Map<string, { path: string; title: string }>();
const reason = (err: unknown) => (err instanceof Error ? err.message : String(err));
const STATE: Record<string, string> = { draft: 'Draft', published: 'Published', discarded: 'Discarded' };

/** Start a draft: pick a saved source of the family, or give a file or folder of notes. */
function NewDraft({ onMade }: { onMade: (draft: Draft) => void }) {
  const [query, setQuery] = useState('');
  const [found, setFound] = useState<DraftSource[] | null>(null);
  const [picked, setPicked] = useState<DraftSource | null>(null);
  const [path, setPath] = useState('');
  const [focus, setFocus] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function look(event: FormEvent) {
    event.preventDefault();
    setError('');
    try {
      setFound((await api.draftSources(query)).sources);
    } catch (err) {
      setError(reason(err));
    }
  }

  async function write() {
    setBusy(true);
    setError('');
    try {
      const draft = await api.createDraft(picked ? { uri: picked.uri, focus } : { path: path.trim(), focus });
      setPicked(null);
      setPath('');
      onMade(draft);
    } catch (err) {
      setError(reason(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="mp-drafts__new hoard-card" aria-label={t('New draft')} data-testid="draft-new">
      <h3>{t('New draft from a saved source')}</h3>
      <p className="fs-muted">{t('A video digest, a book, an article or your notes become a skill draft you review before it enters the bank.')}</p>
      <form className="mp-filters" onSubmit={(event) => void look(event)}>
        <label>{t('Saved source')} <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t('Words of the title or the text')} data-testid="draft-source-q" /></label>
        <Button type="submit" label={t('Search')} icon={Search} />
      </form>
      {found && found.length === 0 && <p className="fs-muted">{t('No saved source matches.')}</p>}
      {!!found?.length && (
        <ul className="mp-drafts__sources" data-testid="draft-sources">
          {found.map((source) => (
            <li key={source.uri}>
              <label>
                <input type="radio" name="draft-source" checked={picked?.uri === source.uri} onChange={() => { setPicked(source); setPath(''); }} />
                <strong>{source.title || source.uri}</strong>
                <span className="fs-muted"> · {source.app || source.origin_app} · {source.kind}</span>
              </label>
            </li>
          ))}
        </ul>
      )}
      <label className="mp-drafts__path">{t('Or a file or folder on this computer')}
        <input value={path} onChange={(e) => { setPath(e.target.value); if (e.target.value) setPicked(null); }} placeholder="E:\\Apuntes\\Máster" data-testid="draft-path" />
      </label>
      <label className="mp-drafts__path">{t('Focus (optional)')}
        <input value={focus} onChange={(e) => setFocus(e.target.value)} placeholder={t('What the skill should be about')} data-testid="draft-focus" />
      </label>
      <Button variant="primary" label={busy ? t('Writing the draft…') : t('Write draft')} icon={Wand2} loading={busy}
        disabled={!picked && !path.trim()} onClick={() => void write()} testId="draft-write" />
      {error && <p className="fs-notice" role="alert">{error}</p>}
    </section>
  );
}

const noop = () => undefined;

/** One draft: preview or edit it, check its source, write it again, publish or discard it. */
function DraftView({ id, onChanged }: { id: string; onChanged: () => void }) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [body, setBody] = useState('');
  const [busy, setBusy] = useState('');
  const [note, setNote] = useState('');
  const [error, setError] = useState('');

  const show = useCallback((next: Draft) => {
    setDraft(next);
    setName(next.name);
    setDescription(next.description);
    setBody(next.body);
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    setDraft(null);
    setEditing(false);
    setNote('');
    setError('');
    api.loadDraft(id, ctrl.signal).then(show).catch((err: unknown) => { if (!ctrl.signal.aborted) setError(reason(err)); });
    return () => ctrl.abort();
  }, [id, show]);

  async function act(label: string, run: () => Promise<void>) {
    setBusy(label);
    setError('');
    try {
      await run();
      onChanged();
    } catch (err) {
      setError(reason(err));
    } finally {
      setBusy('');
    }
  }

  if (error && !draft) return <p className="fs-notice" role="alert">{error}</p>;
  if (!draft) return <Skeleton label={t('Loading draft')} count={6} />;
  const closed = draft.state !== 'draft';

  return (
    <article className="mp-skilldetail" data-testid="draft-detail">
      <header>
        {editing ? (
          <>
            <label className="mp-drafts__path">{t('Name')}<input value={name} onChange={(e) => setName(e.target.value)} data-testid="draft-name" /></label>
            <label className="mp-drafts__path">{t('When to use it (one sentence)')}<textarea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} data-testid="draft-description" /></label>
          </>
        ) : (
          <>
            <h2 className="hoard-display">{draft.name}</h2>
            <p>{draft.description || <em className="fs-muted">{t('No description yet')}</em>}</p>
          </>
        )}
        <p className="mp-skilldetail__facts fs-muted">
          <span className="mp-badge" data-tone={draft.state === 'published' ? 'shelved' : 'candidate'}>{t(STATE[draft.state])}</span>
          <span><FileText size={12} aria-hidden /> {draft.source.title}{draft.source.app ? ` · ${draft.source.app}` : ''}</span>
          <span>{draft.model ? t('Written by {model}', { model: draft.model }) : t('Outline without a model')}</span>
          <span>{t('{n} of {of} passages read', { n: draft.read.passages, of: draft.read.of })}</span>
          {draft.slug && <span>{t('In the bank as {slug}', { slug: draft.slug })}</span>}
        </p>
        {draft.warnings.map((warning) => <p key={warning} className="fs-notice" data-tone="warning">{warning}</p>)}
        {note && <p className="fs-notice" data-testid="draft-note">{note}</p>}
        {error && <p className="fs-notice" role="alert">{error}</p>}
        <div className="mp-skilldetail__actions">
          {!closed && !editing && <Button label={t('Edit')} onClick={() => setEditing(true)} testId="draft-edit" />}
          {editing && <Button variant="primary" label={t('Save changes')} loading={busy === 'save'} testId="draft-save"
            onClick={() => void act('save', async () => { show(await api.editDraft(draft.id, { name, description, body })); setEditing(false); })} />}
          {!closed && !editing && <Button variant="primary" icon={Check} label={t('Publish in the bank')} loading={busy === 'publish'} testId="draft-publish"
            onClick={() => void act('publish', async () => { const out = await api.publishDraft(draft.id); show(out.draft); setNote(t('Published as {slug}.', { slug: out.skill.slug })); })} />}
          <Button icon={RefreshCw} label={t('Has the source changed?')} loading={busy === 'check'} testId="draft-check"
            onClick={() => void act('check', async () => { const c = await api.checkDraft(draft.id); setNote(c.error ?? (c.stale ? t('The source changed since this draft was written.') : t('The source is as it was.'))); })} />
          {draft.state !== 'discarded' && <Button icon={Wand2} label={t('Write again')} loading={busy === 'again'} testId="draft-again"
            onClick={() => void act('again', async () => show(await api.regenerateDraft(draft.id)))} />}
          {!closed && <Button variant="danger" icon={Trash2} label={t('Discard')} loading={busy === 'discard'} testId="draft-discard"
            onClick={() => void act('discard', async () => show(await api.discardDraft(draft.id)))} />}
        </div>
      </header>
      {editing
        ? <textarea className="mp-drafts__body" rows={24} value={body} onChange={(e) => setBody(e.target.value)} data-testid="draft-body" />
        : <div className="mp-skilldetail__body"><NoteMarkdown body={draft.body} index={NO_INDEX} onOpenNote={noop} onCreateNote={noop} /></div>}
    </article>
  );
}

/** The Drafts tab of the Skills screen. */
export function SkillDrafts({ onChanged }: { onChanged: () => void }) {
  const [drafts, setDrafts] = useState<DraftSummary[] | null>(null);
  const [current, setCurrent] = useState('');
  const [error, setError] = useState('');

  const load = useCallback(() => {
    api.loadDrafts().then((out) => setDrafts(out.drafts)).catch((err: unknown) => setError(reason(err)));
  }, []);
  useEffect(load, [load]);

  const changed = useCallback(() => { load(); onChanged(); }, [load, onChanged]);

  return (
    <div className="mp-skills mp-drafts" data-testid="skill-drafts">
      <div className="mp-skills__left">
        <NewDraft onMade={(draft) => { setCurrent(draft.id); changed(); }} />
        {error && <p className="fs-notice" role="alert">{error}</p>}
        {drafts === null && !error && <Skeleton label={t('Loading drafts')} count={3} />}
        {drafts && drafts.length === 0 && <EmptyState icon={BookMarked} title={t('No drafts yet')} body={t('Pick a saved source above to write the first one.')} headingLevel={3} />}
        <ul className="mp-list mp-drafts__rows">
          {(drafts ?? []).map((draft) => (
            <li key={draft.id}>
              <button type="button" className="mp-skill hoard-card" aria-current={current === draft.id} onClick={() => setCurrent(draft.id)} data-testid="draft-row">
                <span className="mp-skill__head"><strong>{draft.name}</strong><span className="mp-badge" data-tone={draft.state === 'published' ? 'shelved' : 'candidate'}>{t(STATE[draft.state])}</span></span>
                <span className="mp-skill__desc">{draft.description}</span>
                <span className="mp-skill__meta fs-muted">{draft.source.title}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <div className="mp-skills__right">
        {current ? <DraftView id={current} onChanged={changed} /> : <p className="fs-muted">{t('Choose a draft to read it before publishing.')}</p>}
      </div>
    </div>
  );
}
