import { test } from 'node:test';
import assert from 'node:assert/strict';
import net from 'node:net';
import { once } from 'node:events';
import { WebSocket } from 'ws';
import { createServer } from '../server.mjs';
import { amount, podMachines, podStatus } from '../cluster.mjs';
import { clusterStatus, trackRestarts } from '../status.mjs';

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
  const server = createServer({ password: 'right', cluster, builders: [] }).listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => { server.closeAllConnections(); server.close(); vnc.close(); });
  const origin = `http://127.0.0.1:${server.address().port}`, stream = `${origin.replace('http', 'ws')}/vnc/${machines[0].id}`;
  const ask = (path, options) => fetch(origin + path, { redirect: 'manual', ...options });
  const login = (password, from = origin) => ask('/login', { method: 'POST', headers: { Origin: from }, body: new URLSearchParams({ password }) });

  assert.equal((await ask('/healthz')).status, 200);
  for (const path of ['/', '/health', '/cluster', '/novnc.js']) assert.equal((await ask(path)).headers.get('location'), '/login');
  for (const path of ['/api/machines', '/api/status', '/api/health', '/api/cluster']) assert.equal((await ask(path)).status, 401);
  assert.equal((await login('wrong')).headers.get('set-cookie'), null);
  assert.equal((await login('right', 'http://elsewhere.example')).headers.get('set-cookie'), null);
  const Cookie = (await login('right')).headers.get('set-cookie').split(';')[0];
  const [listed] = await (await ask('/api/machines', { headers: { Cookie } })).json();
  assert.equal(listed.available, true);
  assert.equal('endpoint' in listed, false);
  assert.equal((await (await ask('/api/status', { headers: { Cookie } })).json()).state, 'good');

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
const clusterPod = (name, namespace, { uid = name, phase = 'Running', ready = true, created, readySince, labels = {}, waiting, restarts = 0, finishedAt, nodeName = 'lab66', scheduled } = {}) => ({
  metadata: { uid, name, namespace, labels, creationTimestamp: iso(created) },
  spec: { nodeName, containers: [{ name: 'main' }] },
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
    clusterPod('test-run', 'runs', { created: now - 30, labels: { 'lab.put.gd/run': 'desktop' } }),
    clusterPod('test-fail', 'runs', { created: now - 500, phase: 'Failed', ready: false, finishedAt: now - 400, labels: { 'lab.put.gd/run': 'desktop' } }),
    clusterPod('test-old-fail', 'runs', { created: now - 7200, phase: 'Failed', ready: false, finishedAt: now - 7000, labels: { 'lab.put.gd/run': 'desktop' } }),
    clusterPod('gpu-1', 'gpu', { created: now - 7200, restarts: 4, finishedAt: now - 3600 }), // old restarts (>15m ago)
  ];
  const restarts = trackRestarts(pods, new Map(), now);
  const s = clusterStatus({ nodes, pods, stats, restarts, ok: true, lastOk: now - 2, now });
  assert.equal(s.state, 'good');
  assert.deepEqual(s.problems, []);
  assert.equal(s.failedTestsLastHour, 1);
  assert.deepEqual(s.counts.machines, { ready: 3, total: 3 });
  assert.deepEqual(s.counts.desktops, { ready: 1, total: 2 });
  assert.deepEqual(s.counts.tests, { running: 1, waiting: 0 });
  assert.deepEqual(s.counts.builds, { running: 1, waiting: 0 });
  assert.deepEqual(s.workers, [{ name: 'lab66', cpu: 99, memory: 60 }, { name: 'lab71', cpu: 5, memory: 25 }]);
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
