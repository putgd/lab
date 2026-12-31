"""The idle queue: free machines run the checks that have waited longest. The CronJob idle-queue starts it.

A round sorts every check on every desktop by the age of its last public result, runs them on desktops that give way
to everything else, and publishes one record the way matrix.py does. A desktop starts only where there is room to
spare. A check that was cut short leaves no result and keeps its place in the queue. One that fails and has passed
before runs once more in the next round, and both results are published. See idle.sh for its state and how to stop it.
"""
import concurrent.futures
import contextlib
import datetime
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback

import failures
import matrix
import sdk

STATE = Path('/results/idle')
BATCH = 8           # checks per desktop: what an eviction can cost. Starting one takes one or two minutes.
WAITING = 3         # desktops that wait for a place at the same time
STARTS = 75 * 60    # no new desktop after this
FINISH = 15 * 60    # for the last ones to end
PUBLISH = 10 * 60   # before a closed time
CLOSED = ((6 * 60 + 45, 9 * 60 + 10), (12 * 60 + 15, 13 * 60 + 30))   # minutes of the day, UTC, for the scheduled runs
LOOK = 8            # seconds between two looks at who needs the machines
BLIND = 60          # without one for this long, the round ends
GIB = 2 ** 30
DESKTOP = {'cpu': 1, 'memory': 2 * GIB, 'lab.put.gd/gpu': 1, 'lab.put.gd/fuse': 1}     # what charts/desktop asks for
# Must stay free beside it, or the next desktop takes its place at once. The rest is for the small containers and services
# that unbooked() doesn't count. A unit check (2 cores, 6 GiB) can still take its place: with room for one of those too,
# a busy lab would finish fewer of the queue's desktops. A machine has eight places at its graphics chip, and the last one
# stays free for somebody else's desktop.
SPARE = {'cpu': 1.25, 'memory': 3 * GIB, 'lab.put.gd/gpu': 1}
AGAIN = 5 * 60      # no new desktop on a machine that needed room less than this ago
UNPLACED = 60       # the room was gone before the desktop got there


def left(now, stop=''):
    """Seconds until the next closed time, 0 during one. STOP: one more, as HH:MM, to try how a round ends."""
    minute = now.hour * 60 + now.minute + now.second / 60
    if any(start <= minute < end for start, end in CLOSED):
        return 0
    starts = [start for start, _ in CLOSED]
    if stop:
        starts.append(int(stop[:2]) * 60 + int(stop[3:]))
    return int(60 * min((start - minute) % 1440 for start in starts))


def due(cell, last):
    """Whether a check failed here after it had passed, and has no newer public result. CELL is from the inventory, LAST from tried.json."""
    return bool(last.get('again')) and (cell.get('at') or '') <= last['at']


def waiting(inventory, tried, tag, pool):
    """(when it last ran, check, desktop profile), oldest first. What never ran has no time and comes first, behind only
    what failed after it had passed: that runs again on the same nightly."""
    pairs = []
    for check in inventory['checks']:
        for profile, cell in check['results'].items():
            last = tried.get(profile + ' ' + check['check'], {})
            again = due(cell, last)
            if (cell['status'] == 'not_here' or check['check'] not in pool(profile)
                    or not again and tag in (cell.get('build'), last.get('build'))):
                continue
            pairs.append((not again, max(cell.get('at') or '', last.get('at', '')), check['check'], profile))
    return [pair[1:] for pair in sorted(pairs)]


def remembered(cells, tried, tag, ran, now):
    """What to keep about the checks of the desktops that RAN, as (profile, its checks, those that failed). A failure of one
    that had passed is due again, and only once: the second run is remembered without that."""
    found = {}
    for profile, names, failed in ran:
        for key, name in ((f'{profile} {name}', name) for name in names):
            again = name in failed and cells[key]['status'] == 'passed' and not due(cells[key], tried.get(key, {}))
            found[key] = dict(at=now, build=tag, **(dict(again=True) if again else {}))
    return found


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


