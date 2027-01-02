// Reads the cluster through the Kubernetes API and each node's kubelet. It never changes anything.
import http from 'node:http';
import https from 'node:https';
import readline from 'node:readline';
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { clusterStatus, trackRestarts } from './status.mjs';

const account = '/var/run/secrets/kubernetes.io/serviceaccount';
const HISTORY = 600; // seconds of chart history
const SCREENS_PORT = 5909;
const MIN_VNC_PORT = 5900;
const MAX_VNC_PORT = 5905;
const MAX_SCREENS = 6;
const MAX_SCREENS_BYTES = 16384;
const SCREENS_TIMEOUT_MS = 500;
const SCREENS_POLL_MS = 4000;
const ROTATIONS = new Set([0, 90, 180, 270]);
const finiteIn = (v, min, max) => typeof v === 'number' && Number.isFinite(v) && v >= min && v <= max;

async function get(host, port, path) {
  const [ca, token] = await Promise.all([readFile(`${account}/ca.crt`), readFile(`${account}/token`, 'utf8')]);
  return new Promise((resolve, reject) => {
    const request = https.get({ host, port, path, ca, headers: { Authorization: `Bearer ${token}` }, timeout: 5000 }, response => {
      const parts = [];
      response.on('data', part => parts.push(part));
      response.on('error', reject);
      response.on('end', () => {
        if (response.statusCode !== 200) return reject(Error(`${path}: HTTP ${response.statusCode}`));
        try { resolve(JSON.parse(Buffer.concat(parts))); } catch (error) { reject(error); }
      });
    });
    request.on('timeout', () => request.destroy(Error(`${path}: timed out`)));
    request.on('error', reject);
  });
}

const api = path => get(process.env.KUBERNETES_SERVICE_HOST, process.env.KUBERNETES_SERVICE_PORT || 443, path);
const seconds = time => time ? Date.parse(time) / 1000 : null;

// A Kubernetes amount such as 500m, 16Gi or 20 as a number.
export function amount(text) {
  const match = /^([\d.]+)(m|[kMGT]i?|Ki)?$/.exec(String(text ?? ''));
  if (!match) return 0;
  const scale = { m: 1e-3, k: 1e3, M: 1e6, G: 1e9, T: 1e12, Ki: 2 ** 10, Mi: 2 ** 20, Gi: 2 ** 30, Ti: 2 ** 40 };
  return Number(match[1]) * (scale[match[2]] ?? 1);
}

// The same words kubectl uses in its STATUS column.
export function podStatus(pod) {
  if (pod.metadata.deletionTimestamp) return 'Terminating';
  const init = pod.status.initContainerStatuses ?? [];
  const sidecars = new Set((pod.spec.initContainers ?? []).filter(c => c.restartPolicy === 'Always').map(c => c.name));
  const pending = init.findIndex(c => sidecars.has(c.name) ? !c.started : c.state?.terminated?.exitCode !== 0);
  if (pod.status.phase === 'Pending' && pending >= 0) {
    const reason = init[pending].state?.waiting?.reason;
    return `Init:${reason && reason !== 'PodInitializing' ? reason : `${pending}/${init.length}`}`;
  }
  for (const { state } of pod.status.containerStatuses ?? []) {
    if (state?.waiting?.reason) return state.waiting.reason;
    if (state?.terminated && pod.status.phase !== 'Running') return state.terminated.reason || `Exit ${state.terminated.exitCode}`;
  }
  return pod.status.reason || pod.status.phase || 'Unknown';
}

