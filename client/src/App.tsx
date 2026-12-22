import { BookOpen, Brain, ClipboardCheck, Clock, Database, Gauge, GraduationCap, Network, Users, Waypoints } from 'lucide-react';
import { BrowserRouter, NavLink, Navigate, Route, Routes } from 'react-router';
import { BrainScreen } from './screens/Brain';
import { EntitiesScreen } from './screens/Entities';
import { ImpactScreen } from './screens/Impact';
import { ItemScreen } from './screens/Item';
import { LibraryScreen } from './screens/Library';
import { OntologyScreen } from './screens/Ontology';
import { ReadingLists } from './screens/ReadingLists';
import { RecallQualityScreen } from './screens/RecallQuality';
import { RecentScreen } from './screens/Recent';
import { ReviewScreen } from './screens/Review';
import { SkillsScreen } from './screens/Skills';
import { SourcesScreen } from './screens/Sources';
import { LANGS, setLang, t, useLang, type Lang } from './i18n';

const NAV = [
  { to: '/library', label: 'Library', icon: BookOpen },
  { to: '/recent', label: 'News', icon: Clock },
  { to: '/impact', label: 'Impact', icon: Waypoints },
  { to: '/skills', label: 'Skills', icon: GraduationCap },
  { to: '/brain', label: 'Brain', icon: Brain },
  { to: '/entities', label: 'Entities', icon: Users },
  { to: '/review', label: 'Review', icon: ClipboardCheck },
  { to: '/sources', label: 'Sources', icon: Database },
  { to: '/ontology', label: 'Ontology', icon: Network },
  { to: '/quality', label: 'Recall quality', icon: Gauge },
];

export function Shell() {
  const lang = useLang();
  return (
    <div className="mp-app" key={lang}>
      <nav className="mp-nav" aria-label={t('Sections')}>
        <div className="mp-nav__brand hoard-brand">Mopple's Hoard</div>
        <ul>
          {NAV.map(({ to, label, icon: Icon }) => (
            <li key={to}>
              <NavLink to={to} className="mp-nav__link" data-testid={`nav-${to.slice(1)}`}>
                <Icon size={16} aria-hidden />
                <span>{t(label)}</span>
              </NavLink>
            </li>
          ))}
        </ul>
        <label className="mp-nav__lang">
          <span className="mp-sr">{t('Language')}</span>
          <select value={lang} onChange={(e) => setLang(e.target.value as Lang)} data-testid="lang">
            {LANGS.map((l) => (
              <option key={l.value} value={l.value}>{l.label}</option>
            ))}
          </select>
        </label>
      </nav>
      <main className="mp-main">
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
