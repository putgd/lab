"""The idle queue: free machines run the checks that have waited longest. The CronJob idle-queue starts it.

A round sorts every check on every desktop by the age of its last public result, runs them on desktops that give way
to everything else, and publishes one record the way matrix.py does. A check that was cut short leaves no result and
keeps its place in the queue. See idle.sh for its state and how to stop it.
"""
import concurrent.futures
import contextlib
import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time

import failures
import matrix

STATE = Path('/results/idle')
BATCH = 8           # checks per desktop: what an eviction can cost. Starting one takes one or two minutes.
WAITING = 3         # desktops that wait for a place at the same time
STARTS = 75 * 60    # no new desktop after this
FINISH = 15 * 60    # for the last ones to end
PUBLISH = 10 * 60   # before a closed time
CLOSED = ((12 * 60 + 15, 13 * 60 + 30), (18 * 60 + 15, 20 * 60 + 40))   # minutes of the day, UTC, for the scheduled runs
LOOK = 8            # seconds between two looks at who needs the machines
BLIND = 60          # without one for this long, the round ends


def left(now, stop=''):
    """Seconds until the next closed time, 0 during one. STOP: one more, as HH:MM, to try how a round ends."""
    minute = now.hour * 60 + now.minute + now.second / 60
    if any(start <= minute < end for start, end in CLOSED):
        return 0
    starts = [start for start, _ in CLOSED]
    if stop:
        starts.append(int(stop[:2]) * 60 + int(stop[3:]))
    return int(60 * min((start - minute) % 1440 for start in starts))


def waiting(inventory, tried, tag, pool):
    """(when it last ran, check, desktop profile), oldest first. What never ran has no time and comes first."""
    pairs = []
    for check in inventory['checks']:
        for profile, cell in check['results'].items():
            last = tried.get(profile + ' ' + check['check'], {})
            if cell['status'] == 'not_here' or check['check'] not in pool(profile) or tag in (cell.get('build'), last.get('build')):
                continue
            pairs.append((max(cell.get('at') or '', last.get('at', '')), check['check'], profile))
    return sorted(pairs)


def batches(config, pairs):
    packages, rows, filling = dict(config['nightly']), [], {}
    places = {spec['checks']: (name, spec.get('checksPackage') or packages.get(name, spec['package']))
              for name, spec in config['desktops'].items() if spec.get('checks') and spec.get('publishChecks', True)}
    for _, check, profile in pairs:
        if len(filling.get(profile, [])) in (0, BATCH):
            filling[profile] = []
            rows.append((*places[profile], filling[profile]))
        filling[profile].append(check)
    return rows


def listed(*command):
    return json.loads(subprocess.run([*command, '-o', 'json'], capture_output=True, check=True, timeout=20).stdout)['items']


def alive(pod):
    return pod['status'].get('phase') in ('Pending', 'Running')


def end(job):
    """'evicted' when Kubernetes took its desktop away: charts/desktop has the job say so, also when the pod is gone."""
    for condition in job['status'].get('conditions', []):
        if condition['type'] in ('Complete', 'Failed'):
            return 'evicted' if condition.get('reason') == 'PodFailurePolicy' else condition['type']
    return None


