import { useEffect, useState } from 'react';
import { BookOpen, Brain, ClipboardCheck, Clock, Database, Gauge, GraduationCap, Library as LibraryIcon, Menu, Mic, Network, Plus, SunMoon, Users, Waypoints } from 'lucide-react';
import { BrowserRouter, NavLink, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router';
import { getJson } from './adapters/api';
import { setupGestures } from './lib/gestures';
import { BrainScreen } from './screens/Brain';
import { EntitiesScreen } from './screens/Entities';
import { ImpactScreen } from './screens/Impact';
import { ItemScreen } from './screens/Item';
import { KeepDialog } from './screens/KeepDialog';
import { LibraryScreen } from './screens/Library';
import { OntologyScreen } from './screens/Ontology';
import { ReadingLists } from './screens/ReadingLists';
import { RecallQualityScreen } from './screens/RecallQuality';
import { RecentScreen } from './screens/Recent';
import { ReviewScreen } from './screens/Review';
import { SkillsScreen } from './screens/Skills';
import { SourcesScreen } from './screens/Sources';
import { LANGS, locale, setLang, t, tn, useLang, type Lang } from './i18n';

const NAV = [
  { name: 'Memory', items: [
    { to: '/library', label: 'Library', icon: BookOpen },
    { to: '/recent', label: 'News', icon: Clock },
    { to: '/reading-lists', label: 'Reading lists', icon: LibraryIcon },
  ] },
  { name: 'Knowledge', items: [
    { to: '/brain', label: 'Brain', icon: Brain },
    { to: '/entities', label: 'Entities', icon: Users },
    { to: '/review', label: 'Review', icon: ClipboardCheck },
    { to: '/impact', label: 'Impact', icon: Waypoints },
    { to: '/skills', label: 'Skills', icon: GraduationCap },
  ] },
  { name: 'What it reads', items: [
    { to: '/sources', label: 'Sources', icon: Database },
    { to: '/ontology', label: 'Ontology', icon: Network },
    { to: '/quality', label: 'Recall quality', icon: Gauge },
  ] },
];
const DOCK = [NAV[0].items[0], NAV[0].items[1], NAV[1].items[0]];

function theme(): string {
  try { return window.localStorage.getItem('hoard-theme') ?? ''; } catch { return ''; }
}

function flipTheme() {
  const root = document.documentElement;
  const next = root.dataset.theme === 'light' ? 'dark' : 'light';
  root.dataset.theme = next;
  try { window.localStorage.setItem('hoard-theme', next); } catch { /* private mode */ }
}
if (typeof document !== 'undefined' && theme()) document.documentElement.dataset.theme = theme();

interface Standing { items: number; searchable: number; withText: number; failed: string[]; running: boolean }

/** What the memory holds and what is under way, read again every minute. */
function useStanding(): Standing | null {
  const [standing, setStanding] = useState<Standing | null>(null);
  useEffect(() => {
    let gone = false;
    const read = async () => {
      const [scopes, vectors, refresh] = await Promise.all([
        getJson<{ scopes?: { count: number }[] }>('/api/store/scopes').catch(() => null),
        getJson<{ coverage?: Record<string, { with_text?: number; by_model?: Record<string, number> }> }>('/api/store/vectors').catch(() => null),
        getJson<{ running?: boolean; sources?: { name: string; last_run?: { ok?: boolean } | null }[] }>('/api/refresh').catch(() => null),
      ]);
      if (gone || !scopes?.scopes) return;
      const tables = Object.values(vectors?.coverage ?? {});
      setStanding({
        items: scopes.scopes.reduce((sum, row) => sum + row.count, 0),
        withText: tables.reduce((sum, table) => sum + (table.with_text ?? 0), 0),
        searchable: tables.reduce((sum, table) => sum + Math.max(0, ...Object.values(table.by_model ?? {})), 0),
        failed: (refresh?.sources ?? []).filter((source) => source.last_run?.ok === false).map((source) => source.name),
        running: refresh?.running === true,
      });
    };
    void read();
    const timer = window.setInterval(() => void read(), 60000);
    return () => { gone = true; window.clearInterval(timer); };
  }, []);
  return standing;
}

function StatusBar() {
  const standing = useStanding();
  if (!standing) return null;
  const share = standing.withText ? standing.searchable / standing.withText : 0;
  return (
    <footer className="h-estado h-barra h-abajo" data-testid="status">
      <span>{t('{n} things in the memory', { n: standing.items.toLocaleString(locale()) })}</span>
      {standing.searchable > 0 && share < 0.995 && <span>{t('{n} % can be found by meaning', { n: Math.floor(share * 100) })}</span>}
      {standing.running && <span className="h-carga">{t('Reading the apps')}</span>}
      {standing.failed.length > 0 && <NavLink to="/sources">{tn(standing.failed.length, '{n} app could not be read: {names}', '{n} apps could not be read: {names}', { names: standing.failed.slice(0, 3).join(', ') })}</NavLink>}
    </footer>
  );
}

export function Shell() {
  const lang = useLang();
  const navigate = useNavigate();
  const location = useLocation();
  const [menu, setMenu] = useState(false);
  const [keeping, setKeeping] = useState(false);
  useEffect(() => setMenu(false), [location.pathname]);
  useEffect(() => {
    setupGestures(navigate, () => setKeeping(true), NAV.flatMap((group) => group.items));
  }, [navigate, lang]);
  return (
    <div className="h-app mp-app" data-sin="inspector" data-ve={menu ? 'lateral' : undefined} key={lang}>
      <header className="h-barra h-arriba">
        <i className="h-canal" />
        <b className="mp-brand">Mopple</b>
        <span className="h-crece" />
        <button type="button" className="h-btn mp-keepbtn" onClick={() => setKeeping(true)} data-testid="keep-open"><Plus size={15} aria-hidden /><span>{t('Keep')}</span></button>
        <button type="button" className="h-btn h-btn-0 h-btn-i mp-talk" data-hoard-talk="" title={t('Talk')} aria-label={t('Talk')}><Mic size={16} aria-hidden /></button>
        <button type="button" className="h-btn h-btn-0 h-btn-i" onClick={flipTheme} title={t('Light or dark')} aria-label={t('Light or dark')}><SunMoon size={16} aria-hidden /></button>
        <label className="mp-lang">
          <span className="mp-sr">{t('Language')}</span>
          <select className="h-sel" value={lang} onChange={(e) => setLang(e.target.value as Lang)} data-testid="lang">
            {LANGS.map((l) => (
              <option key={l.value} value={l.value}>{l.label}</option>
            ))}
          </select>
        </label>
      </header>
      <nav className="h-lateral h-panel mp-nav" aria-label={t('Sections')}>
        {NAV.map((group) => (
          <section key={group.name}>
            <h2>{t(group.name)}</h2>
            {group.items.map(({ to, label, icon: Icon }) => (
              <NavLink key={to} to={to} className={({ isActive }) => `h-fila${isActive ? ' mp-on' : ''}`} data-testid={`nav-${to.slice(1)}`}>
                <Icon size={15} aria-hidden />
                <span className="h-crece">{t(label)}</span>
              </NavLink>
            ))}
          </section>
        ))}
      </nav>
      <main className="h-centro mp-main">
        <Routes>
          <Route path="/" element={<Navigate to="/library" replace />} />
          <Route path="/library" element={<LibraryScreen />} />
          <Route path="/reading-lists" element={<ReadingLists />} />
          <Route path="/recent" element={<RecentScreen />} />
          <Route path="/item" element={<ItemScreen />} />
          <Route path="/impact" element={<ImpactScreen />} />
          <Route path="/brain" element={<div className="mp-brain"><BrainScreen /></div>} />
          <Route path="/skills" element={<SkillsScreen />} />
          <Route path="/entities" element={<EntitiesScreen />} />
          <Route path="/review" element={<ReviewScreen />} />
          <Route path="/sources" element={<SourcesScreen />} />
          <Route path="/ontology" element={<OntologyScreen />} />
          <Route path="/quality" element={<RecallQualityScreen />} />
          <Route path="*" element={<Navigate to="/library" replace />} />
        </Routes>
      </main>
      <StatusBar />
      <nav className="mp-dock h-barra h-abajo" aria-label={t('Main sections')}>
        {DOCK.map(({ to, label, icon: Icon }) => (
          <NavLink key={to} to={to} className={({ isActive }) => (isActive && !menu ? 'mp-on' : '')}><Icon size={19} aria-hidden /><span>{t(label)}</span></NavLink>
        ))}
        <button type="button" aria-expanded={menu} onClick={() => setMenu(!menu)}><Menu size={19} aria-hidden /><span>{t('More')}</span></button>
      </nav>
      {keeping && <KeepDialog onClose={() => setKeeping(false)} />}
    </div>
  );
}

export function App() {
  return (
    <BrowserRouter>
      <Shell />
    </BrowserRouter>
  );
}
