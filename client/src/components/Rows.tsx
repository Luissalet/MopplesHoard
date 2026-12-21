import type { KeyboardEvent, ReactNode } from 'react';
import { useNavigate } from 'react-router';
import { t } from '../i18n';
import { appName, kindName } from '../lib/names';

/** The head of a list of items: what each column is. */
export function RowsHead({ date }: { date?: string }) {
  return (
    <div className="mp-rows__head" aria-hidden>
      <span>{t('Title')}</span>
      <span>{t('From')}</span>
      <span>{t('Type')}</span>
      <span>{date ?? t('Date')}</span>
    </div>
  );
}

/** Arrow keys move through the rows of a list; Enter opens the one in focus. */
export function rowKeys(event: KeyboardEvent<HTMLElement>) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
  const rows = [...event.currentTarget.querySelectorAll<HTMLElement>('[data-row]')];
  const at = rows.findIndex((row) => row === document.activeElement || row.contains(document.activeElement));
  if (at < 0) return;
  event.preventDefault();
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? rows.length - 1 : Math.max(0, Math.min(rows.length - 1, at + (event.key === 'ArrowDown' ? 1 : -1)));
  rows[next].focus();
  rows[next].click();
}

/** On a narrow window there is no room for the detail beside the list: a row opens its page. */
export const narrow = () => typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 900px)').matches;

/**
 * One item in a list: its title and how it starts, the app it comes from, what it is and its date. A click shows it
 * beside the list; Enter or a double click opens its page.
 */
export function Row({ uri, href, state, link, snippet, app, kind, when, selected, onSelect, children, tall, hint, ...rest }: {
  uri: string;
  href: string;
  state?: unknown;
  link: ReactNode;
  snippet?: ReactNode;
  app: string;
  kind: string;
  when: ReactNode;
  selected: boolean;
  onSelect: () => void;
  children?: ReactNode;
  tall?: boolean;
  /** The whole of a snippet that the row cuts. */
  hint?: string;
  [data: `data-${string}`]: unknown;
}) {
  const navigate = useNavigate();
  const open = () => navigate(href, { state });
  return (
    <li
      {...rest}
      className="mp-r"
      data-row=""
      data-tall={tall || undefined}
      data-hoard-thing={uri}
      tabIndex={0}
      aria-current={selected || undefined}
      onClick={(event) => {
        if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey) return;
        const target = event.target as HTMLElement;
        if (target.closest('button, a.hoard-uri')) return;
        if (target.closest('a')) event.preventDefault();
        if (narrow()) open();
        else onSelect();
      }}
      onDoubleClick={open}
      onKeyDown={(event) => {
        if (event.key === 'Enter' && event.target === event.currentTarget) open();
      }}
    >
      <span className="mp-r__t">
        {link}
        {snippet && <span className="mp-r__s" title={hint}>{snippet}</span>}
      </span>
      <span className="mp-r__a">{appName(app)}</span>
      <span className="mp-r__k">{kindName(kind)}</span>
      <span className="mp-r__w">{when}</span>
      {children}
    </li>
  );
}