// Validate the screen layout a pod reports on port 5909. Returns null unless 2..6 valid screens are present.
export function parseScreens(data, basePort = 5900) {
  const list = Array.isArray(data) ? data : data?.screens;
  if (!Array.isArray(list)) return null;
  const seen = new Set();
  const screens = [];
  for (const raw of list) {
    if (!raw || typeof raw !== 'object') continue;
    const port = raw.port;
    const validPort = Number.isInteger(port) && (port === basePort || (port >= MIN_VNC_PORT && port <= MAX_VNC_PORT));
    if (!validPort || seen.has(port)) continue;
    if (!finiteIn(raw.x, -32768, 32768) || !finiteIn(raw.y, -32768, 32768)) continue;
    if (!finiteIn(raw.width, 64, 16384) || !finiteIn(raw.height, 64, 16384)) continue;
    const scale = raw.scale == null ? 1 : raw.scale;
    if (!finiteIn(scale, 0.25, 8)) continue;
    const rotation = raw.rotation == null ? 0 : raw.rotation;
    if (!Number.isInteger(rotation) || !ROTATIONS.has(rotation)) continue;
    const name = String(raw.name ?? '').replace(/[\x00-\x1f\x7f]/g, '').trim().slice(0, 32) || `Screen ${screens.length + 1}`;
    const screen = {
      name, port,
      x: Math.round(raw.x), y: Math.round(raw.y),
      width: Math.round(raw.width), height: Math.round(raw.height),
      scale: Math.round(scale * 1000) / 1000,
      rotation,
    };
    if (raw.flipped === true) screen.flipped = true;
    if (finiteIn(raw.physicalWidth, 64, 16384) && finiteIn(raw.physicalHeight, 64, 16384)) {
      screen.physicalWidth = Math.round(raw.physicalWidth);
      screen.physicalHeight = Math.round(raw.physicalHeight);
    }
    seen.add(port);
    screens.push(screen);
    if (screens.length >= MAX_SCREENS) break;
  }
  if (screens.length < 2 || !seen.has(basePort)) return null;
  screens.sort((a, b) => (a.port === basePort ? -1 : b.port === basePort ? 1 : a.port - b.port));
  return screens;
}

// Read a pod's optional multi-screen layout from port 5909. Single-screen pods do not listen there.
// Returns { kind: 'ok', data } | { kind: 'refused' } | { kind: 'timeout' }.
export function fetchPodScreens(host, { port = SCREENS_PORT, timeout = SCREENS_TIMEOUT_MS } = {}) {
  return new Promise(resolve => {
    let done = false;
    let timer = null;
    const finish = value => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      resolve(value);
    };
    const req = http.get({ host, port, path: '/screens.json', timeout }, res => {
      if (res.statusCode !== 200) { req.destroy(); return finish({ kind: 'refused' }); }
      const parts = [];
      let size = 0;
      res.on('data', part => {
        size += part.length;
        if (size > MAX_SCREENS_BYTES) { req.destroy(); finish({ kind: 'refused' }); return; }
        parts.push(part);
      });
      res.on('error', () => finish({ kind: 'timeout' }));
      res.on('end', () => {
        if (done) return;
        try { finish({ kind: 'ok', data: JSON.parse(Buffer.concat(parts).toString('utf8')) }); }
        catch { finish({ kind: 'refused' }); }
      });
    });
    timer = setTimeout(() => { req.destroy(); finish({ kind: 'timeout' }); }, timeout);
    req.on('timeout', () => { req.destroy(); finish({ kind: 'timeout' }); });
    req.on('error', err => finish({ kind: err?.code === 'ECONNREFUSED' ? 'refused' : 'timeout' }));
  });
}

// Every running pod with a container port named vnc, vnc-1, vnc-2 ... is a machine on the wall.
// Several such ports, or a validated layout from port 5909, are the screens of one machine.
export function podMachines(pods, screensByUid = new Map()) {
  const found = [];
  for (const pod of pods) {
    const { uid, name, namespace, annotations, deletionTimestamp } = pod.metadata;
    if (pod.status.phase !== 'Running' || !pod.status.podIP || deletionTimestamp) continue;
    const ports = [...(pod.spec.initContainers ?? []), ...pod.spec.containers]
      .flatMap(c => c.ports ?? [])
      .filter(p => /^vnc(-?\d+)?$/.test(p.name ?? '') && (p.protocol ?? 'TCP') === 'TCP')
      .sort((a, b) => a.containerPort - b.containerPort);
    if (!ports.length) continue;
    const title = String(annotations?.['lab.put.gd/name'] || name).slice(0, 80);
    const detail = `${namespace}/${name} · on ${pod.spec.nodeName}`;
    const dynamic = ports.length === 1 ? parseScreens(screensByUid.get(uid), ports[0].containerPort) : null;
    if (dynamic) {
      for (const [head, { port, ...screen }] of dynamic.entries()) {
        found.push({
          id: createHash('sha256').update(`pod:${uid}:${port}`).digest('hex').slice(0, 20),
          name: title, type: 'container', detail,
          group: uid, head, screen,
          endpoint: { host: pod.status.podIP, port },
        });
      }
      continue;
    }
    for (const [head, port] of ports.entries()) {
      found.push({
        id: createHash('sha256').update(`pod:${uid}:${port.containerPort}`).digest('hex').slice(0, 20),
        name: title, type: 'container', detail,
        group: ports.length > 1 ? uid : null, head: ports.length > 1 ? head : null,
        endpoint: { host: pod.status.podIP, port: port.containerPort },
      });
    }
  }
  return found;
}

