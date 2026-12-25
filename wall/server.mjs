// The lab wall: live desktops, machine health and cluster state on one site.
import http from 'node:http';
import net from 'node:net';
import { createHmac, timingSafeEqual } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { WebSocketServer, WebSocket } from 'ws';
import { Builder } from './builders.mjs';
import { Cluster } from './cluster.mjs';
import { RunHistory } from './history.mjs';
import { Registry } from './registry.mjs';

const pages = {
  '/': ['index.html', 'text/html; charset=utf-8'],
  '/health': ['health.html', 'text/html; charset=utf-8'],
  '/cluster': ['cluster.html', 'text/html; charset=utf-8'],
  '/images': ['images.html', 'text/html; charset=utf-8'],
  '/common.css': ['common.css', 'text/css'],
  '/novnc.js': ['novnc.js', 'text/javascript'],
};
const HEADERS = {
  'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'same-origin',
  'Content-Security-Policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; form-action 'self'; frame-ancestors 'none'",
};
const LIMIT = 4 * 1024 * 1024;
const publicFile = name => new URL(`public/${name}`, import.meta.url);
const same = (a, b) => a.length === b.length && timingSafeEqual(Buffer.from(a), Buffer.from(b));

export function createServer({ password, cluster, builders, registry = null }) {
  if (!password) throw Error('A password is required');
  const digest = text => createHmac('sha256', password).update(text).digest('hex');
  const session = digest('session'); // stays valid across restarts, ends when the password changes
  const signedIn = req => (req.headers.cookie ?? '').split(/; */).some(c => c.startsWith('wall=') && same(c.slice(5), session));
  const sameSite = req => {
    try { return new URL(req.headers.origin).host === req.headers.host; } catch { return false; }
  };
  const machines = () => [...cluster.machines(), ...builders.flatMap(b => b.machines())];

  const server = http.createServer(async (req, res) => {
    const send = (status, body = '', headers = {}) => res.writeHead(status, { ...HEADERS, ...headers }).end(body);
    const json = value => send(200, JSON.stringify(value), { 'Content-Type': 'application/json' });
    const path = req.url.split('?')[0];
    try {
      if (path === '/healthz') return send(200, 'ok');
      if (path === '/login' && req.method === 'POST') {
        let body = '';
        for await (const part of req) if ((body += part).length > 1000) return send(413);
        const given = new URLSearchParams(body).get('password') ?? '';
        if (!sameSite(req) || !same(digest(given), digest(password))) {
          await new Promise(resolve => setTimeout(resolve, 1000));
          return send(303, '', { Location: '/login?wrong' });
        }
        return send(303, '', { Location: '/', 'Set-Cookie': `wall=${session}; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000` });
      }
      if (req.method !== 'GET') return send(405);
      if (path === '/login') return send(200, await readFile(publicFile('login.html')), { 'Content-Type': 'text/html; charset=utf-8' });
      if (path === '/common.css') return send(200, await readFile(publicFile('common.css')), { 'Content-Type': 'text/css' });
      if (!signedIn(req)) return path.startsWith('/api/') ? send(401) : send(303, '', { Location: '/login' });
      if (path === '/api/machines') return json(machines().map(({ endpoint, ...machine }) => ({ ...machine, available: Boolean(endpoint) })));
      if (path === '/api/status') return json(cluster.status());
      if (path === '/api/health') return json({ now: Date.now() / 1000, historySeconds: 600, hosts: [...cluster.hosts(), ...builders.map(b => b.health())] });
      if (path === '/api/cluster') return json(cluster.overview());
      if (path === '/api/images') return json(registry ? await registry.overview() : { ok: false, error: 'Registry not configured', repos: [] });
      if (Object.hasOwn(pages, path)) return send(200, await readFile(publicFile(pages[path][0])), { 'Content-Type': pages[path][1] });
      return send(404);
    } catch (error) {
      console.error(error);
      if (!res.headersSent) send(500);
    }
  });

  const wss = new WebSocketServer({ noServer: true, maxPayload: LIMIT, perMessageDeflate: false });
  const open = new Map(); // websocket -> machine id
  server.on('upgrade', (req, socket, head) => {
    const id = /^\/vnc\/([a-f0-9]{20})$/.exec(req.url)?.[1];
    const machine = id && signedIn(req) && sameSite(req) && machines().find(m => m.id === id);
    if (!machine?.endpoint) return socket.destroy();
    wss.handleUpgrade(req, socket, head, ws => {
      open.set(ws, id);
      ws.on('close', () => open.delete(ws));
      bridge(ws, machine.endpoint);
    });
  });
  // A stream ends when its pod or VM is gone, so a tile never shows a stopped machine.
  const timer = setInterval(() => {
    const ids = new Set(machines().filter(m => m.endpoint).map(m => m.id));
    for (const [ws, id] of open) if (!ids.has(id)) ws.close(1001, 'Machine stopped');
  }, 3000);
  server.on('close', () => clearInterval(timer));
  return server;
}

function bridge(ws, { host, port, builder }) {
  let input, output, stop;
  if (builder) {
    const child = builder.open(port);
    input = child.stdin;
    output = child.stdout;
    stop = () => child.kill();
    child.on('error', () => ws.close(1011, 'VNC unavailable'));
  } else {
    const tcp = net.connect({ host, port, noDelay: true });
    input = output = tcp;
    stop = () => tcp.destroy();
  }
  const timeout = setTimeout(() => { ws.close(1011, 'VNC connection timed out'); stop(); }, 8000);
  output.on('data', data => {
    clearTimeout(timeout);
    if (ws.readyState !== WebSocket.OPEN) return;
    output.pause();
    ws.send(data, { binary: true }, () => output.resume());
  });
  for (const stream of new Set([input, output])) stream.on('error', () => ws.close(1011, 'VNC unavailable'));
  output.on('close', () => ws.close(1001, 'VNC disconnected'));
  ws.on('message', (data, binary) => {
    if (!binary) return ws.close(1003, 'Binary required');
    if (input.writableLength > LIMIT) return ws.close(1009, 'Buffer limit');
    if (input.writable) input.write(data);
  });
  ws.on('error', stop);
  ws.on('close', () => { clearTimeout(timeout); stop(); });
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const settings = JSON.parse(readFileSync('/etc/wall/builders.json', 'utf8'));
  const labDesktops = existsSync('/etc/wall/desktops.json')
    ? JSON.parse(readFileSync('/etc/wall/desktops.json', 'utf8'))
    : (process.env.LAB_DESKTOPS ? JSON.parse(process.env.LAB_DESKTOPS) : {});
  const builders = settings.map(b => new Builder(b, { key: '/etc/wall-ssh/key', knownHosts: '/etc/wall/known_hosts', sockets: '/tmp' }));
  const history = new RunHistory(process.env.HISTORY_FILE || '/var/lib/wall/runs.jsonl');
  const cluster = new Cluster({ history });
  const registry = new Registry({
    url: process.env.REGISTRY_URL || 'http://registry.registry.svc:5000',
    publicUrl: process.env.REGISTRY_PUBLIC_URL || 'http://192.168.68.72:30500',
    cluster, history, labDesktops,
  });
  cluster.start();
  for (const builder of builders) builder.start();
  createServer({ password: process.env.WALL_PASSWORD, cluster, builders, registry }).listen(8080, () => console.log('Lab wall on port 8080'));
  for (const signal of ['SIGTERM', 'SIGINT']) process.on(signal, () => process.exit(0));
}
