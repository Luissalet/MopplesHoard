import { useCallback, type MouseEvent, type ReactNode } from 'react';
import { itemHref, resolveOpen, type Scope } from '../adapters/mopple';

/**
 * «Family links»: a hoard://app/type/id drawn as a link that opens the exact place in the app that owns it.
 *
 * The shared script (`/api/family/uri-links.js`, served when the vendored package brings `fam_open`) adds the opening
 * in the app's window, the start prompt for a stopped app, the menu and copying, and links every URI written in free
 * text under an enhanced box. Without it the anchors still open: through this app's own `GET /api/store/open` (the
 * hub's answer relayed with this app's token), or this app's page of the item when the hub cannot say.
 */
interface LinksModule {
  enhance: (root: Element, options?: Record<string, unknown>) => unknown;
}

const SCRIPT_SRC = ['', 'api', 'family', 'uri-links.js'].join('/');
let loading: Promise<LinksModule | null> | null = null;

export function loadFamilyLinks(): Promise<LinksModule | null> {
  if (!loading) {
    loading = import(/* @vite-ignore */ SCRIPT_SRC)
      .then((mod: Partial<LinksModule>) => (mod && typeof mod.enhance === 'function' ? (mod as LinksModule) : null))
      .catch(() => null);
  }
  return loading;
}

/**
 * A callback ref that enhances the element it is given (once the script is there). Give the element a React `key`
 * that changes with its text, so React never updates a text node the script has split.
 */
export function useFamilyLinks({ describe = true }: { describe?: boolean } = {}) {
  return useCallback(
    (el: HTMLElement | null) => {
      if (!el) return;
      void loadFamilyLinks().then((mod) => {
        if (mod && el.isConnected) mod.enhance(el, { describe });
      });
    },
    [describe],
  );
}

function hasScript(): boolean {
  return Boolean((window as unknown as { hoardLinks?: unknown }).hoardLinks);
}

/** One URI as an anchor the shared script recognises (`a.hoard-uri[data-hoard-uri]`), with a fallback of its own. */
export function FamilyLink({ uri, locator, scope, children, testId }: {
  uri: string;
  locator?: string | null;
  scope?: Scope | null;
  children: ReactNode;
  testId?: string;
}) {
  function open(event: MouseEvent<HTMLAnchorElement>) {
    if (event.defaultPrevented || hasScript()) return;
    event.preventDefault();
    const fallback = new URL(itemHref(uri, scope, locator), window.location.href).href;
    const tab = window.open('about:blank', '_blank');
    if (tab) tab.opener = null;
    resolveOpen(uri, locator || null)
      .then((target) => (target.ok && /^https?:\/\//i.test(target.url) ? target.url : fallback))
      .catch(() => fallback)
      .then((url) => {
        if (tab) tab.location.href = url;
        else window.location.assign(url);
      });
  }
  return (
    <a className="hoard-uri" href={uri} data-hoard-uri={uri} data-hoard-locator={locator || undefined} onClick={open} data-testid={testId}>
      {children}
    </a>
  );
}


const FAMILY_URI = /(hoard:\/\/[\w.%-]+\/[\w.%-]+\/[\w.%-]*[\w%-])/gu;

export function FamilyText({ text, scope }: { text: string; scope: Scope }) {
  return <>{text.split(FAMILY_URI).map((part, index) => index % 2
    ? <FamilyLink key={index} uri={part} scope={scope}>{part}</FamilyLink>
    : part)}</>;
}