class Guard(threading.Thread):
    """Takes the queue's desktops off a machine that a build or a timed measurement needs, and off all for a scheduled run."""
    def __init__(self, lab, starts, ends):
        super().__init__(daemon=True)
        self.lab, self.starts, self.ends, self.over = lab, starts, ends, None
        self.away, self.given_up = set(), {}     # jobs that made room, and an event for each job that will get no place
        self.complete = set()                   # jobs that ended with success
        self.done, self.seen = threading.Event(), time.monotonic()

    def look(self):
        found = listed(*self.lab.KUBECTL, 'get', 'jobs,pods')
        pods = [p for p in found if p['kind'] == 'Pod' and alive(p)]
        label = lambda item, name: item['metadata'].get('labels', {}).get('lab.put.gd/' + name)  # noqa: E731
        taken = {n['metadata']['name'] for n in listed('kubectl', 'get', 'nodes')
                 if any(t['key'] == 'lab.put.gd/quiet' for t in n['spec'].get('taints', []))}
        taken |= {p['spec'].get('nodeName') for p in pods if label(p, 'run') == 'build'} - {None}
        if any(map(alive, listed('kubectl', '-n', 'nightly', 'get', 'pods', '-l', 'app in (nightly,matrix)'))):
            self.over = 'a scheduled run needs the machines'
        elif time.monotonic() > self.ends:
            self.over = 'its time is up'
        self.seen = time.monotonic()
        late = self.seen > self.starts
        nodes = {p['metadata']['labels']['job-name']: p['spec'].get('nodeName') for p in pods if label(p, 'queue') == 'idle'}
        self.clear(name for name, node in nodes.items() if self.over or node in taken or late and node is None)
        for job in found:
            if job['kind'] == 'Job' and job['metadata']['name'] in self.given_up and job['metadata']['name'] not in nodes:
                self.ended(job['metadata']['name'], end(job))

    def ended(self, name, how):
        if how:
            self.given_up[name].set()
        if how in ('evicted', 'Complete'):
            (self.away if how == 'evicted' else self.complete).add(name)

    def made_room(self, name, announced):
        """A desktop that is told to stop may still end with success. By itself it does that only after it announced its results."""
        return name in self.away or name in self.complete and not announced

    def clear(self, names):
        names = self.given_up.keys() & set(names) - self.away
        self.away |= names
        for name in names:
            self.given_up[name].set()
        self.lab.remove(*names)

    def run(self):
        while not self.done.wait(LOOK):
            try:
                self.look()
            except (OSError, subprocess.SubprocessError, ValueError, LookupError):
                if time.monotonic() - self.seen > BLIND:
                    self.over = 'the cluster does not answer'
                    self.clear(list(self.given_up))


@contextlib.contextmanager
def replaced(module, **functions):
    before = {name: getattr(module, name) for name in functions}
    vars(module).update(functions)
    try:
        yield
    finally:
        vars(module).update(before)


def work(lab, putgd, source, version, rows, deliveries, guard, say, desktops):
    """The result of each desktop, or None for one that didn't start or made room."""
    mine, places = threading.local(), threading.Semaphore(WAITING)
    start, pod, follow = lab.start, lab.pod, lab.follow

    # The scheduled runs share lab.checks and lab.py stays as it is for them. These three see each job of the queue on its way.
    def low(name, chart, values):
        mine.job, guard.given_up[name] = name, threading.Event()
        start(name, chart, dict(values, idle=max(60, int(guard.ends - time.monotonic()) + 60)))

    def placed(name, what):
        try:
            return pod(name, what, guard.given_up[name])
        finally:
            mine.waits = False
            places.release()

    def followed(name, log, line_seen):
        passed = follow(name, log, line_seen)
        with contextlib.suppress(OSError, ValueError, LookupError, lab.Failed, subprocess.SubprocessError):
            guard.ended(name, 'Complete' if passed else end(json.loads(lab.run(*lab.KUBECTL, 'get', 'job', name, '-o', 'json', timeout=20))))
        return passed

    def one(row, delivery):
        places.acquire()
        mine.job, mine.waits = None, True
        try:
            if guard.over or time.monotonic() > guard.starts:
                return None
            result = matrix.check(lab, putgd, source, version, row, guard.ends + 600, delivery=delivery)
        finally:
            if mine.waits:
                places.release()
        if delivery.run is None and mine.job in lab.jobs:   # it broke off before its job could say why
            guard.done.wait(2 * LOOK)
        lab.remove(*[mine.job] if mine.job else [])
        if delivery.run is None and guard.made_room(mine.job, delivery.announced):
            say(f'{row[0]}: made room, its {len(row[2])} checks stay in the queue')
            return None
        say(f"{row[0]}: {result['passed']} passed, {len(result['failed'])} failed, {len(result['unverified'])} without a result"
            + (f" ({result['batch_error']})" if 'batch_error' in result else '')
            + ''.join(f'\n  failed: {name}' for name in result['failed']))
        return result

    # lab.say includes text from the worker. Only print counts and the names of checks.
    with replaced(lab, start=low, pod=placed, follow=followed), open(os.devnull, 'w') as quiet, \
            contextlib.redirect_stdout(quiet), contextlib.redirect_stderr(quiet), \
            concurrent.futures.ThreadPoolExecutor(desktops) as pool:
        return list(pool.map(one, rows, deliveries))


