import { t } from '../i18n';

interface Thing { uri: string; title?: string; kind?: string }
interface Gestures { [key: string]: unknown }

/** The app's own orders in the family's palette (Ctrl K), and opening an item without leaving the page. */
export function setupGestures(navigate: (to: string) => void, keep: () => void, places: { to: string; label: string }[]) {
  const w = window as unknown as { hoardGestures?: Gestures };
  w.hoardGestures = Object.assign(w.hoardGestures ?? {}, {
    open: (thing: Thing) => navigate(`/item?uri=${encodeURIComponent(thing.uri)}`),
    actions: (things: Thing[]) => things.length
      ? [{ id: 'impact', title: t('See what depends on it'), icon: 'link', run: () => navigate(`/impact?uri=${encodeURIComponent(things[0].uri)}`) }]
      : [
        { id: 'keep', title: t('Keep in the memory'), icon: 'plus', keywords: 'guardar apuntar nota note add', run: keep },
        ...places.map(({ to, label }) => ({ id: `go${to}`, title: t(label), icon: 'open', keywords: 'ir go', run: () => navigate(to) })),
      ],
    ctrlK: true,
  });
}
