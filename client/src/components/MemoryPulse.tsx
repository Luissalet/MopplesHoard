import { useEffect, useState } from 'react';
import { ApiError } from '../adapters/api';
import { t } from '../i18n';

/** What `/api/store/pulse` answers at once, even while a search is still reading. */
export interface Pulse {
  state: 'ready' | 'warming' | 'slow' | 'failing' | 'down';
  running: { operation: string; ms: number }[];
  median_ms: number | null;
}

/** Ask the memory how it is. No answer in three seconds means the app is not there. */
export async function readPulse(): Promise<Pulse> {
  const abort = new AbortController();
  const timer = window.setTimeout(() => abort.abort(), 3000);
  try {
    const response = await fetch('/api/store/pulse', { signal: abort.signal, headers: { Accept: 'application/json' } });
    if (!response.ok) return { state: 'failing', running: [], median_ms: null };
    return (await response.json()) as Pulse;
  } catch {
    return { state: 'down', running: [], median_ms: null };
  } finally {
    window.clearTimeout(timer);
  }
}

/** Beside a wait longer than usual: whether the memory is busy, warming up or gone. */
export function MemoryWait({ busy }: { busy: boolean }) {
  const [pulse, setPulse] = useState<Pulse | null>(null);
  useEffect(() => {
    setPulse(null);
    if (!busy) return;
    let live = true;
    let timer = 0;
    const ask = () => void readPulse().then(found => {
      if (!live) return;
      setPulse(found);
      timer = window.setTimeout(ask, 3000);
    });
    timer = window.setTimeout(ask, 1500);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [busy]);
  if (!busy || !pulse) return null;
  const longest = pulse.running[0]?.ms ?? 0;
  const text = pulse.state === 'down' ? t('The memory does not answer: the app is stopped.')
    : pulse.state === 'warming' ? t('The memory is starting: it is reading the vectors. The answer will take a few seconds.')
      : longest > 0 ? t('The memory is slow but working: the search has been running for {n} s.', { n: Math.max(1, Math.round(longest / 1000)) })
        : t('The memory is answering; this takes longer than usual.');
  return <p className="fs-notice" role="status" data-tone={pulse.state === 'down' ? 'warning' : 'info'} data-testid="memory-wait" data-state={pulse.state}>{text}</p>;
}

/** The title and the text of a failure: refused, slow or stopped. */
export function useFailure(error: unknown): { title: string; body: string } {
  const [pulse, setPulse] = useState<Pulse | null>(null);
  const answered = error instanceof ApiError;
  useEffect(() => {
    setPulse(null);
    if (!error || answered) return;
    let live = true;
    void readPulse().then(found => { if (live) setPulse(found); });
    return () => { live = false; };
  }, [error, answered]);
  const reason = error instanceof Error ? error.message : String(error ?? '');
  if (answered || !pulse) return { title: t('The memory could not answer'), body: reason };
  if (pulse.state === 'down') return { title: t('The memory does not answer'), body: t('The app is stopped. Start it from the Hub and try again.') };
  return { title: t('The memory is running, but this answer was lost'), body: t('Try again: the app answers now.') };
}
