import { t } from '../i18n';

/**
 * A fragment locator as a person reads it. Importers write their own forms
 * (docs/REFRESH.md lists those of the links importer); anything not known
 * here is shown as written. The raw locator stays available as a tooltip.
 */
export function readableLocator(locator: string): string {
  const raw = locator.trim();
  if (!raw) return '';
  let m: RegExpExecArray | null;

  // ord:3/chunk:abc/page:7 — a numbered part, sometimes with its page.
  if ((m = /^ord:(\d+)\/chunk:[^/]+(?:\/page:(\d+))?$/.exec(raw))) {
    const part = t('part {n}', { n: Number(m[1]) + 1 });
    return m[2] ? `${t('page {n}', { n: m[2] })} · ${part}` : part;
  }
  if ((m = /^page:(\d+)$/.exec(raw))) return t('page {n}', { n: m[1] });
  if ((m = /^p-[0-9a-f]{16}-(\d+)$/.exec(raw))) return t('paragraph {n}', { n: Number(m[1]) + 1 });
  if ((m = /^translation:([\w-]+):p-[0-9a-f]{16}-(\d+)$/.exec(raw)))
    return t('translation ({lang}), paragraph {n}', { lang: m[1], n: Number(m[2]) + 1 });
  if ((m = /^fold:([\w-]+)$/.exec(raw))) return t('summary ({lang})', { lang: m[1] });
  if (raw === 'transcript') return t('transcript');
  if ((m = /^s(\d+)$/.exec(raw))) return t('transcript segment {n}', { n: Number(m[1]) + 1 });
  if ((m = /^a(\d+)$/.exec(raw))) return t('sound {n}', { n: Number(m[1]) + 1 });
  if ((m = /^v(\d+)$/.exec(raw))) return t('on-screen text {n}', { n: Number(m[1]) + 1 });
  if ((m = /^layer:([\w-]+)$/.exec(raw))) return t('digest: {name}', { name: m[1] });
  if ((m = /^L(\d+):\d+-L(\d+):\d+$/.exec(raw)))
    return m[1] === m[2] ? t('line {n}', { n: m[1] }) : t('lines {from}–{to}', { from: m[1], to: m[2] });
  if ((m = /^chunk:(.+)$/.exec(raw))) return t('fragment {id}', { id: m[1].length > 10 ? `${m[1].slice(0, 8)}…` : m[1] });
  if ((m = /^([\w-]+):(\d+)-(\d+)$/.exec(raw)))
    return t('{name}, characters {from}–{to}', { name: m[1], from: m[2], to: m[3] });
  if (raw === 'file') return t('whole file');
  return raw;
}
