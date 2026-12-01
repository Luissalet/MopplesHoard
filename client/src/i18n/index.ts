import { useSyncExternalStore } from 'react';
import { es } from './es';

/**
 * The interface language. Keys are the English text written at the call site
 * (`t('Save')`); `es.ts` maps them to Spanish and a missing entry falls back to
 * English. Interpolation is `{name}`; plurals go through `tn(n, one, other)`.
 * The choice lives in localStorage.
 */

export type Lang = 'en' | 'es';

export const LANGS: { value: Lang; label: string }[] = [
  { value: 'en', label: 'English' },
  { value: 'es', label: 'Español' },
];

const KEY = 'mopple_lang';
const DICTS: Record<Lang, Record<string, string>> = { en: {}, es };

function isLang(v: unknown): v is Lang {
  return v === 'en' || v === 'es';
}

function read(): Lang {
  try {
    const stored = window.localStorage.getItem(KEY);
    if (isLang(stored)) return stored;
    if (typeof navigator !== 'undefined' && navigator.language?.toLowerCase().startsWith('es')) return 'es';
  } catch {
    /* private mode */
  }
  return 'en';
}

let current: Lang = read();
const listeners = new Set<() => void>();

function apply(lang: Lang): void {
  current = lang;
  try {
    document.documentElement.lang = lang;
  } catch {
    /* no document */
  }
  for (const fn of listeners) fn();
}

apply(current);

export function getLang(): Lang {
  return current;
}

export function setLang(lang: Lang): void {
  if (!isLang(lang) || lang === current) return;
  try {
    window.localStorage.setItem(KEY, lang);
  } catch {
    /* private mode */
  }
  apply(lang);
}

export function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function useLang(): Lang {
  return useSyncExternalStore(subscribe, getLang, getLang);
}

type Vars = Record<string, string | number>;

function fill(text: string, vars?: Vars): string {
  if (!vars) return text;
  return text.replace(/\{(\w+)\}/g, (m, k: string) => (k in vars ? String(vars[k]) : m));
}

/** Translate one string. The key is the English text. */
export function t(key: string, vars?: Vars): string {
  const dict = DICTS[current];
  return fill(dict[key] ?? key, vars);
}

/** A count with its noun: `tn(n, '{n} note', '{n} notes')`. */
export function tn(n: number, one: string, other: string, vars?: Vars): string {
  return t(n === 1 ? one : other, { n, ...(vars ?? {}) });
}

/** The BCP-47 tag for dates and numbers. */
export function locale(): string {
  return current === 'es' ? 'es-ES' : 'en-GB';
}
