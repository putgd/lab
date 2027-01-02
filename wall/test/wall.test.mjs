import { test } from 'node:test';
import assert from 'node:assert/strict';
import net from 'node:net';
import http from 'node:http';
import { mkdtempSync, rmSync, appendFileSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { once } from 'node:events';
import { WebSocket } from 'ws';
import { createServer } from '../server.mjs';
import { amount, Cluster, fetchPodScreens, parseScreens, podMachines, podStatus } from '../cluster.mjs';
import { clusterStatus, trackRestarts } from '../status.mjs';
import { RunHistory } from '../history.mjs';
import { Registry } from '../registry.mjs';

const pod = (ports, status = {}, metadata = {}) => ({
  metadata: { uid: 'u1', name: 'gnome-1', namespace: 'tests', ...metadata },
  spec: { nodeName: 'lab66', containers: [{ name: 'desktop', ports }] },
  status: { phase: 'Running', podIP: '127.0.0.1', ...status },
});

test('a pod is on the wall only while it runs and has a vnc port', () => {
  const vnc = { name: 'vnc', containerPort: 5900 };
  assert.equal(podMachines([pod([{ name: 'http', containerPort: 80 }])]).length, 0);
  assert.equal(podMachines([pod([vnc], { phase: 'Pending' })]).length, 0);
  assert.equal(podMachines([pod([vnc], {}, { deletionTimestamp: 'now' })]).length, 0);
  const [machine] = podMachines([pod([vnc])]);
  assert.deepEqual(machine.endpoint, { host: '127.0.0.1', port: 5900 });
  assert.equal(machine.group, null);
  assert.equal(podMachines([pod([vnc], {}, { annotations: { 'lab.put.gd/name': 'GNOME 51' } })])[0].name, 'GNOME 51');
});

test('several vnc ports are the screens of one machine', () => {
  const heads = podMachines([pod([{ name: 'vnc-2', containerPort: 5902 }, { name: 'vnc-1', containerPort: 5901 }])]);
  assert.deepEqual(heads.map(h => [h.group, h.head, h.endpoint.port]), [['u1', 0, 5901], ['u1', 1, 5902]]);
});

test('multi-screen layout from port 5909 expands a single-vnc pod and validates bounds', async t => {
  const vnc = [{ name: 'vnc', containerPort: 5900 }];
  const screens = {
    screens: [
      { name: 'HEADLESS-2', port: 5901, x: -1080, y: 0, width: 1080, height: 1920, scale: 1, rotation: 90 },
      { name: 'LAB', port: 5900, x: 0, y: 0, width: 1920, height: 1080, scale: 1, rotation: 0 },
      { name: 'BAD-PORT', port: 22, x: 0, y: 0, width: 800, height: 600 },
      { name: 'DUP-PORT', port: 5901, x: 0, y: 0, width: 800, height: 600 },
      { name: 'BAD-ROT', port: 5902, x: 0, y: 0, width: 800, height: 600, rotation: 45 },
      { name: 'HEADLESS-3', port: 5903, x: 2100, y: -200, width: 1280, height: 720, scale: 1.5, rotation: 0 },
    ],
  };
  const expanded = podMachines([pod(vnc)], new Map([['u1', screens]]));
  assert.deepEqual(expanded.map(m => [m.group, m.head, m.endpoint.port, m.screen.name, m.screen.x, m.screen.width, m.screen.rotation]), [
    ['u1', 0, 5900, 'LAB', 0, 1920, 0],
    ['u1', 1, 5901, 'HEADLESS-2', -1080, 1080, 90],
    ['u1', 2, 5903, 'HEADLESS-3', 2100, 1280, 0],
  ]);

  // One screen, missing base port, or invalid payloads leave the pod as a normal single-screen desktop.
  assert.equal(parseScreens({ screens: [{ name: 'LAB', port: 5900, x: 0, y: 0, width: 1920, height: 1080 }] }), null);
  assert.equal(parseScreens({
    screens: [
      { name: 'MON-2', port: 5901, x: 0, y: 0, width: 1920, height: 1080 },
      { name: 'MON-3', port: 5902, x: 1920, y: 0, width: 1920, height: 1080 },
    ],
  }, 5900), null);
  const single = podMachines([pod(vnc)], new Map([['u1', { screens: [{ name: 'LAB', port: 5900, x: 0, y: 0, width: 1920, height: 1080 }] }]]));
  assert.equal(single.length, 1);
  assert.equal(single[0].group, null);
  assert.equal(single[0].screen, undefined);

  // fetchPodScreens reads /screens.json and cuts off oversized, endless-404 and slow-drip replies.
  let mode = 'ok';
  const timers = new Set();
  const meta = http.createServer((req, res) => {
    if (req.url !== '/screens.json' || mode === '404' || mode === 'endless404') {
      res.writeHead(404);
      if (mode === 'endless404') {
        const iv = setInterval(() => { if (!res.destroyed) res.write('nope\n'); }, 20);
        timers.add(iv);
        res.on('close', () => { clearInterval(iv); timers.delete(iv); });
        return;
      }
      return res.end();
    }
    if (mode === 'big') return res.writeHead(200).end('x'.repeat(20000));
    if (mode === 'drip') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      const iv = setInterval(() => { if (!res.destroyed) res.write(' '); }, 60);
      timers.add(iv);
      res.on('close', () => { clearInterval(iv); timers.delete(iv); });
      return;
    }
    res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(screens));
  }).listen(0, '127.0.0.1');
  await once(meta, 'listening');
  t.after(() => { for (const iv of timers) clearInterval(iv); meta.closeAllConnections(); meta.close(); });

  const fetched = await fetchPodScreens('127.0.0.1', { port: meta.address().port, timeout: 300 });
  assert.equal(fetched.kind, 'ok');
  assert.equal(parseScreens(fetched.data).length, 3);
  mode = '404';
  assert.equal((await fetchPodScreens('127.0.0.1', { port: meta.address().port, timeout: 300 })).kind, 'refused');
  mode = 'endless404';
  const t404 = Date.now();
  assert.equal((await fetchPodScreens('127.0.0.1', { port: meta.address().port, timeout: 300 })).kind, 'refused');
  assert.ok(Date.now() - t404 < 250);
  mode = 'big';
  assert.equal((await fetchPodScreens('127.0.0.1', { port: meta.address().port, timeout: 300 })).kind, 'refused');
  mode = 'drip';
  const tDrip = Date.now();
  assert.equal((await fetchPodScreens('127.0.0.1', { port: meta.address().port, timeout: 200 })).kind, 'timeout');
  assert.ok(Date.now() - tDrip < 500);

  // Cluster.readScreens keeps layout across up to 2 transient timeouts, drops immediately on refused.
  const vnc0 = net.createServer(s => s.on('error', () => {}).write('RFB-0\n')).listen(0, '127.0.0.1');
  await once(vnc0, 'listening');
  t.after(() => { vnc0.close(); });
  let currentReply = {
    kind: 'ok',
    data: {
      screens: [
        { name: 'LAB', port: vnc0.address().port, x: 0, y: 0, width: 1920, height: 1080, scale: 1, rotation: 0 },
        { name: 'MON-2', port: 5901, x: 1920, y: 0, width: 1080, height: 1920, scale: 1, rotation: 90 },
      ],
    },
  };
  const cluster = new Cluster({ fetchScreens: async () => currentReply });
  cluster.pods = [pod([{ name: 'vnc', containerPort: vnc0.address().port }])];
  await cluster.readScreens();
  assert.equal(cluster.machines().length, 2);
  assert.equal(cluster.machines()[1].screen.rotation, 90);
  currentReply = { kind: 'timeout' };
  await cluster.readScreens();
  assert.equal(cluster.machines().length, 2); // 1st timeout keeps layout
  await cluster.readScreens();
  assert.equal(cluster.machines().length, 2); // 2nd timeout keeps layout
  await cluster.readScreens();
  assert.equal(cluster.machines().length, 1); // 3rd consecutive timeout drops
  currentReply = {
    kind: 'ok',
    data: {
      screens: [
        { name: 'LAB', port: vnc0.address().port, x: 0, y: 0, width: 1920, height: 1080 },
        { name: 'MON-2', port: 5901, x: 1920, y: 0, width: 1920, height: 1080 },
      ],
    },
  };
  await cluster.readScreens();
  assert.equal(cluster.machines().length, 2);
  currentReply = { kind: 'refused' };
  await cluster.readScreens();
  assert.equal(cluster.machines().length, 1); // connection refused drops at once
  assert.equal(cluster.machines()[0].group, null);
});

