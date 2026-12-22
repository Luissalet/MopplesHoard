import { useEffect, useRef, useState, type DragEvent, type FormEvent } from 'react';
import { useNavigate } from 'react-router';
import { itemHref } from '../adapters/mopple';
import { Button } from '../components';
import { t } from '../i18n';

interface Kept { uri: string; title: string }

async function send(body: BodyInit, query = '', type = 'application/json'): Promise<Kept> {
  const reply = await fetch(`/api/keep${query}`, { method: 'POST', headers: { 'Content-Type': type }, body });
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(typeof data.detail === 'string' ? data.detail : String(reply.status));
  return data as Kept;
}

/** What was being written when the dialog was closed without keeping it; it is there the next time. */
const UNFINISHED = 'mopple-keep-unfinished';
function unfinished(): { text?: string; title?: string } {
  try { return JSON.parse(window.sessionStorage.getItem(UNFINISHED) ?? '{}'); } catch { return {}; }
}

/** Keep something in the memory: a text, a web address, or a file that is dropped or chosen. */
export function KeepDialog({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [text, setText] = useState(() => unfinished().text ?? '');
  const [title, setTitle] = useState(() => unfinished().title ?? '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [over, setOver] = useState(false);
  const box = useRef<HTMLFormElement>(null);
  const file = useRef<HTMLInputElement>(null);
  const url = /^https?:\/\/\S+$/i.test(text.trim());

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    box.current?.querySelector('textarea')?.focus();
    return () => before?.focus?.();
  }, []);

  useEffect(() => {
    try {
      if (text || title) window.sessionStorage.setItem(UNFINISHED, JSON.stringify({ text, title }));
      else window.sessionStorage.removeItem(UNFINISHED);
    } catch { /* private mode */ }
  }, [text, title]);

  async function keep(work: () => Promise<Kept>) {
    setBusy(true);
    setError('');
    try {
      const kept = await work();
      try { window.sessionStorage.removeItem(UNFINISHED); } catch { /* private mode */ }
      onClose();
      navigate(itemHref(kept.uri));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      setBusy(false);
    }
  }

  const upload = (chosen?: File | null) => chosen && void keep(() =>
    send(chosen, `/file?name=${encodeURIComponent(chosen.name)}${title.trim() ? `&title=${encodeURIComponent(title.trim())}` : ''}`, 'application/octet-stream'));

  function submit(event: FormEvent) {
    event.preventDefault();
    const said = text.trim();
    if (said) void keep(() => send(JSON.stringify({ title: title.trim(), ...(url ? { url: said } : { text: said }) })));
  }

  return (
    <>
      <div className="h-velo" onClick={onClose} />
      <form ref={box} className="h-dialogo h-suelto mp-keep" role="dialog" aria-modal="true" aria-label={t('Keep in the memory')} data-over={over || undefined} data-testid="keep"
        onSubmit={submit}
        onKeyDown={(event) => { if (event.key === 'Escape') onClose(); }}
        onDragOver={(event) => { event.preventDefault(); setOver(true); }}
        onDragLeave={() => setOver(false)}
        onDrop={(event: DragEvent) => { event.preventDefault(); setOver(false); upload(event.dataTransfer.files[0]); }}>
        <h2>{t('Keep in the memory')}</h2>
        <textarea className="h-campo" rows={6} value={text} onChange={(event) => setText(event.target.value)} disabled={busy}
          placeholder={t('A text, a web address or a dropped file')} aria-label={t('Text or address')} data-testid="keep-text" />
        <label className="h-dato"><span>{t('Title')}</span>
          <input className="h-campo" value={title} onChange={(event) => setTitle(event.target.value)} disabled={busy} placeholder={t('Its first line')} /></label>
        {error && <p className="h-error" role="alert">{error}</p>}
        <div className="h-pie">
          <Button label={t('Choose a file')} variant="ghost" onClick={() => file.current?.click()} disabled={busy} />
          <input ref={file} type="file" hidden accept=".pdf,.docx,.epub,.odt,.pptx,.html,.htm,.md,.txt,.rtf" onChange={(event) => upload(event.target.files?.[0])} />
          <span className="h-crece" />
          <Button label={t('Cancel')} onClick={onClose} />
          <Button type="submit" variant="primary" label={t(url ? 'Keep the page' : 'Keep')} loading={busy} disabled={!text.trim()} testId="keep-save" />
        </div>
      </form>
    </>
  );
}
