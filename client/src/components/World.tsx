import { createElement, useEffect } from 'react';

const SCRIPT = '/api/family/world.js';
/** Somebody, some place or some object of a world, in whichever app writes it. */
const OF_A_WORLD = /^hoard:\/\/[^/]+\/(character|place|codex)\//;

/**
 * What the family knows of a thing of a world: for a character, everything the apps have made of them and what a later
 * chapter has left behind; for something made of one, whose it is and of which moment. Nothing when it is neither.
 */
export function World({ uri }: { uri: string }) {
  useEffect(() => {
    if (document.querySelector(`script[src="${SCRIPT}"]`)) return;
    document.head.append(Object.assign(document.createElement('script'), { type: 'module', src: SCRIPT }));
  }, []);
  return OF_A_WORLD.test(uri)
    ? createElement('hoard-world', { uri, heading: '', 'only-made': '', 'data-testid': 'item-world' })
    : createElement('hoard-made-from', { uri, 'data-testid': 'item-made-from' });
}