test('amounts and pod states read like kubectl', () => {
  assert.equal(amount('250m'), 0.25);
  assert.equal(amount('2Gi'), 2 ** 31);
  assert.equal(amount('32564268Ki'), 32564268 * 1024);
  assert.equal(podStatus(pod([], { containerStatuses: [{ state: { waiting: { reason: 'CrashLoopBackOff' } } }] })), 'CrashLoopBackOff');
  assert.equal(podStatus(pod([], { phase: 'Succeeded', containerStatuses: [{ state: { terminated: { reason: 'Completed', exitCode: 0 } } }] })), 'Completed');
  assert.equal(podStatus(pod([])), 'Running');
});

test('nothing opens without the password, and a stream reaches the pod with it', async t => {
  const vnc = net.createServer(socket => socket.on('error', () => {}).write('RFB 003.008\n')).listen(0, '127.0.0.1');
  await once(vnc, 'listening');
  const machines = podMachines([pod([{ name: 'vnc', containerPort: vnc.address().port }])]);
  const cluster = { machines: () => machines, hosts: () => [], overview: () => ({}), status: () => ({ ok: true, state: 'good', problems: [] }) };
  const registry = { overview: async () => ({ ok: true, repos: [] }) };
  const server = createServer({ password: 'right', cluster, builders: [], registry }).listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => { server.closeAllConnections(); server.close(); vnc.close(); });
  const origin = `http://127.0.0.1:${server.address().port}`, stream = `${origin.replace('http', 'ws')}/vnc/${machines[0].id}`;
  const ask = (path, options) => fetch(origin + path, { redirect: 'manual', ...options });
  const login = (password, from = origin) => ask('/login', { method: 'POST', headers: { Origin: from }, body: new URLSearchParams({ password }) });

  assert.equal((await ask('/healthz')).status, 200);
  for (const path of ['/', '/health', '/cluster', '/images', '/novnc.js']) assert.equal((await ask(path)).headers.get('location'), '/login');
  for (const path of ['/api/machines', '/api/status', '/api/health', '/api/cluster', '/api/images']) assert.equal((await ask(path)).status, 401);
  assert.equal((await login('wrong')).headers.get('set-cookie'), null);
  assert.equal((await login('right', 'http://elsewhere.example')).headers.get('set-cookie'), null);
  const Cookie = (await login('right')).headers.get('set-cookie').split(';')[0];
  const [listed] = await (await ask('/api/machines', { headers: { Cookie } })).json();
  assert.equal(listed.available, true);
  assert.equal('endpoint' in listed, false);
  assert.equal((await (await ask('/api/status', { headers: { Cookie } })).json()).state, 'good');
  assert.equal((await ask('/images', { headers: { Cookie } })).status, 200);
  assert.equal((await (await ask('/api/images', { headers: { Cookie } })).json()).ok, true);

  for (const headers of [{ Origin: origin }, { Origin: 'http://elsewhere.example', Cookie }])
    await assert.rejects(once(new WebSocket(stream, { headers }), 'open'));
  const ws = new WebSocket(stream, { headers: { Origin: origin, Cookie } });
  assert.equal(String((await once(ws, 'message'))[0]), 'RFB 003.008\n');
  ws.close();
});

