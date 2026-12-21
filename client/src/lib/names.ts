import { getLang, t } from '../i18n';

const APPS: Record<string, string> = { people: "People", writers: 'Writer', writer: 'Writer', hoardhub: 'Hub', home: 'Home', agents: 'Skills' };

/** An app by its name: «kafka» is Kafka. */
export function appName(id: string): string {
  return APPS[id] ?? (id ? id.charAt(0).toUpperCase() + id.slice(1) : '');
}

/** A type of item as a label: «document» is Documento. */
export function kindName(kind: string): string {
  const said = t(kind).replace(/[-_]/g, ' ');
  return said.charAt(0).toUpperCase() + said.slice(1);
}

const MONTHS = { es: 'ene feb mar abr may jun jul ago sep oct nov dic', en: 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec' };

/** The day of a stamp as a column shows it: «11 dic», and the year when it is not this one. The time when it is today. */
export function shortDay(stamp: string, now = new Date()): string {
  const date = new Date(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(stamp) ? `${stamp}Z` : stamp);
  if (!stamp || Number.isNaN(date.getTime())) return '';
  if (date.toDateString() === now.toDateString()) return `${date.getHours()}:${String(date.getMinutes()).padStart(2, '0')}`;
  const year = date.getFullYear() === now.getFullYear() ? '' : ` ${date.getFullYear()}`;
  return `${date.getDate()} ${MONTHS[getLang()].split(' ')[date.getMonth()]}${year}`;
}

/** A passage as it is read, without the marks of its Markdown. */
export function plain(text: string): string {
  return text
    .replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_m, a: string, b?: string) => b || a)
    .replace(/^\s*(?:#{1,6}\s+|>\s?|[-*+]\s+(?:\[[ xX]\]\s+)?)/gm, '')
    .replace(/^\s*\|?[\s:|-]*-{3,}[\s:|-]*$/gm, ' ')
    .replace(/(\*\*|__|`)(\S.*?\S|\S)\1/g, '$2');
}

/** A relation as it is read: «works_on» is trabaja en. */
export function relName(rel: string): string {
  return rel === 'created' ? t('has made') : t(rel.replace(/_/g, ' '));
}