def run(lab, putgd, tag, seconds, desktops, publish):
    import map_publish
    import suite_plan
    from tools.lab.surface_map import coverage_inventory, evidence_results

    began, out = time.monotonic(), sys.stdout
    say = lambda text: print(text, file=out, flush=True)  # noqa: E731
    if publish:
        with contextlib.suppress(map_publish.TransportError):
            map_publish.flush(STATE / 'pending-map')
    file = STATE / 'tried.json'
    tried = json.loads(file.read_text()) if file.exists() else {}
    with tempfile.TemporaryDirectory(prefix='idle-') as tmp:
        with open(os.devnull, 'w') as quiet, contextlib.redirect_stderr(quiet):
            evidence_results.fetch(tmp + '/public')
            inventory = coverage_inventory.build_inventory(tmp + '/public', lab.LAB / 'lab.json')
        pairs = waiting(inventory, tried, tag, lambda profile: set(suite_plan._pool(profile)))
        rows = batches(lab.CONFIG, pairs)[:desktops * BATCH]
        say(f'{tag}: {len(pairs)} checks wait, {sum(not last for last, _, _ in pairs)} of them never ran')
        if not rows:
            return
        source = lab.Harness()
        matrix.sync(lab, tag[1:], rows)
        lab.LOGS = Path(tmp) / 'checks'
        lab.LOGS.mkdir(mode=0o700)
        deliveries = [map_publish.dispatch(lab.CONFIG, *row, tag) for row in rows]
        guard = Guard(lab, began + min(STARTS, seconds - FINISH), began + min(STARTS + FINISH, seconds))
        guard.look()
        guard.start()
        try:
            results = work(lab, putgd, source, tag[1:], rows, deliveries, guard, say, desktops)
        finally:
            guard.done.set()
            lab.remove(*list(lab.jobs))
        if guard.over:
            say('Round ended early: ' + guard.over)
        ran = [(row, delivery, result) for row, delivery, result in zip(rows, deliveries, results, strict=True) if result is not None]
        try:
            if any(r['passed'] or r['failed'] for _, _, r in ran):
                done = [delivery for _, delivery, _ in ran]
                if publish:
                    map_publish.publish(lab.LOGS, done, source)
                else:
                    say('Not published: ' + str(map_publish.stage(lab.LOGS, done, STATE / 'trial')))
        finally:
            # What couldn't run has no public result. Without this it would be first again in every round.
            now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            tried.update({f"{lab.CONFIG['desktops'][desktop]['checks']} {name}": dict(at=now, build=tag)
                          for (desktop, _, names), _, _ in ran for name in names})
            file.with_suffix('.tmp').write_text(json.dumps(tried))
            file.with_suffix('.tmp').replace(file)
            say(failures.keep(tmp, STATE / 'failures', tag, 'idle'))
            say(f"Round: {len(ran)} of {len(rows)} desktops, {sum(r['passed'] for _, _, r in ran)} passed, "
                f"{sum(len(r['failed']) for _, _, r in ran)} failed, {sum(len(r['unverified']) for _, _, r in ran)} without a result, "
                f"{sum(d.rejection is not None for _, d, _ in ran)} desktops not published")


def main(lab, newest, putgd):
    if os.environ.get('NIGHTLY') != str(STATE) or any(os.getenv(name) == 'yes' for name in ('NIGHTLY_LIVE', 'NIGHTLY_PUBLISH')):
        raise SystemExit('Only the CronJob idle-queue starts this')
    seconds = left(datetime.datetime.now(datetime.timezone.utc), os.getenv('IDLE_STOP', '')) - PUBLISH
    if seconds < FINISH + 5 * 60:
        print('Closed for the scheduled runs')
        return

    def stop(*_):
        lab.remove(*list(lab.jobs))
        os._exit(1)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGALRM):
        signal.signal(sig, stop)
    signal.alarm(seconds + PUBLISH - 60)
    tag = 'v' + newest()
    if not putgd.TAG.fullmatch(tag):
        raise ValueError('Expected a published nightly')
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    run(lab, putgd, tag, seconds, int(os.environ['IDLE_DESKTOPS']), os.environ.get('IDLE_PUBLISH') == 'yes')


if __name__ == '__main__':
    from nightly import lab, newest, putgd
    main(lab, newest, putgd)