export class Cluster {
  nodes = [];
  pods = [];
  events = [];
  usage = new Map(); // pod uid -> cpu and memory in use
  stats = new Map(); // node name -> latest sample and history
  restarts = new Map(); // podUid/container -> recent restart timestamps
  screens = new Map(); // pod uid -> validated screen array from port 5909
  screenMisses = new Map(); // pod uid -> consecutive transient poll failures
  registryVolume = null;
  ok = false;
  lastOk = null;
  _status = null;

  constructor({ history = null, fetchScreens = fetchPodScreens } = {}) {
    this.history = history;
    this.fetchScreens = fetchScreens;
  }

  start() {
    const every = (time, work) => {
      const run = () => work.call(this).catch(error => console.error(error.message)).finally(() => setTimeout(run, time));
      run();
    };
    every(3000, this.readObjects);
    every(SCREENS_POLL_MS, this.readScreens);
    every(5000, this.readUsage);
    every(10000, this.readEvents);
    if (this.history) this.watchRuns();
  }

  async watchRuns() {
    // Watching `runs` pods catches short-lived test pods even if `./lab test` deletes the job right after it ends.
    const host = process.env.KUBERNETES_SERVICE_HOST;
    const port = process.env.KUBERNETES_SERVICE_PORT || 443;
    try {
      const [ca, token] = await Promise.all([readFile(`${account}/ca.crt`), readFile(`${account}/token`, 'utf8')]);
      const status = await new Promise((resolve, reject) => {
        const req = https.get({
          host, port, path: '/api/v1/namespaces/runs/pods?watch=1&timeoutSeconds=300',
          ca, headers: { Authorization: `Bearer ${token}` },
        }, res => {
          if (res.statusCode !== 200) {
            res.resume();
            return resolve(res.statusCode);
          }
          const lines = readline.createInterface({ input: res });
          lines.on('line', line => {
            if (!line) return;
            try {
              const ev = JSON.parse(line);
              if (ev?.object?.metadata?.uid) this.history.recordPods([ev.object]);
            } catch {}
          });
          res.on('end', () => resolve(200));
          res.on('error', reject);
        });
        req.on('error', reject);
      });
      if (status === 403) {
        console.error('runs pod watch forbidden; falling back to fast polling');
        const poll = () => api('/api/v1/namespaces/runs/pods')
          .then(list => this.history.recordPods(list.items ?? []))
          .catch(() => {})
          .finally(() => setTimeout(poll, 500));
        poll();
        return;
      }
      setTimeout(() => this.watchRuns(), status === 200 ? 1000 : 5000);
    } catch (error) {
      console.error(`runs watch: ${error.message}`);
      setTimeout(() => this.watchRuns(), 5000);
    }
  }

  async readObjects() {
    try {
      const [nodes, pods] = await Promise.all([api('/api/v1/nodes'), api('/api/v1/pods')]);
      const now = Date.now() / 1000;
      this.nodes = nodes.items;
      this.pods = pods.items;
      const alive = new Set(this.pods.filter(p => p.status.phase === 'Running' && p.status.podIP && !p.metadata.deletionTimestamp).map(p => p.metadata.uid));
      for (const uid of this.screens.keys()) if (!alive.has(uid)) this.screens.delete(uid);
      for (const uid of this.screenMisses.keys()) if (!alive.has(uid)) this.screenMisses.delete(uid);
      this.ok = true;
      this.lastOk = now;
      this.history?.recordPods(this.pods, now);
      trackRestarts(this.pods, this.restarts, now);
      this.recomputeStatus(now);
    } catch (error) {
      this.ok = false; // keep the last answer: the desktops don't depend on the API server
      this.recomputeStatus();
      throw error;
    }
  }

  async readEvents() {
    this.events = (await api('/api/v1/events?fieldSelector=type%3DWarning&limit=500')).items;
  }

