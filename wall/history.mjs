// Remembers finished test runs in a small JSONL file because Kubernetes removes completed pods after 24 hours.
import { appendFileSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';

export const RETENTION_SECONDS = 90 * 86400;
const TRIM_INTERVAL = 6 * 3600;
const LOCAL_PREFIX = /^(?:localhost:30500|registry\.registry\.svc:5000|192\.168\.68\.72:30500)\/(.+)$/;

const seconds = time => time ? Date.parse(time) / 1000 : null;

export function splitRef(ref) {
  if (!ref || typeof ref !== 'string') return null;
  const clean = ref.trim().replace(/@sha256:[a-f0-9]+$/i, '');
  const slash = clean.lastIndexOf('/');
  const colon = clean.lastIndexOf(':');
  if (colon <= slash || colon === clean.length - 1) return null;
  const repo = clean.slice(0, colon), tag = clean.slice(colon + 1);
  if (!repo || !tag) return null;
  return { repo, tag, ref: `${repo}:${tag}` };
}

export function parseLocalRef(image) {
  const match = LOCAL_PREFIX.exec(String(image ?? '').trim());
  return match ? splitRef(match[1]) : null;
}

// Extracts one run record from a finished test pod in namespace `runs`, or null if it isn't a test run.
export function podRunRecord(pod, now = Date.now() / 1000) {
  if (pod.metadata?.namespace !== 'runs') return null;
  const phase = pod.status?.phase;
  if (phase !== 'Succeeded' && phase !== 'Failed') return null;
  const kind = pod.metadata?.labels?.['lab.put.gd/run'];
  if (kind === 'build') return null;
  // `./lab test` runs a Job. A desktop somebody opened by hand is not a test.
  if (!pod.metadata?.ownerReferences?.some(owner => owner.kind === 'Job')) return null;

  const container = (pod.spec?.containers ?? []).find(c => parseLocalRef(c.image)) ?? pod.spec?.containers?.[0];
  const imageRef = parseLocalRef(container?.image);
  const putgdVol = (pod.spec?.volumes ?? []).find(v => v.name === 'putgd' && v.image?.reference)
    ?? (pod.spec?.volumes ?? []).find(v => v.image?.reference && parseLocalRef(v.image.reference));
  const putgdRef = parseLocalRef(putgdVol?.image?.reference);

  // Only remember test runs (desktop chart pods or any runs pod using a lab registry image).
  if (kind !== 'desktop' && !imageRef && !putgdRef) return null;

  const uid = pod.metadata?.uid;
  if (!uid) return null;
  const cs = (pod.status?.containerStatuses ?? []).find(c => c.name === container?.name) ?? pod.status?.containerStatuses?.[0];
  const term = cs?.state?.terminated ?? cs?.lastState?.terminated;
  const start = seconds(term?.startedAt) ?? seconds(pod.status?.startTime) ?? seconds(pod.metadata?.creationTimestamp) ?? now;
  const end = seconds(term?.finishedAt) ?? now;
  // A test somebody stopped neither passed nor failed. deletionTimestamp is the request plus the grace period.
  const deleted = seconds(pod.metadata?.deletionTimestamp);
  if (deleted != null && end >= deleted - (pod.metadata?.deletionGracePeriodSeconds ?? 0)) return null;
  return {
    uid,
    image: imageRef?.ref ?? null,
    putgd: putgdRef?.ref ?? null,
    desktop: imageRef?.repo ?? null,
    machine: pod.spec?.nodeName ?? null,
    start: Math.round(start),
    end: Math.round(end),
    passed: phase === 'Succeeded',
  };
}

export class RunHistory {
  records = [];
  seen = new Set();
  started = null;
  lastTrim = 0;
  writeErrorLogged = false;

  constructor(file, now = Date.now() / 1000) {
    this.file = file;
    this.load(now);
  }

  load(now = Date.now() / 1000) {
    this.records = [];
    this.seen = new Set();
    this.started = null;
    if (!this.file || !existsSync(this.file)) {
      this.started = Math.round(now);
      this.rewrite(now);
      return;
    }

    let raw = '';
    try {
      raw = readFileSync(this.file, 'utf8');
    } catch (error) {
      console.error(`history read failed: ${error.message}`);
      this.started = Math.round(now);
      return;
    }

    const cutoff = now - RETENTION_SECONDS;
    let dirty = raw.length > 0 && !raw.endsWith('\n');
    for (const line of raw.split('\n')) {
      if (!line.trim()) continue;
      let item;
      try {
        item = JSON.parse(line);
      } catch {
        // Ignore a truncated or half-written line (for instance after a crash) and clean up on rewrite.
        dirty = true;
        continue;
      }
      if (item && typeof item.started === 'number' && !item.uid) {
        this.started = this.started == null ? item.started : Math.min(this.started, item.started);
        continue;
      }
      if (!item || typeof item.uid !== 'string' || typeof item.end !== 'number') {
        dirty = true;
        continue;
      }
      if (item.end < cutoff) {
        dirty = true;
        continue;
      }
      if (this.seen.has(item.uid)) {
        dirty = true;
        continue;
      }
      this.seen.add(item.uid);
      this.records.push(item);
    }

    const earliest = this.records.reduce((min, r) => min == null ? r.end : Math.min(min, r.end), null);
    if (this.started == null) {
      this.started = earliest ?? Math.round(now);
      dirty = true;
    } else if (earliest != null && earliest < this.started) {
      this.started = earliest;
    }
    this.lastTrim = now;
    if (dirty) this.rewrite(now);
  }

  recordPods(pods, now = Date.now() / 1000) {
    const added = [];
    for (const pod of pods) {
      const record = podRunRecord(pod, now);
      if (!record || this.seen.has(record.uid)) continue;
      this.seen.add(record.uid);
      this.records.push(record);
      added.push(record);
    }
    if (added.length && this.file) {
      try {
        mkdirSync(dirname(this.file), { recursive: true });
        appendFileSync(this.file, added.map(r => JSON.stringify(r)).join('\n') + '\n', 'utf8');
        this.writeErrorLogged = false;
      } catch (error) {
        if (!this.writeErrorLogged) {
          console.error(`history append failed: ${error.message}`);
          this.writeErrorLogged = true;
        }
      }
    }
    if (now - this.lastTrim >= TRIM_INTERVAL) this.trim(now);
    return added.length;
  }

  trim(now = Date.now() / 1000) {
    this.lastTrim = now;
    const cutoff = now - RETENTION_SECONDS;
    const before = this.records.length;
    this.records = this.records.filter(r => r.end >= cutoff);
    if (this.records.length !== before) {
      this.seen = new Set(this.records.map(r => r.uid));
      this.rewrite(now);
    }
  }

  rewrite(now = Date.now() / 1000) {
    if (!this.file) return;
    try {
      mkdirSync(dirname(this.file), { recursive: true });
      const lines = [JSON.stringify({ started: this.started ?? Math.round(now) }), ...this.records.map(r => JSON.stringify(r))];
      const tmp = `${this.file}.tmp`;
      writeFileSync(tmp, lines.join('\n') + '\n', 'utf8');
      renameSync(tmp, this.file);
      this.writeErrorLogged = false;
    } catch (error) {
      if (!this.writeErrorLogged) {
        console.error(`history write failed: ${error.message}`);
        this.writeErrorLogged = true;
      }
    }
  }

  failedSince(time) { return this.records.filter(r => !r.passed && r.end >= time).length; }

  stats(now = Date.now() / 1000) {
    const emptyWindow = () => ({ total: 0, passed: 0, failed: 0 });
    const byTag = new Map();
    const bump = (ref, record) => {
      if (!ref) return;
      let entry = byTag.get(ref);
      if (!entry) {
        entry = { h24: emptyWindow(), d7: emptyWindow(), d30: emptyWindow(), lastRun: null };
        byTag.set(ref, entry);
      }
      const age = now - record.end;
      const key = record.passed ? 'passed' : 'failed';
      if (age <= 86400) { entry.h24.total++; entry.h24[key]++; }
      if (age <= 7 * 86400) { entry.d7.total++; entry.d7[key]++; }
      if (age <= 30 * 86400) { entry.d30.total++; entry.d30[key]++; }
      if (!entry.lastRun || record.end > entry.lastRun.at) {
        entry.lastRun = { at: record.end, passed: record.passed, desktop: record.desktop, machine: record.machine };
      }
    };

    let runs24h = 0, runs7d = 0, runs30d = 0;
    for (const record of this.records) {
      const age = now - record.end;
      if (age <= 86400) runs24h++;
      if (age <= 7 * 86400) runs7d++;
      if (age <= 30 * 86400) runs30d++;
      bump(record.image, record);
      if (record.putgd && record.putgd !== record.image) bump(record.putgd, record);
    }

    const start = this.started ?? Math.round(now);
    const days = Math.max(0, (now - start) / 86400);
    return { start, days, covers30Days: days >= 30, runs24h, runs7d, runs30d, byTag };
  }
}
