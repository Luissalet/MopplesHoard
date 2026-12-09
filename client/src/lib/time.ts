import { t, tn } from '../i18n';

/** A stamp without an offset is UTC, like the server writes it. */
export function parseStamp(value: string): number {
  const naive = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(value);
  return Date.parse(naive ? `${value}Z` : value) || 0;
}

/** "5 min ago", "in 2 d": seconds since the epoch or an ISO stamp. */
export function relativeTime(value?: string | number | null): string {
  if (value === null || value === undefined) return '';
  const ms = typeof value === 'number' ? value * 1000 : parseStamp(value);
  if (!ms) return '';

  const deltaMinutes = Math.round((Date.now() - ms) / 60000);
  const past = deltaMinutes >= 0;
  const minutes = Math.abs(deltaMinutes);
  const say = (amount: string) => (past ? t('{amount} ago', { amount }) : t('in {amount}', { amount }));

  if (minutes < 1) return t('now');
  if (minutes < 60) return say(`${minutes} min`);
  const hours = Math.round(minutes / 60);
  if (hours < 24) return say(`${hours} h`);
  const days = Math.round(hours / 24);
  if (days < 30) return say(`${days} d`);
  const months = Math.round(days / 30);
  return say(tn(months, '{n} month', '{n} months'));
}

/** "9 Dec 2026, 10:42" in the interface language and the browser's time zone; empty when it does not parse. */
export function absoluteTime(value?: string | null): string {
  const ms = value ? parseStamp(value) : 0;
  if (!ms) return '';
  const lang = typeof document !== 'undefined' && document.documentElement.lang === 'es' ? 'es-ES' : 'en-GB';
  return new Date(ms).toLocaleString(lang, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

/** The local day (YYYY-MM-DD) as "Today", "Yesterday" or a long date. */
export function dayLabel(day: string, now = new Date()): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  if (!m) return day;
  const date = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const diff = Math.round((today.getTime() - date.getTime()) / 86400000);
  if (diff === 0) return t('Today');
  if (diff === 1) return t('Yesterday');
  const lang = typeof document !== 'undefined' && document.documentElement.lang === 'es' ? 'es-ES' : 'en-GB';
  return date.toLocaleDateString(lang, { weekday: 'long', day: 'numeric', month: 'long', year: diff > 300 ? 'numeric' : undefined });
}
