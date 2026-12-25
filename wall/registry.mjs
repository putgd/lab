// Reads the lab's Zot registry anonymously, caches briefly, and joins tags with live cluster pods and run history.
import { parseLocalRef, splitRef } from './history.mjs';

const PAGE_LIMIT = 500;
const MAX_PAGES = 20;
const THIRTY_DAYS = 30 * 86400;

const REPOS_QUERY = `query($limit: Int!, $offset: Int!) {
  RepoListWithNewestImage(requestedPage: { limit: $limit, offset: $offset }) {
    Page { TotalCount ItemCount }
    Results { Name Size LastUpdated DownloadCount }
  }
}`;

const IMAGES_QUERY = `query($repo: String!, $limit: Int!, $offset: Int!) {
  ImageList(repo: $repo, requestedPage: { limit: $limit, offset: $offset }) {
    Page { TotalCount ItemCount }
    Results {
      RepoName Tag Digest Size DownloadCount LastPullTimestamp PushTimestamp TaggedTimestamp LastUpdated
      Manifests { Digest Size Layers { Digest Size } }
    }
  }
}`;

const seconds = time => {
  if (!time || typeof time !== 'string' || time.startsWith('0001-01-01')) return null;
  const ms = Date.parse(time);
  return Number.isFinite(ms) ? ms / 1000 : null;
};

const byteInt = value => {
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? n : 0;
};

const emptyRuns = () => ({
  h24: { total: 0, passed: 0, failed: 0 },
  d7: { total: 0, passed: 0, failed: 0 },
  d30: { total: 0, passed: 0, failed: 0 },
  lastRun: null,
});

// Finds every active pod currently running or building a tag from the lab registry.
export function activeUsage(pods = []) {
  const byTag = new Map();
  const add = (ref, kind, label) => {
    if (!ref) return;
    let map = byTag.get(ref);
    if (!map) { map = new Map(); byTag.set(ref, map); }
    const key = `${kind}:${label}`;
    const entry = map.get(key) ?? { kind, label, count: 0 };
    entry.count++;
    map.set(key, entry);
  };

  for (const pod of pods) {
    if (['Succeeded', 'Failed'].includes(pod.status?.phase) || pod.metadata?.deletionTimestamp) continue;
    const ns = pod.metadata?.namespace;
    const runKind = pod.metadata?.labels?.['lab.put.gd/run'];
    const app = pod.metadata?.labels?.app;

    let kind = 'pod', label = `${ns}/${pod.metadata?.name}`;
    if (ns === 'desktops') { kind = 'always-on'; label = app || pod.metadata?.name; }
    else if (ns === 'wall') { kind = 'wall'; label = app === 'wall' ? 'wall' : pod.metadata?.name; }
    else if (ns === 'runs' && runKind === 'desktop') { kind = 'test'; label = 'test'; }
    else if (ns === 'runs' && runKind === 'build') { kind = 'build'; label = 'build'; }

    const seenInPod = new Set();
    const mark = ref => {
      if (!ref || seenInPod.has(ref)) return;
      seenInPod.add(ref);
      add(ref, kind, label);
    };

    for (const c of [...(pod.spec?.initContainers ?? []), ...(pod.spec?.containers ?? [])]) {
      mark(parseLocalRef(c.image)?.ref);
      if (kind === 'build') {
        const tagEnv = (c.env ?? []).find(e => e.name === 'TAG')?.value;
        mark(splitRef(tagEnv)?.ref);
      }
    }
    for (const v of pod.spec?.volumes ?? []) {
      if (v.image?.reference) mark(parseLocalRef(v.image.reference)?.ref);
    }
  }

  const out = new Map();
  for (const [ref, map] of byTag) out.set(ref, [...map.values()]);
  return out;
}

// Maps each image:tag referenced by lab.json's desktops to the desktop names using it.
export function labDesktopTags(desktops = {}) {
  const byTag = new Map();
  for (const [name, entry] of Object.entries(desktops ?? {})) {
    const parsed = splitRef(entry?.image);
    if (!parsed) continue;
    if (!byTag.has(parsed.ref)) byTag.set(parsed.ref, []);
    byTag.get(parsed.ref).push(name);
  }
  return byTag;
}