const iso = sec => new Date(sec * 1000).toISOString();
const node = (name, { server = false, ready = true, pressure = [] } = {}) => ({
  metadata: { name, labels: server ? { 'node-role.kubernetes.io/control-plane': 'true' } : {} },
  status: {
    conditions: [
      { type: 'Ready', status: ready ? 'True' : 'False' },
      ...['MemoryPressure', 'DiskPressure', 'PIDPressure'].map(type => ({ type, status: pressure.includes(type) ? 'True' : 'False' })),
    ],
  },
});
const nodeStats = (entries) => new Map(entries.map(([name, { cpu = 10, memPct = 30, diskPct = 40 }]) => [name, {
  data: {
    cpu: { percent: cpu },
    memory: { used: memPct, total: 100 },
    disks: [{ mount: '/var', used: diskPct, total: 100 }],
  },
}]));
const clusterPod = (name, namespace, { uid = name, phase = 'Running', ready = true, created, readySince, labels = {}, waiting, restarts = 0, finishedAt, nodeName = 'lab66', scheduled, ports = [] } = {}) => ({
  metadata: { uid, name, namespace, labels, creationTimestamp: iso(created) },
  spec: { nodeName, containers: [{ name: 'main', ports }] },
  status: {
    phase,
    conditions: [
      { type: 'Ready', status: ready ? 'True' : 'False', lastTransitionTime: iso(readySince ?? created) },
      ...(scheduled ? [scheduled] : []),
    ],
    containerStatuses: [{
      name: 'main', ready, restartCount: restarts,
      state: waiting ? { waiting: { reason: waiting } } : finishedAt ? { terminated: { finishedAt: iso(finishedAt) } } : { running: {} },
      lastState: finishedAt ? { terminated: { finishedAt: iso(finishedAt) } } : {},
    }],
  },
});