def amount(value):
    """A quantity of Kubernetes, such as 250m, 2Gi or 1e3."""
    units = {'m': .001, 'k': 1e3, 'M': 1e6, 'G': 1e9, 'Ki': 2 ** 10, 'Mi': 2 ** 20, 'Gi': GIB, 'Ti': 2 ** 40}
    unit = next((unit for unit in units if str(value).endswith(unit)), '')
    return float(str(value).removesuffix(unit)) * units.get(unit, 1)


def unbooked(nodes, pods):
    """What the main containers of PODS leave of each machine that takes desktops. One with a number it can't read is left out."""
    free = {}
    for node in nodes:
        if node['spec'].get('unschedulable') or any(t.get('effect') != 'PreferNoSchedule' for t in node['spec'].get('taints', [])):
            continue
        name = node['metadata']['name']
        asked = [c.get('resources', {}).get('requests', {}) for p in pods if p['spec'].get('nodeName') == name for c in p['spec']['containers']]
        with contextlib.suppress(ValueError):
            free[name] = {key: amount(node['status']['allocatable'].get(key, 0)) - sum(amount(a.get(key, 0)) for a in asked) for key in DESKTOP}
    return free


def scheduled():
    return any(map(alive, listed('kubectl', '-n', 'nightly', 'get', 'pods', '-l', 'app in (nightly,matrix)')))


def end(job):
    """'evicted' when Kubernetes took its desktop away: charts/desktop has the job say so, also when the pod is gone."""
    for condition in job['status'].get('conditions', []):
        if condition['type'] in ('Complete', 'Failed'):
            return 'evicted' if condition.get('reason') == 'PodFailurePolicy' else condition['type']
    return None


def remove(lab, names):
    """As lab.remove, but it gives up in time, and what it could not delete stays in lab.jobs for the next try."""
    if names:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run([*lab.KUBECTL, 'delete', '--ignore-not-found', '--wait=false', '--request-timeout=15s',
                            *(f'{kind}/{name}' for kind in ('job', 'configmap') for name in names)],
                           capture_output=True, check=True, timeout=20)
            lab.jobs.difference_update(names)


