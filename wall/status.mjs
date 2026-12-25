// Computes a one-line cluster summary for the Desktops page from data cluster.mjs already holds.

const STALE_SECONDS = 30;
const RESTART_WINDOW = 900; // 15 minutes
const RESTART_LIMIT = 3;
const UNREADY_GRACE = 120; // 2 minutes
const WAIT_GRACE = 300; // 5 minutes
const DISK_WARN = 85;
const DISK_CRIT = 92; // matches Health page CRIT
const PULL_ERRORS = new Set(['ImagePullBackOff', 'ErrImagePull', 'InvalidImageName']);
const CORE_NAMESPACES = new Set(['desktops', 'wall', 'registry']);

const seconds = time => time ? Date.parse(time) / 1000 : null;
const isFinished = pod => pod.status?.phase === 'Succeeded' || pod.status?.phase === 'Failed';
const isActive = pod => !isFinished(pod) && !pod.metadata?.deletionTimestamp;

function podLabel(pod) {
  const app = pod.metadata?.labels?.app;
  if (pod.metadata?.namespace === 'wall' && app === 'wall') return 'the wall';
  if (pod.metadata?.namespace === 'registry' && app === 'registry') return 'the registry';
  if (pod.metadata?.namespace === 'desktops' && app) return app;
  return pod.metadata?.name ?? 'a pod';
}

function waitSubject(pod) {
  const kind = pod.metadata?.labels?.['lab.put.gd/run'];
  if (kind === 'build') return 'a build';
  if (kind === 'desktop' && pod.metadata?.namespace === 'runs') return 'a test';
  return podLabel(pod);
}

function waitDuration(secs) {
  const mins = Math.max(1, Math.floor(secs / 60));
  if (mins < 60) return `${mins} ${mins === 1 ? 'minute' : 'minutes'}`;
  const hours = Math.floor(mins / 60), rem = mins % 60;
  return rem ? `${hours}h ${rem}m` : `${hours}h`;
}

function hasVncPort(pod) {
  return [...(pod.spec?.initContainers ?? []), ...(pod.spec?.containers ?? [])]
    .flatMap(c => c.ports ?? [])
    .some(p => /^vnc(-?\d+)?$/.test(p.name ?? '') && (p.protocol ?? 'TCP') === 'TCP');
}

function isPodReady(pod) {
  if (pod.status?.phase !== 'Running') return false;
  const cond = (pod.status?.conditions ?? []).find(c => c.type === 'Ready');
  if (cond) return cond.status === 'True';
  const statuses = pod.status?.containerStatuses ?? [];
  return statuses.length > 0 && statuses.every(c => c.ready);
}

function podFinishedAt(pod) {
  const times = (pod.status?.containerStatuses ?? [])
    .map(c => seconds(c.state?.terminated?.finishedAt))
    .filter(t => t != null);
  return times.length ? Math.max(...times) : seconds(pod.metadata?.creationTimestamp);
}

// Tracks container restart increments within a sliding 15-minute window so old restarts never cry wolf.
export function trackRestarts(pods, state, now) {
  const alive = new Set();
  for (const pod of pods) {
    const uid = pod.metadata?.uid;
    if (!uid) continue;
    const created = seconds(pod.metadata?.creationTimestamp);
    const statuses = [...(pod.status?.initContainerStatuses ?? []), ...(pod.status?.containerStatuses ?? [])];
    for (const cs of statuses) {
      const key = `${uid}/${cs.name ?? ''}`;
      alive.add(key);
      const count = cs.restartCount ?? 0;
      let entry = state.get(key);
      if (!entry) {
        entry = { count, events: [] };
        state.set(key, entry);
        // On first sight (after wall startup), only count restarts we know happened in the last 15 minutes.
        const finished = seconds(cs.lastState?.terminated?.finishedAt);
        const crashLoop = cs.state?.waiting?.reason === 'CrashLoopBackOff';
        if (count >= RESTART_LIMIT && created != null && now - created <= RESTART_WINDOW) {
          const ts = finished ?? now;
          for (let i = 0; i < count; i++) entry.events.push(ts);
        } else if (count >= RESTART_LIMIT && crashLoop && finished != null && now - finished <= RESTART_WINDOW) {
          for (let i = 0; i < RESTART_LIMIT; i++) entry.events.push(finished);
        }
      } else if (count > entry.count) {
        const delta = count - entry.count;
        for (let i = 0; i < delta; i++) entry.events.push(now);
        entry.count = count;
      } else if (count < entry.count) {
        entry.count = count;
      }
      entry.events = entry.events.filter(t => now - t <= RESTART_WINDOW);
    }
  }
  for (const key of state.keys()) {
    if (!alive.has(key)) state.delete(key);
  }
  return state;
}

