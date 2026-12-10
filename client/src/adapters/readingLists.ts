import { postJson, type Scope } from './mopple';

export interface ListReference {
  uri: string;
  locator?: string | null;
  revision?: string | null;
  scope?: Scope | null;
  title: string;
}

export interface ListEntry extends ListReference { id: string }
export interface ListSummary { id: string; uri: string; name: string; count: number }
export interface ReadingList extends ListSummary { entries: ListEntry[] }

export function listHref(id: string): string {
  return `/reading-lists?${new URLSearchParams({list: id})}`;
}

export function listRequest<T>(fields: Record<string, unknown>, signal?: AbortSignal): Promise<T> {
  return postJson('/api/store/reading_lists', fields, signal);
}