test('cluster status reports all good and ignores failed tests, busy builds, normal startup and old restarts', () => {
  const now = 1_770_000_000;
  const nodes = [node('lab72', { server: true }), node('lab66'), node('lab71')];
  const stats = nodeStats([['lab72', { cpu: 12, memPct: 40, diskPct: 50 }], ['lab66', { cpu: 99, memPct: 60, diskPct: 70 }], ['lab71', { cpu: 5, memPct: 25, diskPct: 30 }]]);
  const pods = [
    clusterPod('gnome-rpm-1', 'desktops', { created: now - 3600, labels: { app: 'gnome-rpm', 'lab.put.gd/run': 'desktop' } }),
    clusterPod('kde-rpm-1', 'desktops', { created: now - 60, ready: false, labels: { app: 'kde-rpm', 'lab.put.gd/run': 'desktop' } }), // normal startup (<2m)
    clusterPod('wall-1', 'wall', { created: now - 3600, labels: { app: 'wall' } }),
    clusterPod('registry-1', 'registry', { created: now - 3600, labels: { app: 'registry' } }),
    clusterPod('build-1', 'runs', { created: now - 120, labels: { 'lab.put.gd/run': 'build' } }),
    clusterPod('test-run', 'runs', { created: now - 30, labels: { 'lab.put.gd/run': 'desktop' }, ports: [{ name: 'vnc', containerPort: 5900 }] }),
    clusterPod('test-fail', 'runs', { created: now - 500, phase: 'Failed', ready: false, finishedAt: now - 400, labels: { 'lab.put.gd/run': 'desktop' } }),
    clusterPod('test-old-fail', 'runs', { created: now - 7200, phase: 'Failed', ready: false, finishedAt: now - 7000, labels: { 'lab.put.gd/run': 'desktop' } }),
    clusterPod('gpu-1', 'gpu', { created: now - 7200, restarts: 4, finishedAt: now - 3600 }), // old restarts (>15m ago)
  ];
  const restarts = trackRestarts(pods, new Map(), now);
  const s = clusterStatus({ nodes, pods, stats, restarts, ok: true, lastOk: now - 2, now, failedTestsLastHour: 1 });
  assert.equal(s.state, 'good');
  assert.deepEqual(s.problems, []);
  assert.equal(s.failedTestsLastHour, 1);
  assert.deepEqual(s.counts.machines, { ready: 3, total: 3 });
  assert.deepEqual(s.counts.desktops, { ready: 1, total: 2 });
  assert.equal(s.counts.desktopsRunning, 1);
  assert.deepEqual(s.counts.tests, { running: 1, waiting: 0 });
  assert.deepEqual(s.counts.builds, { running: 1, waiting: 0 });
  assert.deepEqual(s.workers, [{ name: 'lab66', cpu: 99, memory: 60 }, { name: 'lab71', cpu: 5, memory: 25 }]);

  // Zero always-on desktops and zero running desktops is normal and never a problem.
  const quiet = clusterStatus({ nodes, pods: [clusterPod('wall-1', 'wall', { created: now - 3600, labels: { app: 'wall' } })], stats, ok: true, lastOk: now, now });
  assert.equal(quiet.state, 'good');
  assert.deepEqual(quiet.problems, []);
  assert.deepEqual(quiet.counts.desktops, { ready: 0, total: 0 });
  assert.equal(quiet.counts.desktopsRunning, 0);
});