class Guard(threading.Thread):
    """Takes the queue's desktops off a machine that a build or a timed measurement needs, and off all for a scheduled run."""
    def __init__(self, lab, starts, ends):
        super().__init__(daemon=True)
        self.lab, self.starts, self.ends, self.over = lab, starts, ends, None
        self.given_up = {}                      # each job, and an event for when it will get no place any more
        self.placed, self.away = set(), set()   # jobs that got one, and jobs that made room
        self.unwanted = set()                   # jobs to delete, until that worked
        self.on, self.begun = {}, {}            # the machine of each job, and when it was started
        self.free = {}                          # what everything but this queue leaves of each machine
        self.needed = {}                        # when a machine last needed room
        self.chosen, self.choice = {}, threading.Lock()     # the machine that each thread of the queue uses
        self.done, self.seen = threading.Event(), time.monotonic()

    def look(self):
        found = listed(*self.lab.KUBECTL, 'get', 'jobs,pods')
        pods = [p for p in found if p['kind'] == 'Pod' and alive(p)]
        label = lambda item, name: item['metadata'].get('labels', {}).get('lab.put.gd/' + name)  # noqa: E731
        machines = listed('kubectl', 'get', 'nodes')
        taken = {n['metadata']['name'] for n in machines if any(t['key'] == 'lab.put.gd/quiet' for t in n['spec'].get('taints', []))}
        taken |= {p['spec'].get('nodeName') for p in pods if label(p, 'run') == 'build'} - {None}
        if scheduled():
            self.over = 'a scheduled run needs the machines'
        elif time.monotonic() > self.ends:
            self.over = 'its time is up'
        self.seen = time.monotonic()
        self.needed.update(dict.fromkeys(taken, self.seen))
        late = self.seen > self.starts
        nodes = {p['metadata']['labels']['job-name']: p['spec'].get('nodeName') for p in pods if label(p, 'queue') == 'idle'}
        clear = []
        for job in found:
            name = job['metadata']['name']
            if job['kind'] != 'Job' or name not in self.given_up:
                continue
            node, how = nodes.get(name), end(job)
            if how and name not in nodes:
                self.ended(name, how)
            elif not how and (self.over or (node or self.on.get(name)) in taken or node is None and name not in self.placed
                              and (late or self.seen - self.begun[name] > UNPLACED)):
                clear.append(name)
        self.clear(clear)
        # choose() counts the desktops of this round. Here is only one that ended but couldn't be deleted yet.
        others = lambda job: job not in self.given_up or job in self.unwanted  # noqa: E731
        self.free = unbooked(machines, [p for p in pods if others(p['metadata'].get('labels', {}).get('job-name'))])

    def choose(self):
        """The machine with the most room to spare, for the desktop of this thread, or None."""
        with self.choice:
            found, now, mine = {}, time.monotonic(), list(self.chosen.values())
            for node, free in self.free.items():
                left = {key: free[key] - (mine.count(node) + 1) * value - SPARE.get(key, 0) for key, value in DESKTOP.items()}
                if min(left.values()) >= 0 and now - self.needed.get(node, -AGAIN) >= AGAIN:
                    found[node] = min(left[key] / DESKTOP[key] for key in SPARE)
            if not found:
                return None
            node = self.chosen[threading.get_ident()] = max(found, key=found.get)
            return node

    def leave(self, name):
        """This job made room, so its machine rests from the queue for a while."""
        self.away.add(name)
        if name in self.on:
            self.needed[self.on[name]] = time.monotonic()

    def ended(self, name, how):
        if how:
            self.given_up[name].set()
        if how == 'evicted':
            self.leave(name)

    def clear(self, names):
        """All of them are marked before the first is deleted: that can take a while."""
        for name in names:
            self.leave(name)
            self.given_up[name].set()
            self.unwanted.add(name)

    def remove(self, *names):
        self.unwanted.update(names)
        self.sweep()

    def sweep(self):
        names = sorted(self.unwanted.copy())
        remove(self.lab, names)
        self.unwanted.difference_update(set(names) - self.lab.jobs)

    def run(self):
        while not self.done.wait(LOOK):
            try:
                self.look()
            except Exception:   # whatever it is, the watch goes on
                if time.monotonic() - self.seen > BLIND:
                    self.over = 'the cluster does not answer'
                    self.clear(self.lab.jobs & self.given_up.keys())
            self.sweep()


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

    # The scheduled runs share lab.checks and lab.py stays as it is for them. These see each job of the queue on its way.
    def low(name, chart, values):
        mine.job, guard.on[name], guard.begun[name] = name, mine.node, time.monotonic()
        guard.given_up[name] = threading.Event()    # last: from here on the guard looks at it
        if guard.over or time.monotonic() > guard.starts:   # since it got its turn
            guard.away.add(name)
            raise lab.Failed('The round is over')
        start(name, chart, dict(values, node=mine.node, idle=max(60, int(guard.ends - time.monotonic()) + 60)))

    def placed(name, what):
        where = pod(name, what, guard.given_up[name])
        guard.placed.add(name)
        mine.waits = False      # not before: lab.checks may start it a second time, and that one waits in the same place
        places.release()
        return where

    def settled(name):
        """How the job ended. It says so a moment after its desktop is gone."""
        until = time.monotonic() + 2 * LOOK
        while name not in guard.away:
            with contextlib.suppress(OSError, ValueError, LookupError, lab.Failed, subprocess.SubprocessError):
                if how := end(json.loads(lab.run(*lab.KUBECTL, 'get', 'job', name, '-o', 'json', timeout=20))):
                    return how
            if time.monotonic() > until:
                break
            time.sleep(min(1, LOOK))
        return None

    def followed(name, log, line_seen):
        passed = None

        def seen(line):
            before, result = mine.delivery.archive_sha256, line_seen(line)
            if before is None and mine.delivery.archive_sha256:     # lab.checks took this line, and any other is only text
                rows = json.loads(line.split(' ', 2)[2])['results']
                mine.green = all(row['result'] == 'passed' for row in rows)
            return result
        try:
            passed = follow(name, log, seen)
        finally:
            how = 'Complete' if passed else settled(name)
            # One that is told to stop may still end with success, but not with all its checks passed and delivered.
            guard.ended(name, 'evicted' if how == 'Complete' and not mine.green else how)
        return passed

    def one(row, delivery):
        places.acquire()
        mine.job, mine.waits, mine.green, mine.delivery = None, True, False, delivery
        try:
            while not (guard.over or time.monotonic() > guard.starts):
                mine.node = guard.choose()
                if mine.node:
                    break
                time.sleep(LOOK)
            else:
                return None
            result = matrix.check(lab, putgd, source, version, row, guard.ends + 600, delivery=delivery)
        finally:
            if mine.waits:
                places.release()
        if delivery.run is None and mine.job in lab.jobs and settled(mine.job) in ('evicted', 'Complete'):
            guard.leave(mine.job)   # it was gone before anyone followed it
        if mine.job:
            guard.remove(mine.job)
        who = f'{row[0]} on {mine.node}'    # a broken machine shows here first
        # Also when its results arrived: a check may have failed because its desktop was already ending.
        if mine.job in guard.away and (delivery.run is None or result['failed'] or result['unverified']):
            if delivery.run is not None:
                shutil.rmtree(delivery.run)     # the publisher takes no folder that isn't in the record
            say(f'{who}: made room, its {len(row[2])} checks stay in the queue')
            return None
        say(f"{who}: {result['passed']} passed, {len(result['failed'])} failed, {len(result['unverified'])} without a result"
            + (f" ({result['batch_error']})" if 'batch_error' in result else '')
            + ''.join(f'\n  failed: {name}' for name in result['failed']))
        return result

    def turn(row, delivery):
        try:
            return one(row, delivery)
        finally:
            with guard.choice:
                guard.chosen.pop(threading.get_ident(), None)

    # lab.say includes text from the worker. Only print counts and the names of checks.
    with replaced(lab, start=low, pod=placed, follow=followed, remove=guard.remove), open(os.devnull, 'w') as quiet, \
            contextlib.redirect_stdout(quiet), contextlib.redirect_stderr(quiet), \
            concurrent.futures.ThreadPoolExecutor(desktops) as pool:
        return list(pool.map(turn, rows, deliveries))


