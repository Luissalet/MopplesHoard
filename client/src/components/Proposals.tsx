import { createElement, useEffect } from 'react';
import { getLang } from '../i18n';

interface Watcher { disconnect: () => void }
interface Shared { watch: (root: Element, options: { uri: string; lang?: string }) => Watcher }

/**
 * The changes an agent proposes for the thing on screen: each one is marked where it goes (`data-proposal-path` under
 * `root`) and listed here with its before and after. It takes no room when there are none.
 */
export function Proposals({ uri, root, onApplied }: { uri: string; root?: string; onApplied: () => void }) {
  useEffect(() => {
    let watcher: Watcher | undefined;
    let gone = false;
    void customElements.whenDefined('hoard-proposal').then(() => {
      const element = root ? document.querySelector(root) : null;
      const shared = (window as unknown as { hoardProposals?: Shared }).hoardProposals;
      if (!gone && element && shared) watcher = shared.watch(element, { uri, lang: getLang() });
    });
    const applied = (event: Event) => {
      if ((event as CustomEvent<{ uri: string }>).detail.uri === uri) onApplied();
    };
    document.addEventListener('hoard-proposal-applied', applied);
    return () => {
      gone = true;
      watcher?.disconnect();
      document.removeEventListener('hoard-proposal-applied', applied);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [uri, root]);
  return createElement('hoard-proposal', { uri, lang: getLang(), class: 'mp-proposal' });
}

/** The address of a note of the vault in the family. */
export const noteUri = (path: string) => `hoard://mopple/note/${encodeURIComponent(path)}`;
