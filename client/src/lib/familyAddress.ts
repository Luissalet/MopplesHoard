import { itemHref } from '../adapters/mopple';
import { listHref } from '../adapters/readingLists';

export function familyAddressHref(value: string): string | null {
  const match = /^(hoard:\/\/([^/\s]+)\/([^/\s?#]+)\/([^\s?#]+))(?:#([^\s]+))?$/.exec(value.trim());
  if (!match) return null;
  const [, uri, app, kind, id, fragment] = match;
  try {
    if (app === 'mopple' && kind === 'reading-list') return listHref(decodeURIComponent(id));
    return itemHref(uri, null, fragment ? decodeURIComponent(fragment) : null);
  } catch {
    return null;
  }
}
