import { act } from 'react';
import { expect, it, vi } from 'vitest';
import { ReadingLists } from '../screens/ReadingLists';
import { mockFetch, mount, settle } from './render';

it('copies only the evidence pack, keeps omissions visible and leaves the clipboard intact for empty results', async () => {
  const list = {id: 'coast', name: 'Coast', entries: [
    {id: 'a', title: 'Tides', uri: 'hoard://demo/note/tides'},
    {id: 'b', title: 'Charts', uri: 'hoard://demo/document/charts', locator: 'page:2', revision: 'r1'},
  ]};
  const pack = {claims: [{quote: '  High tide\n'}]};
  const skipped = [{id: 'b', title: 'Charts', reason: 'revision'}];
  const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);
  const calls = mockFetch({'/api/store/reading_lists': (_: string, init?: RequestInit) => {
    const {action} = JSON.parse(String(init?.body));
    if (action === 'evidence') return {pack, skipped};
    return action === 'list' ? {lists: [list]} : {list};
  }});
  const view = await mount(<ReadingLists />, '/reading-lists?list=coast');
  try {
    await settle();
    const button = view.el.querySelector<HTMLButtonElement>('[data-testid="btn-copy-passages-for-writer"]')!;
    await act(async () => button.click());
    expect(JSON.parse(String(calls.at(-1)?.init?.body))).toEqual({action: 'evidence', id: list.id});
    expect(JSON.parse(write.mock.calls[0][0])).toEqual(pack);
    expect(view.el.textContent).toContain('Charts · page 2 — The saved revision is unavailable.');
    pack.claims = [];
    await act(async () => button.click());
    expect(write).toHaveBeenCalledTimes(1);
    expect(view.el.textContent).toContain('No passages could be copied.');
  } finally {
    write.mockRestore();
    view.unmount();
  }
});