def run(lab, putgd, tag, ends, desktops, publish):
    """ENDS: when its last desktop must be gone, on the monotonic clock."""
    import map_publish
    import suite_plan
    from tools.lab.surface_map import coverage_inventory, evidence_results

    out = sys.stdout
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
        guard = Guard(lab, ends - FINISH, ends)
        guard.look()
        guard.start()
        try:
            results = work(lab, putgd, source, tag[1:], rows, deliveries, guard, say, desktops)
        finally:
            guard.done.set()
            guard.join()
            for _ in range(10):
                guard.remove(*list(lab.jobs))
                if not lab.jobs:
                    break
                time.sleep(LOOK)
            else:
                say(f'Could not remove {len(lab.jobs)} desktops. They end by themselves at the end of the round.')
        if guard.over:
            say('Round ended early: ' + guard.over)
        ran = [(row, delivery, result) for row, delivery, result in zip(rows, deliveries, results, strict=True) if result is not None]
        refused = False
        try:
            if any(r['passed'] or r['failed'] for _, _, r in ran):
                done = [delivery for _, delivery, _ in ran]
                if publish:
                    map_publish.publish(lab.LOGS, done, source)
                else:
                    say('Not published: ' + str(map_publish.stage(lab.LOGS, done, STATE / 'trial')))
        except map_publish.TransportError:      # the record is good, and the next round sends it
            raise
        except Exception:
            refused = True
            raise
        finally:
            # What couldn't run has no public result. Without this it would be first again in every round.
            now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            cells = {f"{profile} {check['check']}": cell for check in inventory['checks'] for profile, cell in check['results'].items()}
            done = [(lab.CONFIG['desktops'][desktop]['checks'], names, delivery, result) for (desktop, _, names), delivery, result in ran]
            for profile, names, delivery, result in done:
                for name in names:
                    if due(cells[f'{profile} {name}'], tried.get(f'{profile} {name}', {})):
                        how = 'failed' if name in result['failed'] else 'gave no result' if name in result['unverified'] else 'passed'
                        if how != 'gave no result' and (refused or delivery.rejection is not None):
                            how += ', but this was not published'
                        say(f'Second run of {name} on {profile}: {how}')
            found = remembered(cells, tried, tag, [(profile, names, result['failed']) for profile, names, _, result in done], now)
            tried.update(found)
            file.with_suffix('.tmp').write_text(json.dumps(tried))
            file.with_suffix('.tmp').replace(file)
            for key in sorted(key for key, value in found.items() if value.get('again')):
                say('Passed before, failed now, runs once more in the next round: ' + ' on '.join(reversed(key.split(' '))))
            say(failures.keep(tmp, STATE / 'failures', tag, 'idle'))
            say(f"Round: {len(ran)} of {len(rows)} desktops, {sum(r['passed'] for _, _, r in ran)} passed, "
                f"{sum(len(r['failed']) for _, _, r in ran)} failed, {sum(len(r['unverified']) for _, _, r in ran)} without a result, "
                f"{sum(d.rejection is not None for _, d, _ in ran)} desktops not published")