// Combines raw Zot repo/tag responses with cluster pods, lab.json and run history into the API payload.
export function buildImagesOverview({ repos, publicUrl, pods = [], labDesktops = {}, historyStats, volume = null, now = Date.now() / 1000 }) {
  const base = publicUrl.replace(/\/$/, '');
  const running = activeUsage(pods);
  const configured = labDesktopTags(labDesktops);
  const hist = historyStats ?? { start: Math.round(now), days: 0, covers30Days: false, runs24h: 0, runs7d: 0, runs30d: 0, byTag: new Map() };

  const globalLayers = new Map();
  let sumRepoDisk = 0, sumRepoUniqueLayers = 0, tagCount = 0;
  const runningTags = new Set();

  const items = repos.map(repo => {
    const name = String(repo.Name ?? '');
    const repoDisk = byteInt(repo.Size);
    sumRepoDisk += repoDisk;
    const repoLayers = new Map();
    const rawTags = repo.Images ?? [];
    const dev = name.startsWith('dev/');

    const tags = rawTags.map(img => {
      const tag = String(img.Tag ?? '');
      const ref = `${name}:${tag}`;
      const pushedAt = seconds(img.PushTimestamp) ?? seconds(img.TaggedTimestamp) ?? seconds(img.LastUpdated);
      const lastPulledAt = seconds(img.LastPullTimestamp);
      const sizeBytes = byteInt(img.Size);
      const downloads = Number(img.DownloadCount) || 0;
      for (const m of img.Manifests ?? []) {
        for (const l of m.Layers ?? []) {
          if (l.Digest) {
            const sz = byteInt(l.Size);
            repoLayers.set(l.Digest, sz);
            globalLayers.set(l.Digest, sz);
          }
        }
      }
      const whereNow = running.get(ref) ?? [];
      if (whereNow.length) runningTags.add(ref);
      const labJson = configured.get(ref) ?? [];
      const runs = hist.byTag.get(ref) ?? emptyRuns();
      const unused = !dev
        && hist.covers30Days
        && pushedAt != null && (now - pushedAt >= THIRTY_DAYS)
        && whereNow.length === 0
        && labJson.length === 0
        && runs.d30.total === 0;

      return {
        tag, digest: img.Digest ?? null, sizeBytes, pushedAt, downloads, lastPulledAt,
        url: `${base}/image/${encodeURIComponent(name)}/tag/${encodeURIComponent(tag)}`,
        whereNow, labJson, runs, unused,
      };
    }).sort((a, b) => (b.pushedAt ?? 0) - (a.pushedAt ?? 0) || a.tag.localeCompare(b.tag));

    tagCount += tags.length;
    for (const sz of repoLayers.values()) sumRepoUniqueLayers += sz;

    const latestPush = tags[0]?.pushedAt ?? seconds(repo.LastUpdated);
    const repoRuns = { h24: { total: 0, passed: 0, failed: 0 }, d7: { total: 0, passed: 0, failed: 0 }, d30: { total: 0, passed: 0, failed: 0 }, lastRun: null };
    for (const t of tags) {
      for (const w of ['h24', 'd7', 'd30']) {
        repoRuns[w].total += t.runs[w].total;
        repoRuns[w].passed += t.runs[w].passed;
        repoRuns[w].failed += t.runs[w].failed;
      }
      if (t.runs.lastRun && (!repoRuns.lastRun || t.runs.lastRun.at > repoRuns.lastRun.at)) {
        repoRuns.lastRun = t.runs.lastRun;
      }
    }

    const activeKinds = {};
    for (const t of tags) {
      for (const w of t.whereNow) activeKinds[w.kind] = (activeKinds[w.kind] ?? 0) + w.count;
    }

    return {
      name,
      url: `${base}/image/${encodeURIComponent(name)}`,
      diskBytes: repoDisk,
      downloads: Number(repo.DownloadCount) || 0,
      lastUpdated: latestPush,
      retention: dev ? '7d' : 'keep',
      tagCount: tags.length,
      activeKinds,
      labJsonCount: tags.filter(t => t.labJson.length > 0).length,
      unusedCount: tags.filter(t => t.unused).length,
      runs: repoRuns,
      tags,
    };
  }).sort((a, b) => (b.lastUpdated ?? 0) - (a.lastUpdated ?? 0) || a.name.localeCompare(b.name));

  let globalLayerSum = 0;
  for (const sz of globalLayers.values()) globalLayerSum += sz;
  // Cross-repo shared layers (for example the Fedora base shared by gnome and kde) are stored once on disk by Zot.
  const crossRepoShared = Math.max(0, sumRepoUniqueLayers - globalLayerSum);
  const totalDiskBytes = Math.max(0, sumRepoDisk - crossRepoShared);

  return {
    ok: true, now,
    registryUrl: base,
    totals: {
      repos: items.length,
      tags: tagCount,
      diskBytes: totalDiskBytes,
      repoSumBytes: sumRepoDisk,
      runningTags: runningTags.size,
      volume,
    },
    history: {
      start: hist.start,
      days: hist.days,
      covers30Days: hist.covers30Days,
      runs24h: hist.runs24h,
      runs7d: hist.runs7d,
      runs30d: hist.runs30d,
    },
    repos: items,
  };
}

