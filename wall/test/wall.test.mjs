import { test } from 'node:test';
import assert from 'node:assert/strict';
import net from 'node:net';
import { once } from 'node:events';
import { WebSocket } from 'ws';
import { createServer } from '../server.mjs';
import { amount, podMachines, podStatus } from '../cluster.mjs';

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
  const cluster = { machines: () => machines, hosts: () => [], overview: () => ({}) };
  const server = createServer({ password: 'right', cluster, builders: [] }).listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => { server.closeAllConnections(); server.close(); vnc.close(); });
  const origin = `http://127.0.0.1:${server.address().port}`, stream = `${origin.replace('http', 'ws')}/vnc/${machines[0].id}`;
  const ask = (path, options) => fetch(origin + path, { redirect: 'manual', ...options });
  const login = (password, from = origin) => ask('/login', { method: 'POST', headers: { Origin: from }, body: new URLSearchParams({ password }) });

  assert.equal((await ask('/healthz')).status, 200);
  for (const path of ['/', '/health', '/cluster', '/novnc.js']) assert.equal((await ask(path)).headers.get('location'), '/login');
  for (const path of ['/api/machines', '/api/health', '/api/cluster']) assert.equal((await ask(path)).status, 401);
  assert.equal((await login('wrong')).headers.get('set-cookie'), null);
  assert.equal((await login('right', 'http://elsewhere.example')).headers.get('set-cookie'), null);
  const Cookie = (await login('right')).headers.get('set-cookie').split(';')[0];
  const [listed] = await (await ask('/api/machines', { headers: { Cookie } })).json();
  assert.equal(listed.available, true);
  assert.equal('endpoint' in listed, false);

  for (const headers of [{ Origin: origin }, { Origin: 'http://elsewhere.example', Cookie }])
    await assert.rejects(once(new WebSocket(stream, { headers }), 'open'));
  const ws = new WebSocket(stream, { headers: { Origin: origin, Cookie } });
  assert.equal(String((await once(ws, 'message'))[0]), 'RFB 003.008\n');
  ws.close();
});
