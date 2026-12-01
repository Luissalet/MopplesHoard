import { useNavigate } from 'react-router';
import { ReviewPanel } from './brain/ReviewPanel';
import { t } from '../i18n';

/**
 * Review: the brain's queue of what needs a decision — contradictions to
 * settle, facts to ratify, things about to expire. Opening a note or an
 * entity jumps to its screen.
 */
export function ReviewScreen() {
  const navigate = useNavigate();
  return (
    <section className="mp-screen" data-testid="review">
      <header className="mp-screen__head">
        <h1 className="hoard-display">{t('Review')}</h1>
      </header>
      <ReviewPanel
        onOpenNote={(path) => navigate(`/brain?note=${encodeURIComponent(path)}`)}
        onOpenEntity={(id) => navigate(`/entities?id=${encodeURIComponent(id)}`)}
      />
    </section>
  );
}