export class Registry {
  cache = null; // { at, ok, repos, error }
  pending = null;

  constructor({ url, publicUrl, cluster, history, labDesktops = {}, cacheMs = 30000, errorCacheMs = 5000, timeoutMs = 5000, fetchImpl = fetch }) {
    Object.assign(this, { url: url.replace(/\/$/, ''), publicUrl, cluster, history, labDesktops, cacheMs, errorCacheMs, timeoutMs, fetchImpl });
  }

  async query(query, variables = {}) {
    const response = await this.fetchImpl(`${this.url}/v2/_zot/ext/search`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, variables }),
      signal: AbortSignal.timeout(this.timeoutMs),
    });
    if (!response.ok) throw Error(`Registry returned HTTP ${response.status}`);
    const body = await response.json();
    if (body.errors?.length) throw Error(body.errors[0].message || 'Registry query failed');
    return body.data;
  }

  async fetchAllRepos() {
    const repos = [];
    for (let page = 0; page < MAX_PAGES; page++) {
      const data = await this.query(REPOS_QUERY, { limit: PAGE_LIMIT, offset: page * PAGE_LIMIT });
      const block = data?.RepoListWithNewestImage;
      const items = block?.Results ?? [];
      repos.push(...items);
      const total = block?.Page?.TotalCount ?? items.length;
      if (repos.length >= total || items.length === 0) break;
    }

    await Promise.all(repos.map(async repo => {
      const images = [];
      for (let page = 0; page < MAX_PAGES; page++) {
        const data = await this.query(IMAGES_QUERY, { repo: repo.Name, limit: PAGE_LIMIT, offset: page * PAGE_LIMIT });
        const block = data?.ImageList;
        const items = block?.Results ?? [];
        images.push(...items);
        const total = block?.Page?.TotalCount ?? items.length;
        if (images.length >= total || items.length === 0) break;
      }
      repo.Images = images;
    }));
    return repos;
  }

  async readCached(nowMs = Date.now()) {
    if (this.cache) {
      const ttl = this.cache.ok ? this.cacheMs : this.errorCacheMs;
      if (nowMs - this.cache.at < ttl) return this.cache;
    }
    if (!this.pending) {
      this.pending = this.fetchAllRepos()
        .then(repos => { this.cache = { at: Date.now(), ok: true, repos, error: null }; return this.cache; })
        .catch(error => {
          console.error(`registry: ${error.message}`);
          this.cache = { at: Date.now(), ok: false, repos: null, error: error.message };
          return this.cache;
        })
        .finally(() => { this.pending = null; });
    }
    return this.pending;
  }

  async overview(now = Date.now() / 1000) {
    const cached = await this.readCached(now * 1000);
    const historyStats = this.history?.stats(now);
    const volume = this.cluster?.registryVolume ?? null;
    if (!cached.ok) {
      return {
        ok: false, now, error: cached.error || 'Registry unreachable',
        registryUrl: this.publicUrl.replace(/\/$/, ''),
        totals: { repos: 0, tags: 0, diskBytes: null, repoSumBytes: null, runningTags: 0, volume },
        history: historyStats ? {
          start: historyStats.start, days: historyStats.days, covers30Days: historyStats.covers30Days,
          runs24h: historyStats.runs24h, runs7d: historyStats.runs7d, runs30d: historyStats.runs30d,
        } : null,
        repos: [],
      };
    }
    return buildImagesOverview({
      repos: cached.repos,
      publicUrl: this.publicUrl,
      pods: this.cluster?.pods ?? [],
      labDesktops: this.labDesktops,
      historyStats,
      volume,
      now,
    });
  }
}