test('cluster status detects each kind of problem and links machine resources to Health', () => {
  const now = 1_770_000_000;
  const baseNodes = [node('lab72', { server: true }), node('lab66'), node('lab71')];
  const baseStats = nodeStats([['lab72', {}], ['lab66', {}], ['lab71', {}]]);

  // Node not ready & pressure
  let s = clusterStatus({
    nodes: [node('lab72', { server: true }), node('lab66', { pressure: ['MemoryPressure', 'PIDPressure'] }), node('lab71', { ready: false })],
    pods: [], stats: baseStats, ok: true, lastOk: now, now,
  });
  assert.equal(s.state, 'bad');
  assert.equal(s.problems[0].text, 'lab71 is not ready');
  assert.equal(s.problems[0].href, '/cluster');
  assert.ok(s.problems.some(p => p.text === 'lab66 is under memory pressure' && p.href === '/health'));
  assert.ok(s.problems.some(p => p.text === 'lab66 is under process pressure' && p.href === '/cluster'));

  // Disk > 85% (warn) and >= 92% (bad), both linking to /health
  s = clusterStatus({
    nodes: baseNodes, pods: [],
    stats: nodeStats([['lab72', { diskPct: 87 }], ['lab66', { diskPct: 92 }], ['lab71', { diskPct: 40 }]]),
    ok: true, lastOk: now, now,
  });
  assert.equal(s.state, 'bad');
  assert.deepEqual(s.problems.map(p => [p.severity, p.text, p.href]), [
    ['bad', "lab66's disk is 92% full", '/health'],
    ['warn', "lab72's disk is 87% full", '/health'],
  ]);

  // Core pod not ready > 2 minutes (desktop, wall, registry)
  s = clusterStatus({
    nodes: baseNodes, stats: baseStats, ok: true, lastOk: now, now,
    pods: [
      clusterPod('registry-1', 'registry', { created: now - 300, ready: false, labels: { app: 'registry' } }),
      clusterPod('gnome-rpm-1', 'desktops', { created: now - 180, ready: false, labels: { app: 'gnome-rpm' } }),
    ],
  });
  assert.deepEqual(s.problems.map(p => p.text), ['the registry is not ready', 'gnome-rpm is not ready']);

  // Container restarted 3+ times in the last 15 minutes
  const restartState = new Map();
  const podR = r => [clusterPod('kde-rpm-1', 'desktops', { uid: 'p-r', created: now - 3600, restarts: r, labels: { app: 'kde-rpm' } })];
  trackRestarts(podR(1), restartState, now - 600);
  trackRestarts(podR(2), restartState, now - 400);
  trackRestarts(podR(3), restartState, now - 200);
  trackRestarts(podR(4), restartState, now - 10);
  s = clusterStatus({ nodes: baseNodes, pods: podR(4), stats: baseStats, restarts: restartState, ok: true, lastOk: now, now });
  assert.deepEqual(s.problems.map(p => p.text), ['kde-rpm keeps restarting']);

  // Image pull failure
  s = clusterStatus({
    nodes: baseNodes, stats: baseStats, ok: true, lastOk: now, now,
    pods: [clusterPod('bad-pod', 'runs', { created: now - 30, phase: 'Pending', ready: false, waiting: 'ImagePullBackOff' })],
  });
  assert.deepEqual(s.problems.map(p => p.text), ["bad-pod can't pull its image"]);

  // Pod waiting for a place > 5 minutes
  s = clusterStatus({
    nodes: baseNodes, stats: baseStats, ok: true, lastOk: now, now,
    pods: [clusterPod('build-1', 'runs', {
      created: now - 370, phase: 'Pending', ready: false, nodeName: null,
      labels: { 'lab.put.gd/run': 'build' },
      scheduled: { type: 'PodScheduled', status: 'False', lastTransitionTime: iso(now - 365) },
    })],
  });
  assert.equal(s.state, 'warn');
  assert.deepEqual(s.problems.map(p => p.text), ['a build has been waiting for a place for 6 minutes']);
});

test('cluster status caps at three worst problems and flags stale or unreachable data', () => {
  const now = 1_770_000_000;
  const nodes = [
    node('lab72', { server: true }),
    node('lab66', { ready: false }),
    node('lab71', { pressure: ['MemoryPressure'] }),
  ];
  const stats = nodeStats([['lab72', { diskPct: 95 }], ['lab66', { diskPct: 88 }], ['lab71', { diskPct: 40 }]]);
  const pods = [
    clusterPod('bad-img', 'runs', { created: now - 20, phase: 'Pending', ready: false, waiting: 'ErrImagePull' }),
    clusterPod('slow-build', 'runs', { created: now - 600, phase: 'Pending', ready: false, nodeName: null, labels: { 'lab.put.gd/run': 'build' } }),
  ];
  const s = clusterStatus({ nodes, pods, stats, ok: true, lastOk: now, now });
  assert.equal(s.problems.length, 3);
  assert.equal(s.moreProblems, 3);
  assert.deepEqual(s.problems.map(p => p.text), [
    'lab66 is not ready',
    "lab72's disk is 95% full",
    'lab71 is under memory pressure',
  ]);

  // Stale data (> 30s old) must never report "good"
  const stale = clusterStatus({ nodes: [node('lab72', { server: true })], pods: [], ok: true, lastOk: now - 45, now });
  assert.equal(stale.stale, true);
  assert.equal(stale.state, 'unreachable');
  assert.equal(stale.age, 45);

  // Unreachable API
  const down = clusterStatus({ nodes: [node('lab72', { server: true })], pods: [], ok: false, lastOk: now - 10, now });
  assert.equal(down.stale, true);
  assert.equal(down.state, 'unreachable');
  assert.equal(down.age, 10);
});

