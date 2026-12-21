import { createElement, useEffect, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { itemHref } from '../adapters/mopple';
import { getLang } from '../i18n';

/**
 * What the memory already knows about the thing on screen: the shared panel of the family (`/api/family/known.js`),
 * which here opens what it names in this same app.
 */
export function Known({ uri, title, textFrom, parts }: { uri: string; title: string; textFrom?: string; parts?: string }) {
  const ref = useRef<HTMLElement>(null);
  const navigate = useNavigate();
  const location = useLocation();
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const open = (event: Event) => {
      const { uri: target, locator } = (event as CustomEvent<{ uri: string; locator?: string | null }>).detail;
      event.preventDefault();
      navigate(itemHref(target, undefined, locator), { state: { library: location.state?.library ?? location.pathname + location.search } });
    };
    element.addEventListener('hoard-known-open', open);
    return () => element.removeEventListener('hoard-known-open', open);
  }, [navigate, location]);
  return createElement('hoard-known', { ref, uri, 'item-title': title, 'text-from': textFrom, parts, lang: getLang() });
}
