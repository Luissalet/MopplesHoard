import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { useSearchParams } from 'react-router';
import { AlertTriangle, Archive, BookMarked, Check, Plus, RefreshCw, Search, Sprout, ThumbsDown, ThumbsUp, Trash2, X } from 'lucide-react';
import { Button, EmptyState, Skeleton } from '../components';
import * as api from '../adapters/skills';
import type { AppView, FamilyApp, Filters, Gap, Skill, SkillSummary, Source, Stats, Suggested, TagCount } from '../adapters/skills';
import { NoteMarkdown } from './brain/NoteMarkdown';
import { t, tn, useLang } from '../i18n';
import { ProcedureExamples } from './ProcedureExamples';
import { SkillDrafts } from './SkillDrafts';
import './skills.css';

type Tab = 'find' | 'drafts' | 'examples' | 'apps' | 'sources' | 'gaps';
const NO_INDEX = new Map<string, { path: string; title: string }>();
const FACET_ORDER = ['domain', 'task', 'tech', 'output', 'app', 'other'];
const FACET_LABEL: Record<string, string> = { domain: 'Field', task: 'Kind of job', tech: 'Technology', output: 'Result', app: 'App', other: 'Other tags' };
const STATE_LABEL: Record<string, string> = { shelved: 'Shelved', candidate: 'Candidate', retired: 'Retired' };
const REUSE_LABEL: Record<string, string> = { free: 'Free to reuse', reference: 'Reference only', check: 'Licence not checked' };
const noop = () => undefined;
const reason = (err: unknown) => (err instanceof Error ? err.message : String(err));
const percent = (n: number) => `${Math.round(n * 100)}%`;

/**
 * Skill files are often hard-wrapped at a column. Join the lines of a plain
 * paragraph so it reads as one; leave lists, headings, quotes, tables, code
 * and deliberate breaks (two trailing spaces or a backslash) alone.
 */