  async readUsage() {
    const names = new Set(this.nodes.map(node => node.metadata.name));
    for (const name of this.stats.keys()) if (!names.has(name)) this.stats.delete(name);
    const usage = new Map();
    let registryVolume = null;
    await Promise.all(this.nodes.map(async node => {
      const name = node.metadata.name;
      const ip = node.status.addresses.find(a => a.type === 'InternalIP')?.address;
      if (!this.stats.has(name)) this.stats.set(name, { state: 'connecting', last: null, data: null, history: [] });
      const entry = this.stats.get(name);
      try {
        const summary = await get(ip, 10250, '/stats/summary');
        for (const pod of summary.pods ?? []) {
          usage.set(pod.podRef.uid, { cpu: pod.cpu?.usageNanoCores / 1e9 || 0, memory: pod.memory?.workingSetBytes ?? 0 });
          if (pod.podRef?.namespace === 'registry') {
            const vol = (pod.volume ?? []).find(v => (v.pvcRef?.namespace === 'registry' && v.pvcRef?.name === 'images') || v.name === 'images');
            if (vol?.availableBytes != null && vol?.capacityBytes != null) {
              registryVolume = { availableBytes: vol.availableBytes, capacityBytes: vol.capacityBytes, node: name };
            }
          }
        }
        entry.data = nodeSample(node, summary.node, (summary.pods ?? []).reduce((n, pod) => n + pod.containers.length, 0));
        entry.last = Date.now() / 1000;
        entry.state = 'live';
        const { ts, cpu, memory } = entry.data;
        if (entry.history.at(-1)?.[0] !== ts) entry.history.push([ts, cpu.percent, Math.round(1000 * memory.used / memory.total) / 10]);
        while (entry.history.length && entry.history[0][0] < ts - HISTORY) entry.history.shift();
      } catch (error) {
        entry.state = 'unreachable';
        console.error(`${name}: ${error.message}`);
      }
    }));
    this.usage = usage;
    if (registryVolume) this.registryVolume = registryVolume;
    this.recomputeStatus();
  }

  recomputeStatus(now = Date.now() / 1000) {
    this._status = clusterStatus({
      nodes: this.nodes, pods: this.pods, stats: this.stats, restarts: this.restarts,
      ok: this.ok, lastOk: this.lastOk, now,
      failedTestsLastHour: this.history?.failedSince(now - 3600) ?? 0,
    });
  }

  status(now = Date.now() / 1000) {
    if (!this._status || !this.ok || this.lastOk == null || now - this.lastOk > 30) {
      return clusterStatus({
        nodes: this.nodes, pods: this.pods, stats: this.stats, restarts: this.restarts,
        ok: this.ok, lastOk: this.lastOk, now,
      failedTestsLastHour: this.history?.failedSince(now - 3600) ?? 0,
      });
    }
    return this._status;
  }

  async readScreens() {
    const candidates = [];
    for (const pod of this.pods) {
      const { uid, deletionTimestamp } = pod.metadata;
      if (pod.status.phase !== 'Running' || !pod.status.podIP || deletionTimestamp) continue;
      const ports = [...(pod.spec.initContainers ?? []), ...pod.spec.containers]
        .flatMap(c => c.ports ?? [])
        .filter(p => /^vnc(-?\d+)?$/.test(p.name ?? '') && (p.protocol ?? 'TCP') === 'TCP');
      if (ports.length === 1) candidates.push([uid, pod.status.podIP, ports[0].containerPort]);
    }
    const next = new Map();
    const nextMisses = new Map();
    await Promise.all(candidates.map(async ([uid, host, basePort]) => {
      const reply = await this.fetchScreens(host);
      if (reply && typeof reply === 'object' && 'kind' in reply) {
        if (reply.kind === 'ok') {
          const screens = parseScreens(reply.data, basePort);
          if (screens) next.set(uid, screens);
        } else if (reply.kind === 'timeout' && this.screens.has(uid)) {
          const misses = (this.screenMisses.get(uid) ?? 0) + 1;
          if (misses <= 2) {
            next.set(uid, this.screens.get(uid));
            nextMisses.set(uid, misses);
          }
        }
        return;
      }
      const screens = parseScreens(reply, basePort);
      if (screens) next.set(uid, screens);
    }));
    this.screens = next;
    this.screenMisses = nextMisses;
  }

  machines() { return podMachines(this.pods, this.screens); }

  hosts() {
    return [...this.stats].map(([label, { history, ...entry }]) => ({
      id: `node/${label}`, label, kind: 'node', ...entry,
      address: this.nodes.find(n => n.metadata.name === label)?.status.addresses.find(a => a.type === 'InternalIP')?.address,
      history: { t: history.map(h => h[0]), cpu: history.map(h => h[1]), mem: history.map(h => h[2]) },
    }));
  }

