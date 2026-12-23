import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router';
import { itemHref } from '../adapters/mopple';
import { Button } from '../components';
import { t } from '../i18n';

async function send(path: string, body: BodyInit, type: string): Promise<string> {
  const reply = await fetch(`/api/keep${path}`, { method: 'POST', headers: { 'Content-Type': type }, body });
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(typeof data.detail === 'string' ? data.detail : String(reply.status));
  return (data as { uri: string }).uri;
}

/** Keep a text, a web page or a file in the memory. */
export function KeepSomething() {
  const navigate = useNavigate();
  const [text, setText] = useState('');
  const [title, setTitle] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const file = useRef<HTMLInputElement>(null);
  const url = /^https?:\/\/\S+$/i.test(text.trim());

  async function keep(work: () => Promise<string>) {
    setBusy(true);
    setError('');
    try {
      navigate(itemHref(await work()));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      setBusy(false);
    }
  }

  const upload = (chosen?: File) => chosen && void keep(() => {
    const query = new URLSearchParams({ name: chosen.name, ...(title.trim() ? { title: title.trim() } : {}) });
    return send(`/file?${query}`, chosen, 'application/octet-stream');
  });

  // A file let go anywhere on this page is kept, as if chosen here.
  const [over, setOver] = useState(false);
  const panel = useRef<HTMLDetailsElement>(null);
  const take = useRef(upload);
  take.current = upload;
  useEffect(() => {
    const files = (event: DragEvent) => Boolean(event.dataTransfer?.types.includes('Files'));
    const dragover = (event: DragEvent) => { if (files(event) && !event.defaultPrevented) { event.preventDefault(); setOver(true); } };
    const dragleave = (event: DragEvent) => { if (!event.relatedTarget) setOver(false); };
    const drop = (event: DragEvent) => {
      setOver(false);
      if (!files(event) || event.defaultPrevented) return;
      event.preventDefault();
      if (panel.current) panel.current.open = true;
      take.current(event.dataTransfer?.files[0]);
    };
    window.addEventListener('dragover', dragover);
    window.addEventListener('dragleave', dragleave);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragover', dragover);
      window.removeEventListener('dragleave', dragleave);
      window.removeEventListener('drop', drop);
    };
  }, []);

  function submit(event: FormEvent) {
    event.preventDefault();
    const said = text.trim();
    if (said) void keep(() => send('', JSON.stringify({ title: title.trim(), ...(url ? { url: said } : { text: said }) }), 'application/json'));
  }

  return (
    <details className="mp-capture" data-testid="keep" ref={panel} data-over={over || undefined}>
      <summary>{t('Keep a text, page or file')}</summary>
      <form className="mp-lineage-form" onSubmit={submit}>
        <label className="mp-capture__text">{t('Text or address')} <textarea rows={4} value={text} onChange={(event) => setText(event.target.value)} disabled={busy} data-testid="keep-text" /></label>
        <label>{t('Title (optional)')} <input value={title} onChange={(event) => setTitle(event.target.value)} disabled={busy} /></label>
        <div className="mp-capture__text"><Button type="submit" variant="primary" label={t(url ? 'Keep the page' : 'Keep')} loading={busy} disabled={!text.trim()} testId="keep-save" />{' '}
          <Button label={t('Choose a file')} variant="ghost" disabled={busy} onClick={() => file.current?.click()} />
          <input ref={file} type="file" hidden accept=".pdf,.docx,.epub,.odt,.pptx,.html,.htm,.md,.txt,.rtf"
            onChange={(event) => { upload(event.target.files?.[0]); event.target.value = ''; }} /></div>
        {error && <p role="alert">{error}</p>}
      </form>
    </details>
  );
}