const testRunPod = (uid, { image = 'localhost:30500/gnome:tag1', putgd = 'localhost:30500/putgd:p1', phase = 'Succeeded', nodeName = 'lab71', startedAt, finishedAt, owner = 'Job', deleted } = {}) => ({
  metadata: { uid, name: `test-${uid}`, namespace: 'runs', ownerReferences: [{ kind: owner }],
    ...(deleted ? { deletionTimestamp: iso(deleted) } : {}), labels: { 'lab.put.gd/run': 'desktop' }, creationTimestamp: iso(startedAt) },
  spec: {
    nodeName,
    containers: [{ name: 'desktop', image }],
    volumes: putgd ? [{ name: 'putgd', image: { reference: putgd } }] : [],
  },
  status: {
    phase,
    containerStatuses: [{ name: 'desktop', state: { terminated: { startedAt: iso(startedAt), finishedAt: finishedAt && iso(finishedAt) } } }],
  },
});

test('run history counts each run once across a restart, keeps runs from downtime, and trims past 90 days', t => {
  const dir = mkdtempSync(join(tmpdir(), 'wall-hist-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const file = join(dir, 'runs.jsonl');
  const now = 1_770_000_000;

  const h1 = new RunHistory(file, now - 100 * 86400);
  const oldPod = testRunPod('old', { startedAt: now - 95 * 86400, finishedAt: now - 95 * 86400 + 30 });
  const passPod = testRunPod('u-pass', { startedAt: now - 600, finishedAt: now - 560, phase: 'Succeeded' });
  const failPod = testRunPod('u-fail', { startedAt: now - 300, finishedAt: now - 280, phase: 'Failed', putgd: 'localhost:30500/dev/putgd:abc-fedora45' });
  const buildPod = {
    metadata: { uid: 'u-build', name: 'build-1', namespace: 'runs', labels: { 'lab.put.gd/run': 'build' } },
    spec: { containers: [{ name: 'build', image: 'ghcr.io/putgd/putgd-ci:x' }] },
    status: { phase: 'Succeeded' },
  };
  assert.equal(h1.recordPods([oldPod, passPod, buildPod], now), 2);
  assert.equal(h1.recordPods([passPod], now), 0); // already seen

  // Simulate wall restart: failPod finished while down, passPod is still in the cluster, oldPod is > 90 days old.
  const h2 = new RunHistory(file, now);
  assert.equal(h2.records.length, 1); // oldPod trimmed on reload, passPod kept
  assert.equal(h2.recordPods([passPod, failPod], now), 1); // only failPod is new

  const stats = h2.stats(now);
  assert.equal(stats.covers30Days, true); // started timestamp preserved across trim
  assert.equal(stats.runs24h, 2);
  assert.deepEqual(stats.byTag.get('gnome:tag1').d30, { total: 2, passed: 1, failed: 1 });
  assert.deepEqual(stats.byTag.get('putgd:p1').d30, { total: 1, passed: 1, failed: 0 });
  assert.deepEqual(stats.byTag.get('dev/putgd:abc-fedora45').d30, { total: 1, passed: 0, failed: 1 });
});

test('only finished test jobs count, not a desktop opened by hand or a test somebody stopped', () => {
  const now = 1_770_000_000;
  const history = new RunHistory(null, now);
  history.recordPods([
    testRunPod('by-hand', { startedAt: now - 60, finishedAt: now - 5, owner: 'ReplicaSet' }),
    // Kubernetes moves the deletion time to the very end, after the container has finished
    testRunPod('stopped', { startedAt: now - 60, phase: 'Running', deleted: now + 5 }),
    testRunPod('stopped', { startedAt: now - 60, finishedAt: now - 8, phase: 'Failed', deleted: now - 1 }),
    testRunPod('removed-after', { startedAt: now - 60, finishedAt: now - 20, phase: 'Failed', deleted: now - 10 }),
    testRunPod('old-fail', { startedAt: now - 7300, finishedAt: now - 7200, phase: 'Failed' }),
  ], now);
  assert.deepEqual(history.records.map(r => r.uid), ['removed-after', 'old-fail']);
  assert.equal(history.failedSince(now - 3600), 1);
});

test('a broken half-written last line does not break run history', t => {
  const dir = mkdtempSync(join(tmpdir(), 'wall-broken-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const file = join(dir, 'runs.jsonl');
  const now = 1_770_000_000;

  const h1 = new RunHistory(file, now - 3600);
  h1.recordPods([testRunPod('good1', { startedAt: now - 200, finishedAt: now - 150 })], now);
  // Corrupt the tail with a half-written JSON line and no trailing newline.
  appendFileSync(file, '{"uid":"half","image":"gnome:ta', 'utf8');

  const h2 = new RunHistory(file, now);
  assert.equal(h2.records.length, 1);
  assert.equal(h2.records[0].uid, 'good1');
  assert.equal(h2.recordPods([testRunPod('good2', { startedAt: now - 60, finishedAt: now - 20 })], now), 1);

  const lines = readFileSync(file, 'utf8').trim().split('\n');
  assert.equal(lines.length, 3); // started header + 2 valid runs
  for (const line of lines) assert.doesNotThrow(() => JSON.parse(line));
});

test('reads Zot GraphQL answers, deduplicates shared layers, joins cluster use, and enforces the 30-day unused rule', async t => {
  const now = 1_770_000_000;
  let calls = 0;
  const zot = http.createServer(async (req, res) => {
    calls++;
    let body = '';
    for await (const chunk of req) body += chunk;
    const { query, variables } = JSON.parse(body);
    res.setHeader('Content-Type', 'application/json');
    if (query.includes('RepoListWithNewestImage')) {
      return res.end(JSON.stringify({
        data: {
          RepoListWithNewestImage: {
            Page: { TotalCount: 3, ItemCount: 3 },
            Results: [
              { Name: 'gnome', Size: '1500', LastUpdated: iso(now - 60), DownloadCount: 5 },
              { Name: 'kde', Size: '1200', LastUpdated: iso(now - 3600), DownloadCount: 2 },
              { Name: 'dev/putgd', Size: '400', LastUpdated: iso(now - 40 * 86400), DownloadCount: 1 },
            ],
          },
        },
      }));
    }
    const byRepo = {
      gnome: [
        { Tag: 'new', Digest: 'sha256:1', Size: '1000', DownloadCount: 3, PushTimestamp: iso(now - 60), LastPullTimestamp: iso(now - 30), Manifests: [{ Layers: [{ Digest: 'sha256:base', Size: '700' }, { Digest: 'sha256:g1', Size: '300' }] }] },
        { Tag: 'old-unused', Digest: 'sha256:2', Size: '900', DownloadCount: 1, PushTimestamp: iso(now - 45 * 86400), LastPullTimestamp: iso(now - 45 * 86400), Manifests: [{ Layers: [{ Digest: 'sha256:base', Size: '700' }, { Digest: 'sha256:g0', Size: '200' }] }] },
      ],
      kde: [
        { Tag: 'old-ran', Digest: 'sha256:3', Size: '1200', DownloadCount: 2, PushTimestamp: iso(now - 45 * 86400), LastPullTimestamp: iso(now - 40 * 86400), Manifests: [{ Layers: [{ Digest: 'sha256:base', Size: '700' }, { Digest: 'sha256:k1', Size: '500' }] }] },
      ],
      'dev/putgd': [
        { Tag: 'old-dev', Digest: 'sha256:4', Size: '400', DownloadCount: 1, PushTimestamp: iso(now - 45 * 86400), LastPullTimestamp: iso(now - 45 * 86400), Manifests: [{ Layers: [{ Digest: 'sha256:d1', Size: '400' }] }] },
      ],
    };
    const Results = byRepo[variables.repo] ?? [];
    res.end(JSON.stringify({ data: { ImageList: { Page: { TotalCount: Results.length, ItemCount: Results.length }, Results } } }));
  }).listen(0, '127.0.0.1');
  await once(zot, 'listening');
  t.after(() => zot.close());

  const cluster = {
    registryVolume: { availableBytes: 100_000, capacityBytes: 200_000, node: 'lab72' },
    pods: [
      { metadata: { uid: 'd1', name: 'gnome-rpm-1', namespace: 'desktops', labels: { app: 'gnome-rpm' } }, spec: { containers: [{ name: 'desktop', image: 'localhost:30500/gnome:new' }], volumes: [] }, status: { phase: 'Running' } },
      { metadata: { uid: 'b1', name: 'build-1', namespace: 'runs', labels: { 'lab.put.gd/run': 'build' } }, spec: { containers: [{ name: 'build', image: 'ghcr.io/x:y', env: [{ name: 'TAG', value: 'dev/putgd:old-dev' }] }] }, status: { phase: 'Running' } },
    ],
  };

  // First: history covers only 10 days -> nothing may be marked unused yet.
  let coversDays = 10;
  const history = {
    stats: () => ({
      start: now - coversDays * 86400, days: coversDays, covers30Days: coversDays >= 30,
      runs24h: 1, runs7d: 1, runs30d: 1,
      byTag: new Map([['kde:old-ran', { h24: { total: 1, passed: 1, failed: 0 }, d7: { total: 1, passed: 1, failed: 0 }, d30: { total: 1, passed: 1, failed: 0 }, lastRun: { at: now - 100, passed: true, desktop: 'kde', machine: 'lab71' } }]]),
    }),
  };

  const reg = new Registry({
    url: `http://127.0.0.1:${zot.address().port}`,
    publicUrl: 'http://192.0.2.72:30500',
    cluster, history,
    labDesktops: { gnome: { image: 'gnome:new' } },
    cacheMs: 30000,
  });

  const first = await reg.overview(now);
  assert.equal(first.ok, true);
  assert.equal(calls, 4); // 1 repo list + 3 tag lists
  // Cross-repo shared layer (700) counted once: (1500 + 1200 + 400) - 700 = 2400
  assert.equal(first.totals.diskBytes, 2400);
  assert.equal(first.totals.volume.availableBytes, 100_000);
  const gnome1 = first.repos.find(r => r.name === 'gnome');
  assert.equal(gnome1.diskBytes, 1500);
  assert.equal(gnome1.tags[0].tag, 'new');
  assert.deepEqual(gnome1.tags[0].labJson, ['gnome']);
  assert.equal(gnome1.tags[0].whereNow[0].kind, 'always-on');
  assert.equal(gnome1.tags[1].unused, false); // history < 30 days
  assert.equal(first.repos.find(r => r.name === 'dev/putgd').url, 'http://192.0.2.72:30500/image/dev%2Fputgd');

  // Second call within cache TTL reuses Zot answer without hitting Zot again, while reflecting 35-day history.
  coversDays = 35;
  const second = await reg.overview(now + 5);
  assert.equal(calls, 4);
  const gnome2 = second.repos.find(r => r.name === 'gnome');
  const kde2 = second.repos.find(r => r.name === 'kde');
  const dev2 = second.repos.find(r => r.name === 'dev/putgd');
  assert.equal(gnome2.tags[0].unused, false); // running & recent
  assert.equal(gnome2.tags[1].unused, true);  // >30d old, outside dev/, 0 runs, history >= 30d
  assert.equal(kde2.tags[0].unused, false);   // ran in last 30d
  assert.equal(dev2.tags[0].unused, false);   // dev/ excluded
  assert.equal(dev2.tags[0].whereNow[0].kind, 'build');
});

test('a down registry returns an error payload while the rest of the wall keeps working', async t => {
  const cluster = { machines: () => [], hosts: () => [], overview: () => ({ ok: true, nodes: [], pods: [], events: [] }), status: () => ({ ok: true, state: 'good', problems: [] }), pods: [], registryVolume: null };
  const registry = new Registry({
    url: 'http://127.0.0.1:1',
    publicUrl: 'http://192.0.2.72:30500',
    cluster,
    fetchImpl: async () => { throw Error('connect ECONNREFUSED'); },
  });
  const server = createServer({ password: 'right', cluster, builders: [], registry }).listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => { server.closeAllConnections(); server.close(); });
  const origin = `http://127.0.0.1:${server.address().port}`;
  const login = await fetch(`${origin}/login`, { method: 'POST', redirect: 'manual', headers: { Origin: origin }, body: new URLSearchParams({ password: 'right' }) });
  const Cookie = login.headers.get('set-cookie').split(';')[0];

  const imgRes = await fetch(`${origin}/api/images`, { headers: { Cookie } });
  assert.equal(imgRes.status, 200);
  const imgData = await imgRes.json();
  assert.equal(imgData.ok, false);
  assert.match(imgData.error, /ECONNREFUSED/);

  for (const path of ['/api/machines', '/api/status', '/api/health', '/api/cluster']) {
    assert.equal((await fetch(`${origin}${path}`, { headers: { Cookie } })).status, 200);
  }
});