  overview() {
    const active = this.pods.filter(pod => !['Succeeded', 'Failed'].includes(pod.status.phase));
    return {
      now: Date.now() / 1000, ok: this.ok,
      nodes: this.nodes.map(node => {
        const { name, labels, creationTimestamp } = node.metadata, sample = this.stats.get(name)?.data;
        const mine = active.filter(pod => pod.spec.nodeName === name);
        const asked = kind => mine.reduce((sum, pod) => sum + pod.spec.containers.reduce((n, c) => n + amount(c.resources?.requests?.[kind]), 0), 0);
        const condition = type => node.status.conditions.find(c => c.type === type)?.status;
        return {
          name, created: seconds(creationTimestamp),
          server: 'node-role.kubernetes.io/control-plane' in labels,
          ready: condition('Ready') === 'True', closed: Boolean(node.spec.unschedulable),
          pressure: ['MemoryPressure', 'DiskPressure', 'PIDPressure'].filter(type => condition(type) === 'True'),
          ip: node.status.addresses.find(a => a.type === 'InternalIP')?.address,
          version: node.status.nodeInfo.kubeletVersion, os: node.status.nodeInfo.osImage, kernel: node.status.nodeInfo.kernelVersion,
          cpu: { used: sample?.cpu.cores ?? null, asked: asked('cpu'), total: amount(node.status.allocatable.cpu) },
          memory: { used: sample?.memory.used ?? null, asked: asked('memory'), total: amount(node.status.allocatable.memory) },
          pods: { used: mine.length, total: amount(node.status.allocatable.pods) },
        };
      }),
      pods: this.pods.map(pod => {
        const states = pod.status.containerStatuses ?? [];
        return {
          id: pod.metadata.uid, name: pod.metadata.name, namespace: pod.metadata.namespace, node: pod.spec.nodeName ?? null,
          owner: pod.metadata.ownerReferences?.[0]?.kind ?? null, status: podStatus(pod), phase: pod.status.phase,
          ready: states.filter(c => c.ready).length, containers: pod.spec.containers.map(c => ({ name: c.name, image: c.image })),
          restarts: states.reduce((n, c) => n + c.restartCount, 0), created: seconds(pod.metadata.creationTimestamp),
          ip: pod.status.podIP ?? null, ...(pod.status.phase === 'Running' ? this.usage.get(pod.metadata.uid) : null),
        };
      }),
      events: this.events.map(event => ({
        time: seconds(event.series?.lastObservedTime || event.lastTimestamp || event.eventTime || event.metadata.creationTimestamp),
        count: event.series?.count ?? event.count ?? 1, reason: event.reason, message: event.message,
        object: `${event.involvedObject.kind} ${event.involvedObject.name}`, namespace: event.involvedObject.namespace ?? null,
      })).sort((a, b) => b.time - a.time).slice(0, 30),
    };
  }
}

// The kubelet's numbers in the shape collector.py uses, so one page can draw both.
function nodeSample(node, stats, containers) {
  const cores = amount(node.status.capacity.cpu), used = (stats.cpu?.usageNanoCores ?? 0) / 1e9;
  const memory = stats.memory ?? {}, total = amount(node.status.capacity.memory), swap = stats.swap ?? {};
  return {
    ts: seconds(stats.cpu?.time) ?? Date.now() / 1000, hostname: node.metadata.name,
    os: node.status.nodeInfo.osImage, kernel: node.status.nodeInfo.kernelVersion, cores, containers,
    uptime: Date.now() / 1000 - seconds(stats.startTime),
    cpu: { percent: Math.round(1000 * used / cores) / 10, cores: used, iowait: null },
    memory: { total, used: memory.workingSetBytes ?? 0, cached: Math.max(0, (memory.usageBytes ?? 0) - (memory.workingSetBytes ?? 0)) },
    swap: { total: (swap.swapAvailableBytes ?? 0) + (swap.swapUsageBytes ?? 0), used: swap.swapUsageBytes ?? 0 },
    disks: stats.fs?.capacityBytes ? [{ mount: '/var', fstype: 'system disk', total: stats.fs.capacityBytes, used: stats.fs.usedBytes, available: stats.fs.availableBytes }] : [],
  };
}
