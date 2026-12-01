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
