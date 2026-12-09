// A test server for the headless pass: serves the built UI from
// mopple_hoard/static with the SPA fallback, and answers the API the screens
// call the way a fresh instance with no data would. No real data is read.
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { extname, join, normalize, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const STATIC = resolve(fileURLToPath(new URL('../../mopple_hoard/static', import.meta.url)));
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.ico': 'image/x-icon' };

const EMPTY = {
  'GET /api/health': {
    service: 'mopple-hoard',
    version: '0.1.0',
    modules: { store: true, brain: true, embed: false, tools: true, catalog: false },
    hoard_link: { connected: false },
  },
  'GET /api/refresh': { enabled: false, running: false, plan_file: 'refresh-sources.json', background: null, problems: [], sources: [] },
  'GET /api/store/vectors': { coverage: { items: { with_text: 0, by_model: {} }, chunks: { with_text: 0, by_model: {} } }, filler: null },
  'GET /api/brain/status': { enabled: true, vault_dir: 'data/vault', notes: 0, entities: 0, relations: 0, last_sync: null },
  'GET /api/brain/tree': { notes: [], folders: [] },
  'GET /api/brain/tags': { tags: [] },
  'GET /api/brain/trash': { items: [] },
  'GET /api/brain/review': { contradictions: [], expired: [], counts: {} },
  'GET /api/brain/entities': { entities: [] },
  'GET /api/brain/settings': {},
  'GET /api/brain/bases': { bases: [] },
  'GET /api/brain/graph': { nodes: [], edges: [] },
  'GET /api/brain/galaxy': { nodes: [], edges: [] },
};

export function start(port = 0) {
  const seen = [];
  const server = createServer(async (req, res) => {
    const url = new URL(req.url, 'http://x');
    const key = `${req.method} ${url.pathname}`;
    if (url.pathname.startsWith('/api/')) {
      seen.push(key);
      let body = EMPTY[key];
      if (key === 'POST /api/store/recall') body = { hits: [], mode: 'text', vector_status: 'no embedding model configured' };
      if (body === undefined) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        return res.end(JSON.stringify({ detail: `No route ${key} in the test server` }));
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify(body));
    }
    const rel = normalize(decodeURIComponent(url.pathname)).replace(/^([/\\])+/, '');
    let file = join(STATIC, rel);
    if (!file.startsWith(STATIC) || !extname(file)) file = join(STATIC, 'index.html');
    try {
      const data = await readFile(file);
      res.writeHead(200, { 'Content-Type': TYPES[extname(file)] ?? 'application/octet-stream' });
      res.end(data);
    } catch {
      res.writeHead(404);
      res.end();
    }
  });
  return new Promise((ok) => server.listen(port, '127.0.0.1', () => ok({ server, port: server.address().port, seen })));
}