def main(lab, newest, putgd):
    if os.environ.get('NIGHTLY') != str(STATE) or any(os.getenv(name) == 'yes' for name in ('NIGHTLY_LIVE', 'NIGHTLY_PUBLISH')):
        raise SystemExit('Only the CronJob idle-queue starts this')
    ends = time.monotonic()
    seconds = left(datetime.datetime.now(datetime.timezone.utc), os.getenv('IDLE_STOP', '')) - PUBLISH
    ends += min(seconds, STARTS + FINISH)
    if seconds < FINISH + 5 * 60:
        print('Closed for the scheduled runs')
        return

    def stop(*_):
        remove(lab, list(lab.jobs))
        os._exit(1)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGALRM):
        signal.signal(sig, stop)
    signal.alarm(seconds + PUBLISH - 60)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if scheduled():
            print('A scheduled run needs the machines')
            return
        tag = 'v' + newest()
        if not putgd.TAG.fullmatch(tag):
            raise ValueError('Expected a published nightly')
        if seconds > STARTS:        # building it takes up to 50 minutes of this round
            try:
                if made := sdk.refresh(lab, remove, STATE):
                    print(made, flush=True)
            except Exception as error:      # the checks then build it themselves, as before
                (STATE / 'sdk-error.txt').write_text(traceback.format_exc())
                print(f'No new AWS SDK for the unit checks: {type(error).__name__}', flush=True)
        run(lab, putgd, tag, ends, int(os.environ['IDLE_DESKTOPS']), os.environ.get('IDLE_PUBLISH') == 'yes')
    except Exception as error:      # its text may name a machine or show a desktop's output
        (STATE / 'error.txt').write_text(traceback.format_exc())
        raise SystemExit(f'The round broke off: {type(error).__name__} ({matrix.error_code(error)}). See error.txt.') from None


if __name__ == '__main__':
    from nightly import lab, newest, putgd
    main(lab, newest, putgd)
