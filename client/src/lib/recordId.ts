/** Random ids also work when the app is served over HTTP on the local network. */
export function recordId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('');
}