export function clusterStatus({ nodes = [], pods = [], stats = new Map(), restarts = new Map(), ok = false, lastOk = null, now = Date.now() / 1000 }) {
  const stale = !ok || lastOk == null || now - lastOk > STALE_SECONDS;
  if (stale) {
    return {
      ok: false, stale: true, state: 'unreachable', now, lastOk,
      age: lastOk == null ? null : Math.max(0, Math.round(now - lastOk)),
      problems: [], moreProblems: 0, counts: null, workers: [], failedTestsLastHour: 0,
    };
  }

  const allProblems = [];
  const reportedDisk = new Set();

  for (const node of nodes) {
    const name = node.metadata?.name ?? 'node';
    const cond = type => (node.status?.conditions ?? []).find(c => c.type === type)?.status === 'True';
    if (!cond('Ready')) {
      allProblems.push({ rank: 10, severity: 'bad', text: `${name} is not ready`, href: '/cluster' });
    }
    const disk = stats.get(name)?.data?.disks?.[0];
    if (disk?.total > 0) {
      const pct = 100 * disk.used / disk.total;
      if (pct >= DISK_CRIT) {
        reportedDisk.add(name);
        allProblems.push({ rank: 15, severity: 'bad', text: `${name}'s disk is ${Math.round(pct)}% full`, href: '/health' });
      } else if (pct > DISK_WARN) {
        reportedDisk.add(name);
        allProblems.push({ rank: 50, severity: 'warn', text: `${name}'s disk is ${Math.round(pct)}% full`, href: '/health' });
      }
    }
    if (cond('MemoryPressure')) {
      allProblems.push({ rank: 20, severity: 'bad', text: `${name} is under memory pressure`, href: '/health' });
    }
    if (cond('DiskPressure') && !reportedDisk.has(name)) {
      allProblems.push({ rank: 20, severity: 'bad', text: `${name} is under disk pressure`, href: '/health' });
    }
    if (cond('PIDPressure')) {
      allProblems.push({ rank: 20, severity: 'bad', text: `${name} is under process pressure`, href: '/cluster' });
    }
  }

  const reportedPods = new Set();
  for (const pod of pods) {
    if (!isActive(pod)) continue;
    const uid = pod.metadata?.uid ?? pod.metadata?.name;
    const statuses = [...(pod.status?.initContainerStatuses ?? []), ...(pod.status?.containerStatuses ?? [])];

    if (statuses.some(cs => PULL_ERRORS.has(cs.state?.waiting?.reason))) {
      reportedPods.add(uid);
      allProblems.push({ rank: 30, severity: 'bad', text: `${podLabel(pod)} can't pull its image`, href: '/cluster' });
      continue;
    }

    const recentRestarts = statuses.reduce((max, cs) => {
      const entry = restarts.get(`${pod.metadata?.uid}/${cs.name ?? ''}`);
      const n = entry ? entry.events.filter(t => now - t <= RESTART_WINDOW).length : 0;
      return Math.max(max, n);
    }, 0);
    if (recentRestarts >= RESTART_LIMIT) {
      reportedPods.add(uid);
      allProblems.push({ rank: 35, severity: 'bad', text: `${podLabel(pod)} keeps restarting`, href: '/cluster' });
      continue;
    }

    if (CORE_NAMESPACES.has(pod.metadata?.namespace) && !isPodReady(pod)) {
      const readyCond = (pod.status?.conditions ?? []).find(c => c.type === 'Ready');
      const since = (readyCond && readyCond.status !== 'True' ? seconds(readyCond.lastTransitionTime) : null)
        ?? seconds(pod.metadata?.creationTimestamp);
      if (since != null && now - since > UNREADY_GRACE) {
        reportedPods.add(uid);
        const rank = pod.metadata.namespace === 'desktops' ? 45 : 40;
        allProblems.push({ rank, severity: 'bad', text: `${podLabel(pod)} is not ready`, href: '/cluster' });
        continue;
      }
    }

    if (pod.status?.phase === 'Pending') {
      const sched = (pod.status?.conditions ?? []).find(c => c.type === 'PodScheduled');
      const unscheduled = !pod.spec?.nodeName || sched?.status === 'False';
      if (unscheduled) {
        const since = (sched?.status === 'False' ? seconds(sched.lastTransitionTime) : null)
          ?? seconds(pod.metadata?.creationTimestamp);
        if (since != null && now - since > WAIT_GRACE) {
          reportedPods.add(uid);
          allProblems.push({
            rank: 60, severity: 'warn',
            text: `${waitSubject(pod)} has been waiting for a place for ${waitDuration(now - since)}`,
            href: '/cluster',
          });
        }
      }
    }
  }

  allProblems.sort((a, b) => a.rank - b.rank || a.text.localeCompare(b.text));
  const problems = allProblems.slice(0, 3).map(({ severity, text, href }) => ({ severity, text, href }));
  const moreProblems = Math.max(0, allProblems.length - 3);
  const state = !allProblems.length ? 'good' : allProblems.some(p => p.severity === 'bad') ? 'bad' : 'warn';

  const readyNodes = nodes.filter(n => (n.status?.conditions ?? []).some(c => c.type === 'Ready' && c.status === 'True')).length;
  const activeDesktops = pods.filter(p => p.metadata?.namespace === 'desktops' && isActive(p));
  const readyDesktops = activeDesktops.filter(isPodReady).length;
  const desktopsRunning = pods.filter(p => p.status?.phase === 'Running' && !p.metadata?.deletionTimestamp && hasVncPort(p)).length;

  const runPods = pods.filter(p => p.metadata?.namespace === 'runs');
  const activeTests = runPods.filter(p => p.metadata?.labels?.['lab.put.gd/run'] === 'desktop' && isActive(p));
  const activeBuilds = runPods.filter(p => p.metadata?.labels?.['lab.put.gd/run'] === 'build' && isActive(p));
  const failedTestsLastHour = runPods.filter(p => {
    if (p.metadata?.labels?.['lab.put.gd/run'] !== 'desktop' || p.status?.phase !== 'Failed') return false;
    const finished = podFinishedAt(p);
    return finished != null && now - finished <= 3600;
  }).length;

  const workers = nodes
    .filter(n => !('node-role.kubernetes.io/control-plane' in (n.metadata?.labels ?? {})))
    .map(n => {
      const name = n.metadata.name;
      const sample = stats.get(name)?.data;
      const mem = sample?.memory?.total ? Math.round(100 * sample.memory.used / sample.memory.total) : null;
      return { name, cpu: sample?.cpu?.percent != null ? Math.round(sample.cpu.percent) : null, memory: mem };
    })
    .sort((a, b) => a.name.localeCompare(b.name));

  return {
    ok: true, stale: false, state, now, lastOk, age: Math.max(0, Math.round(now - lastOk)),
    problems, moreProblems,
    counts: {
      machines: { ready: readyNodes, total: nodes.length },
      desktops: { ready: readyDesktops, total: activeDesktops.length },
      desktopsRunning,
      tests: {
        running: activeTests.filter(p => p.status?.phase === 'Running').length,
        waiting: activeTests.filter(p => p.status?.phase === 'Pending').length,
      },
      builds: {
        running: activeBuilds.filter(p => p.status?.phase === 'Running').length,
        waiting: activeBuilds.filter(p => p.status?.phase === 'Pending').length,
      },
    },
    workers,
    failedTestsLastHour,
  };
}
