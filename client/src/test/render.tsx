import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

export interface Mounted {
  el: HTMLElement;
  root: Root;
  unmount: () => void;
}

export async function mount(node: ReactNode, path = '/'): Promise<Mounted> {
  const el = document.createElement('div');
  document.body.appendChild(el);
  const root = createRoot(el);
  await act(async () => {
    root.render(<MemoryRouter initialEntries={[path]}>{node}</MemoryRouter>);
  });
  return { el, root, unmount: () => act(() => root.unmount()) };
}

/** Let pending fetches and timers settle inside act. */
export async function settle(ms = 0): Promise<void> {
  await act(async () => {
    await new Promise((r) => setTimeout(r, ms));
  });
}

type Handler = (url: string, init?: RequestInit) => unknown;

/** Replace fetch with a router of path -> JSON body (or a status number for an error). With `only`, the calls to other paths are answered and not listed. */
export function mockFetch(routes: Record<string, unknown>, only = '') {
  const calls: { url: string; init?: RequestInit }[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (!only || url.split('?')[0] === only) calls.push({ url, init });
    const key = Object.keys(routes).find((k) => url.split('?')[0] === k);
    if (!key) return new Response(JSON.stringify({ detail: 'Not Found' }), { status: 404 });
    const value = routes[key];
    const body = typeof value === 'function' ? (value as Handler)(url, init) : value;
    if (typeof body === 'number') return new Response(JSON.stringify({ detail: `status ${body}` }), { status: body });
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }) as typeof fetch;
  return calls;
}

/** Set a controlled input's value the way React notices. */
export function setInput(el: HTMLInputElement | HTMLSelectElement, value: string) {
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  act(() => {
    Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
  });
}