export function unwrap(body: string): string {
  const out: string[] = [];
  let fenced = false;
  let joinable = false;
  for (const line of body.replace(/\r\n/g, '\n').split('\n')) {
    if (/^\s*(```|~~~)/.test(line)) {
      fenced = !fenced;
      out.push(line);
      joinable = false;
      continue;
    }
    const plain = !fenced && line.trim() !== '' && !/^(\s{4,}|\s*([-*+>#|]|\d+[.)])(\s|$)|\s*(-{3,}|={3,}|\*{3,})\s*$)/.test(line);
    if (plain && joinable) out[out.length - 1] += ` ${line.trimStart()}`;
    else out.push(line);
    joinable = !fenced && line.trim() !== '' && !/( {2}|\\)$/.test(line) && !/^\s*(#|\||(-{3,}|={3,}|\*{3,})\s*$)/.test(line);
  }
  return out.join('\n');
}

/** Why a skill was suggested, in one line. */
export function whyLine(skill: SkillSummary): string {
  const why = skill.why;
  if (!why) return '';
  const parts: string[] = [];
  if (why.matched_tags.length) parts.push(`${t('tags')}: ${why.matched_tags.join(', ')}`);
  if (why.matched_terms.length) parts.push(`${t('words')}: ${why.matched_terms.join(', ')}`);
  if (why.signals.meaning) parts.push(t('close in meaning'));
  return parts.join(' · ');
}

function SkillRow({ skill, current, onOpen }: { skill: SkillSummary; current: boolean; onOpen: () => void }) {
  return (
    <li data-hoard-thing={`hoard://mopple/skill/${encodeURIComponent(skill.slug)}`} data-hoard-type="text" data-hoard-title={skill.name}>
      <button type="button" className="mp-skill hoard-card" aria-current={current} onClick={onOpen} data-testid="skill-row">
        <span className="mp-skill__head">
          <strong>{skill.name}</strong>
          {skill.state === 'candidate' && <span className="mp-badge" data-tone="candidate">{t('Candidate')}</span>}
          {skill.flags.length > 0 && <AlertTriangle size={14} aria-label={t('Flagged')} className="mp-skill__flag" />}
          <span className="mp-skill__trust" title={t('Trust')}>{percent(skill.trust)}</span>
        </span>
        <span className="mp-skill__desc">{skill.description}</span>
        <span className="mp-skill__meta fs-muted">
          {skill.source_label}
          {whyLine(skill) && ` · ${whyLine(skill)}`}
        </span>
      </button>
    </li>
  );
}

function Detail({ slug, need, onChanged }: { slug: string; need: string; onChanged: () => void }) {
  const [skill, setSkill] = useState<Skill | null>(null);
  const [error, setError] = useState('');
  const [file, setFile] = useState<{ path: string; text: string } | null>(null);
  const [tag, setTag] = useState('');
  const [said, setSaid] = useState('');

  useEffect(() => {
    const ctrl = new AbortController();
    setSkill(null);
    setFile(null);
    setError('');
    setSaid('');
    api.loadSkill(slug, ctrl.signal).then(setSkill).catch((err: unknown) => {
      if (!ctrl.signal.aborted) setError(reason(err));
    });
    return () => ctrl.abort();
  }, [slug]);

  const act = useCallback(async (run: () => Promise<Skill>, done = '') => {
    try {
      setSkill(await run());
      setSaid(done);
      setError('');
      onChanged();
    } catch (err) {
      setError(reason(err));
    }
  }, [onChanged]);

  if (error && !skill) return <p className="fs-notice" role="alert">{error}</p>;
  if (!skill) return <Skeleton label={t('Loading skill')} count={6} />;

  return (
    <article className="mp-skilldetail" data-testid="skill-detail">
      <header>
        <h2 className="hoard-display">{skill.name}</h2>
        <p>{skill.description}</p>
        <p className="mp-skilldetail__facts fs-muted">
          <span className="mp-badge" data-tone={skill.state}>{t(STATE_LABEL[skill.state])}</span>
          <span>{t('Trust')} {percent(skill.trust)}</span>
          <span>{tn(skill.uses, 'used {n} time', 'used {n} times')}</span>
          <span>{skill.helpful} <ThumbsUp size={12} aria-label={t('helpful')} /> · {skill.unhelpful} <ThumbsDown size={12} aria-label={t('not helpful')} /></span>
          <span>{skill.source_label}</span>
          <span data-reuse={skill.reuse}>{skill.license || t('no licence found')} · {t(REUSE_LABEL[skill.reuse])}</span>
          {skill.origin_url && <a className="fs-link" href={skill.origin_url} target="_blank" rel="noreferrer">{t('Original')}</a>}
        </p>
        {skill.review && (
          <p className="fs-muted" data-testid="skill-review">
            {t('First reading by the local model')}: {skill.review.quality}/5
            {!skill.review.procedure && ` · ${t('not a procedure')}`}
            {skill.review.reason && ` · ${skill.review.reason}`}
          </p>
        )}
        {skill.flags.length > 0 && (
          <p className="fs-notice" data-tone="warning" data-testid="skill-flags">
            <AlertTriangle size={14} aria-hidden /> {t('Read before following it. The text contains: {flags}', { flags: skill.flags.join(', ') })}
          </p>
        )}
        {skill.duplicate_of && <p className="fs-muted">{t('Near copy of {slug}', { slug: skill.duplicate_of })}</p>}
        <div className="mp-tags">
          {skill.tags.map((name) => (
            <span key={name} className="fs-chip mp-tag" data-auto={skill.auto_tags.includes(name) || undefined}>
              {name}
              <button type="button" aria-label={t('Remove tag {tag}', { tag: name })} onClick={() => act(() => api.curate(skill.slug, { remove_tags: [name] }))}><X size={11} /></button>
            </span>
          ))}
          <form className="mp-tags__add" onSubmit={(e: FormEvent) => { e.preventDefault(); if (tag.trim()) { void act(() => api.curate(skill.slug, { add_tags: [tag.trim()] })); setTag(''); } }}>
            <input value={tag} onChange={(e) => setTag(e.target.value)} placeholder={t('Add a tag')} aria-label={t('Add a tag')} data-testid="skill-addtag" />
          </form>
        </div>
        <div className="mp-skilldetail__actions">
          <Button size="sm" icon={Check} label={t('I used it')} onClick={() => act(() => api.feedback(skill.slug, 'used', need), t('Noted.'))} testId="skill-used" />
          <Button size="sm" icon={ThumbsUp} label={t('It helped')} onClick={() => act(() => api.feedback(skill.slug, 'helpful', need), t('Noted. Its trust goes up.'))} testId="skill-helpful" />
          <Button size="sm" icon={ThumbsDown} label={t('It did not help')} onClick={() => act(() => api.feedback(skill.slug, 'unhelpful', need), t('Noted. Its trust goes down.'))} testId="skill-unhelpful" />
          {skill.state !== 'shelved' && <Button size="sm" variant="primary" icon={BookMarked} label={t('Shelve')} title={t('Mark as reviewed')} onClick={() => act(() => api.curate(skill.slug, { state: 'shelved' }))} testId="skill-shelve" />}
          {skill.state !== 'retired' && <Button size="sm" variant="ghost" icon={Archive} label={t('Retire')} title={t('Keep it stored but never suggest it')} onClick={() => act(() => api.curate(skill.slug, { state: 'retired' }))} testId="skill-retire" />}
        </div>
        {said && <p className="fs-muted" role="status">{said}</p>}
        {error && <p className="fs-notice" role="alert">{error}</p>}
      </header>
      {skill.files.length > 0 && (
        <div className="mp-skilldetail__files">
          <span className="fs-muted">{t('Files')}:</span>
          <button type="button" className="fs-chip" data-on={file === null || undefined} onClick={() => setFile(null)}>SKILL.md</button>
          {skill.files.map((f) => (
            <button key={f.path} type="button" className="fs-chip" data-on={file?.path === f.path || undefined}
              onClick={() => api.loadFile(skill.slug, f.path).then(setFile).catch((err: unknown) => setError(reason(err)))}>{f.path}</button>
          ))}
        </div>
      )}
      <div className="mp-skilldetail__body" data-testid="skill-body">
        {file ? <pre>{file.text}</pre> : <NoteMarkdown body={unwrap(skill.body)} index={NO_INDEX} onOpenNote={noop} onCreateNote={noop} />}
      </div>
    </article>
  );
}

function Find({ stats, onChanged }: { stats: Stats | null; onChanged: () => void }) {
  const lang = useLang();
  const [need, setNeed] = useState('');
  const [asked, setAsked] = useState('');
  const [filters, setFilters] = useState<Filters>({ q: '', tags: [], category: '', state: '', source: '' });
  const [tags, setTags] = useState<TagCount[]>([]);
  const [items, setItems] = useState<SkillSummary[] | null>(null);
  const [total, setTotal] = useState(0);
  const [served, setServed] = useState(true);
  // A skill's own address (/skills?skill=<slug>) opens it.
  const linked = useSearchParams()[0].get('skill') ?? '';
  const [open, setOpen] = useState(linked);
  const shown = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!linked) return;
    setOpen(linked);
    // On a narrow screen the procedure sits under the whole list.
    if (!window.matchMedia?.('(max-width: 900px)').matches) return;
    shown.current?.scrollIntoView?.();
    // Only down: whatever is wider than the screen stays where it was.
    const main = shown.current?.closest('.mp-main');
    if (main) main.scrollLeft = 0;
  }, [linked, items === null]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [facet, setFacet] = useState('domain');

  useEffect(() => {
    const ctrl = new AbortController();
    api.loadTags(lang, ctrl.signal).then((r) => setTags(r.tags)).catch(noop);
    return () => ctrl.abort();
  }, [lang, stats?.skills]);

  useEffect(() => {
    if (asked) return undefined;
    const ctrl = new AbortController();
    api.browse(filters, ctrl.signal).then((r) => { setItems(r.items); setTotal(r.total); setError(''); }).catch((err: unknown) => {
      if (!ctrl.signal.aborted) setError(reason(err));
    });
    return () => ctrl.abort();
  }, [filters, asked, stats?.skills]);

  async function ask(event: FormEvent) {
    event.preventDefault();
    const text = need.trim();
    if (!text) { setAsked(''); return; }
    setBusy(true);
    try {
      const result = await api.recommend(text);
      setItems(result.items);
      setTotal(result.items.length);
      setServed(result.served);
      setAsked(text);
      setOpen(result.items[0]?.slug ?? '');
      setError('');
      onChanged();
    } catch (err) {
      setError(reason(err));
    } finally {
      setBusy(false);
    }
  }

  const byFacet = useMemo(() => {
    const groups: Record<string, TagCount[]> = {};
    for (const tag of tags) (groups[tag.facet] ??= []).push(tag);
    return groups;
  }, [tags]);
  const toggle = (tag: string) => setFilters((f) => ({ ...f, tags: f.tags.includes(tag) ? f.tags.filter((x) => x !== tag) : [...f.tags, tag] }));
  const categories = Object.entries(stats?.categories ?? {}).filter(([c, n]) => c !== 'uncategorized' && n >= 3).map(([c]) => c);

  return (
    <div className="mp-skills">
      <div className="mp-skills__left">
        <form className="mp-filters" onSubmit={ask} role="search">
          <label className="mp-filters__query">
            <span>{t('What is the work?')}</span>
            <input type="search" value={need} onChange={(e) => { setNeed(e.target.value); if (!e.target.value) setAsked(''); }}
              placeholder={t('For example: review a pull request before merging')} data-testid="skills-need" />
          </label>
          <Button type="submit" variant="primary" icon={Search} label={t('Recommend')} loading={busy} disabled={!need.trim()} testId="skills-recommend" />
        </form>
        {!asked && (
          <>
            <div className="mp-filters">
              <label>
                <span>{t('Contains')}</span>
                <input value={filters.q} onChange={(e) => setFilters({ ...filters, q: e.target.value })} data-testid="skills-q" />
              </label>
              <label>
                <span>{t('Category')}</span>
                <select value={filters.category} onChange={(e) => setFilters({ ...filters, category: e.target.value })} data-testid="skills-category">
                  <option value="">{t('Any')}</option>
                  {categories.map((c) => <option key={c} value={c}>{c}</option>)}
                </select>
              </label>
              <label>
                <span>{t('State')}</span>
                <select value={filters.state} onChange={(e) => setFilters({ ...filters, state: e.target.value })} data-testid="skills-state">
                  <option value="">{t('Shelved and candidates')}</option>
                  {Object.keys(STATE_LABEL).map((s) => <option key={s} value={s}>{t(STATE_LABEL[s])}</option>)}
                </select>
              </label>
            </div>
            <div className="mp-facets" data-testid="skills-facets">
              <div className="mp-facets__tabs" role="tablist">
                {FACET_ORDER.filter((f) => byFacet[f]?.length).map((f) => (
                  <button key={f} type="button" role="tab" aria-selected={facet === f} className="mp-facets__tab" onClick={() => setFacet(f)}>{t(FACET_LABEL[f])}</button>
                ))}
              </div>
              <div className="mp-tags">
                {filters.tags.filter((name) => !(byFacet[facet] ?? []).slice(0, 40).some((x) => x.tag === name)).map((name) => (
                  <button key={name} type="button" className="fs-chip" data-on onClick={() => toggle(name)}>{name}</button>
                ))}
                {(byFacet[facet] ?? []).slice(0, 40).map((tag) => (
                  <button key={tag.tag} type="button" className="fs-chip" data-on={filters.tags.includes(tag.tag) || undefined} onClick={() => toggle(tag.tag)} data-testid={`tag-${tag.tag}`}>
                    {tag.label} <span className="mp-tags__n">{tag.count}</span>
                  </button>
                ))}
              </div>
            </div>
          </>
        )}
        {error && <p className="fs-notice" role="alert" data-testid="skills-error">{error}</p>}
        {asked && !served && (
          <p className="fs-notice" data-tone="warning" data-testid="skills-gap">
            {t('No skill clearly covers this. It was noted as a gap so the bank can look for one.')}
          </p>
        )}
        <p className="fs-muted" data-testid="skills-count">
          {asked ? tn(total, '{n} suggestion', '{n} suggestions') : tn(total, '{n} skill', '{n} skills')}
          {asked && <> · <button type="button" className="fs-link" onClick={() => { setAsked(''); setNeed(''); }}>{t('Back to the whole bank')}</button></>}
        </p>
        {items === null && !error && <Skeleton label={t('Loading skills')} count={6} />}
        {items !== null && items.length === 0 && !asked && (
          <EmptyState title={t('No skills here')} body={stats && stats.skills === 0 ? t('Add a source in the Sources tab to fill the bank.') : t('Nothing matches these filters.')} />
        )}
        <ul className="mp-list" data-testid="skills-list">
          {(items ?? []).map((skill) => <SkillRow key={skill.slug} skill={skill} current={open === skill.slug} onOpen={() => setOpen(skill.slug)} />)}
        </ul>
      </div>
      <div className="mp-skills__right" ref={shown}>
        {open ? <Detail slug={open} need={asked} onChanged={onChanged} /> : <EmptyState title={t('Pick a skill')} body={t('Its procedure, tags and record appear here.')} />}
      </div>
    </div>
  );
}

function Sources({ stats, onChanged }: { stats: Stats | null; onChanged: () => void }) {
  const [sources, setSources] = useState<Source[] | null>(null);
  const [suggested, setSuggested] = useState<Suggested[]>([]);
  const [kind, setKind] = useState<'github' | 'folder'>('github');
  const [location, setLocation] = useState('');
  const [busy, setBusy] = useState('');
  const [note, setNote] = useState('');
  const [error, setError] = useState('');

  const load = useCallback(() => {
    api.loadSources().then((r) => { setSources(r.sources); setSuggested(r.suggested); }).catch((err: unknown) => setError(reason(err)));
  }, []);
  useEffect(load, [load]);

  async function run(key: string, work: () => Promise<string>) {
    setBusy(key);
    setError('');
    try {
      setNote(await work());
      load();
      onChanged();
    } catch (err) {
      setError(reason(err));
    } finally {
      setBusy('');
    }
  }
  const add = (source: Suggested) => run(`add:${source.location}`, async () => {
    const r = await api.addSource(source);
    return t('{label}: {n} skills added', { label: r.source.label, n: r.scan?.added ?? 0 });
  });

  return (
    <div className="mp-sources">
      <form className="mp-filters" onSubmit={(e: FormEvent) => { e.preventDefault(); if (location.trim()) void add({ kind, location: location.trim(), label: '' }).then(() => setLocation('')); }}>
        <label>
          <span>{t('Kind')}</span>
          <select value={kind} onChange={(e) => setKind(e.target.value as 'github' | 'folder')} data-testid="source-kind">
            <option value="github">{t('Public repository')}</option>
            <option value="folder">{t('Folder on this computer')}</option>
          </select>
        </label>
        <label className="mp-filters__query">
          <span>{kind === 'github' ? t('owner/repository or its address') : t('Folder path')}</span>
          <input value={location} onChange={(e) => setLocation(e.target.value)} data-testid="source-location" />
        </label>
        <Button type="submit" variant="primary" icon={Plus} label={t('Add and read')} loading={busy.startsWith('add:')} disabled={!location.trim()} testId="source-add" />
        <Button icon={Sprout} label={t('Look for new skills now')} title={t('Reads every watched source again and checks newly discovered repositories')}
          loading={busy === 'grow'} onClick={() => run('grow', async () => { await api.grow(); return t('Done.'); })} testId="source-grow" />
        {stats && stats.unread_candidates > 0 && (
          <Button icon={BookMarked} label={t('Read {n} candidates with the local model', { n: stats.unread_candidates })}
            title={t('Shelves the complete, free to reuse ones and tags them all; nothing is retired')} loading={busy === 'review'}
            onClick={() => run('review', async () => {
              const r = await api.reviewCandidates(25);
              return r.stopped ? t('The local model did not answer.') : t('{n} read, {s} shelved, {l} left', { n: r.read, s: r.shelved.length, l: r.left });
            })} testId="source-review" />
        )}
      </form>
      {suggested.length > 0 && (
        <p className="mp-tags" data-testid="source-suggested">
          <span className="fs-muted">{t('Suggested')}:</span>
          {suggested.map((s) => <button key={s.location} type="button" className="fs-chip" onClick={() => add(s)}><Plus size={12} /> {s.label}</button>)}
        </p>
      )}
      {note && <p className="fs-muted" role="status" data-testid="source-note">{note}</p>}
      {error && <p className="fs-notice" role="alert" data-testid="source-error">{error}</p>}
      {sources === null && !error && <Skeleton label={t('Loading sources')} count={4} />}
      {sources !== null && sources.length === 0 && <EmptyState title={t('No sources yet')} body={t('Add a repository or a folder that holds skills.')} />}
      <ul className="mp-list" data-testid="source-list">
        {(sources ?? []).map((s) => (
          <li key={s.id} className="mp-source hoard-card" data-testid="source-row">
            <div>
              <strong>{s.label}</strong> <span className="fs-chip">{s.kind === 'github' ? t('Repository') : t('Folder')}</span>
              <p className="fs-muted">
                <code>{s.location}</code> · {tn(s.skills, '{n} skill', '{n} skills')} · {s.license || t('no licence found')}
                {s.last_scan && ` · ${t('read')} ${new Date(s.last_scan).toLocaleString()}`}
                {typeof s.last_result.error === 'string' && ` · ${t('failed')}: ${s.last_result.error}`}
              </p>
            </div>
            <div className="mp-source__actions">
              <Button size="sm" icon={RefreshCw} label={t('Read again')} loading={busy === `scan:${s.id}`}
                onClick={() => run(`scan:${s.id}`, async () => { const r = await api.scanSource(s.id); return t('{label}: {a} new, {u} updated', { label: s.label, a: r.added, u: r.updated }); })} />
              <Button size="sm" variant="ghost" icon={Trash2} label={t('Remove')} title={t('Its skills are retired, not deleted')}
                onClick={() => run(`rm:${s.id}`, async () => { const r = await api.removeSource(s.id); return t('{label} removed; {n} skills retired', { label: s.label, n: r.retired }); })} />
            </div>
          </li>
        ))}
      </ul>
      {stats && (
        <div className="mp-filters" data-testid="source-settings">
          <label>
            <span>{t('Read sources again every (hours)')}</span>
            <input type="number" min={1} max={720} defaultValue={stats.settings.rescan_hours}
              onBlur={(e) => { const v = Number(e.target.value); if (v && v !== stats.settings.rescan_hours) void run('set', async () => { await api.saveSettings({ rescan_hours: v }); return t('Saved.'); }); }} />
          </label>
          <label className="mp-check">
            <input type="checkbox" defaultChecked={stats.settings.discovery_feed}
              onChange={(e) => run('set', async () => { await api.saveSettings({ discovery_feed: e.target.checked }); return t('Saved.'); })} />
            <span>{t('Check the repositories the discovery app registers for skills')}</span>
          </label>
        </div>
      )}
    </div>
  );
}

function Apps({ onChanged }: { onChanged: () => void }) {
  const [apps, setApps] = useState<FamilyApp[] | null>(null);
  const [open, setOpen] = useState('');
  const [view, setView] = useState<AppView | null>(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const load = useCallback(() => { api.loadApps().then((r) => setApps(r.apps)).catch((err: unknown) => setError(reason(err))); }, []);
  useEffect(load, [load]);
  useEffect(() => {
    setView(null);
    if (!open) return undefined;
    const controller = new AbortController();
    api.loadApp(open, controller.signal).then(setView).catch((err: unknown) => { if (!controller.signal.aborted) setError(reason(err)); });
    return () => controller.abort();
  }, [open]);
  const sync = () => {
    setBusy('sync'); setError('');
    api.syncApps().then((r) => { if (r.stopped) setError(t('The hub did not answer; the list is the last one seen.')); load(); onChanged(); })
      .catch((err: unknown) => setError(reason(err))).finally(() => setBusy(''));
  };
  const assign = (slug: string, on: boolean, exportFirst = false) => {
    setBusy(slug); setError('');
    api.assignSkill(open, slug, on, exportFirst).then(() => api.loadApp(open)).then((next) => { setView(next); load(); })
      .catch((err: unknown) => setError(reason(err))).finally(() => setBusy(''));
  };
  if (apps === null) return error ? <p className="fs-notice" role="alert">{error}</p> : <Skeleton label={t('Loading apps')} count={4} />;
  return (
    <div className="mp-apps" data-testid="skills-apps">
      <div className="mp-apps__list">
        <Button size="sm" variant="ghost" icon={RefreshCw} label={t('Look at the family again')} disabled={busy === 'sync'} onClick={sync} />
        {apps.length === 0 && <EmptyState title={t('No apps yet')} body={t('With the hub open, the bank learns the family apps and the skills each one carries.')} />}
        <ul className="mp-list" data-testid="app-list">
          {apps.map((app) => (
            <li key={app.id}>
              <button type="button" className="mp-app hoard-card" aria-current={open === app.id} onClick={() => setOpen(app.id)} data-testid="app-row">
                <strong>{app.name}</strong>
                <span className="fs-muted">{tn(app.carries, 'carries {n} skill', 'carries {n} skills')}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <div className="mp-apps__detail">
        {error && <p className="fs-notice" role="alert">{error}</p>}
        {!open && <EmptyState title={t('Pick an app')} body={t('See the skills it carries and the ones the bank would add for what the app is for.')} />}
        {open && !view && !error && <Skeleton label={t('Loading apps')} count={3} />}
        {view && (
          <article data-testid="app-view">
            <h2>{view.name}</h2>
            <p className="fs-muted">{view.purpose}</p>
            <h3>{t('On its shelf')}</h3>
            {view.carries.length === 0 && <p className="fs-muted">{t('Nothing yet.')}</p>}
            <ul className="mp-list">
              {view.carries.map((skill) => (
                <li key={skill.slug} className="mp-source hoard-card" data-testid="app-carried">
                  <div><strong>{skill.name}</strong>{!skill.unknown && <p className="fs-muted">{skill.description}</p>}</div>
                  <Button size="sm" variant="ghost" icon={X} label={t('Take off')} disabled={busy === skill.slug} onClick={() => assign(skill.slug, false)} />
                </li>
              ))}
            </ul>
            <h3>{t('The bank would add')}</h3>
            {view.suggested.length === 0 && <p className="fs-muted">{t('Nothing in the bank fits this app better than what it carries.')}</p>}
            <ul className="mp-list">
              {view.suggested.map((skill) => (
                <li key={skill.slug} className="mp-source hoard-card" data-testid="app-suggested">
                  <div>
                    <strong>{skill.name}</strong> <span className="fs-muted">{t(STATE_LABEL[skill.state])} · {skill.source_label}</span>
                    <p className="fs-muted">{skill.description}</p>
                  </div>
                  {skill.assignable
                    ? <Button size="sm" icon={Plus} label={t('Put on shelf')} disabled={busy === skill.slug} onClick={() => assign(skill.slug, true)} />
                    : skill.exportable
                      ? <Button size="sm" variant="ghost" icon={Plus} label={t('Copy to the library and put on shelf')} disabled={busy === skill.slug} onClick={() => assign(skill.slug, true, true)} />
                      : <span className="fs-muted mp-apps__hint">{t('Outside the family library')}</span>}
                </li>
              ))}
            </ul>
          </article>
        )}
      </div>
    </div>
  );
}

function Gaps({ onChanged }: { onChanged: () => void }) {
  const [gaps, setGaps] = useState<Gap[] | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(() => { api.loadGaps().then((r) => setGaps(r.gaps)).catch((err: unknown) => setError(reason(err))); }, []);
  useEffect(load, [load]);
  if (error) return <p className="fs-notice" role="alert">{error}</p>;
  if (gaps === null) return <Skeleton label={t('Loading gaps')} count={4} />;
  if (gaps.length === 0) return <EmptyState title={t('No gaps')} body={t('Every need asked so far had a skill that covered it.')} />;
  return (
    <ul className="mp-list" data-testid="gap-list">
      {gaps.map((gap) => (
        <li key={gap.need} className="mp-source hoard-card" data-testid="gap-row">
          <div>
            <strong>{gap.need}</strong>
            <p className="fs-muted">{tn(gap.hits, 'asked {n} time', 'asked {n} times')}{gap.app && ` · ${gap.app}`}{gap.best_slug && ` · ${t('closest')}: ${gap.best_slug}`}</p>
          </div>
          <Button size="sm" variant="ghost" icon={X} label={t('Dismiss')} onClick={() => api.closeGap(gap.need).then(() => { load(); onChanged(); }).catch((err: unknown) => setError(reason(err)))} />
        </li>
      ))}
    </ul>
  );
}

/**
 * Skills: the bank of procedures gathered from many places. Find one for a
 * described need or browse by tag, read it, say how it did, and manage where
 * the skills come from. Backed by `/api/skillbank/*`.
 */
export function SkillsScreen() {
  const [tab, setTab] = useState<Tab>('find');
  const [stats, setStats] = useState<Stats | null>(null);
  const refresh = useCallback(() => { api.loadStats().then(setStats).catch(noop); }, []);
  useEffect(refresh, [refresh]);
  const tabs: [Tab, string, number | null][] = [['find', 'Find', null], ['drafts', 'Drafts', null], ['examples', 'Run examples', null], ['apps', 'Apps', stats?.apps ?? null], ['sources', 'Sources', stats?.sources ?? null], ['gaps', 'Gaps', stats?.open_gaps ?? null]];

  return (
    <section className="mp-screen mp-skillscreen" data-testid="skills">
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('Skills')}</h1>
        {stats && (
          <span className="fs-muted" data-testid="skills-stats">
            {tn(stats.skills, '{n} skill', '{n} skills')} · {stats.shelved} {t('shelved')} · {stats.candidates} {t('candidates')} · {stats.tags} {t('tags')}
            {stats.flagged > 0 && ` · ${stats.flagged} ${t('flagged')}`}
            {!stats.meaning_search && ` · ${t('search by words and tags (no embedding model)')}`}
          </span>
        )}
        <div className="mp-tabs" role="tablist">
          {tabs.map(([id, label, count]) => (
            <button key={id} type="button" role="tab" aria-selected={tab === id} className="mp-tabs__tab" onClick={() => setTab(id)} data-testid={`skills-tab-${id}`}>
              {t(label)}{count !== null && count > 0 && <span className="mp-tags__n">{count}</span>}
            </button>
          ))}
        </div>
      </header>
      {tab === 'find' && <Find stats={stats} onChanged={refresh} />}
      {tab === 'drafts' && <SkillDrafts onChanged={refresh} />}
      {tab === 'examples' && <ProcedureExamples />}
      {tab === 'apps' && <Apps onChanged={refresh} />}
      {tab === 'sources' && <Sources stats={stats} onChanged={refresh} />}
      {tab === 'gaps' && <Gaps onChanged={refresh} />}
    </section>
  );
}
