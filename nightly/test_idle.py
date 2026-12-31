"""Offline tests of the idle queue. No cluster, release service or publisher access."""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import idle

TAG = 'v26.1231.12657-nightly'
EVICTED = 'Failed', 'PodFailurePolicy'
OLD = 'v26.1230.12563-nightly'
MINT, KDE = 'mint-cinnamon-x11', 'fedora45-kde-wayland'


def at(clock):
    return datetime.datetime.fromisoformat(f'2026-12-31T{clock}+00:00')


def pod(job, node=None, phase='Running', cpu='1', memory='2Gi', **labels):
    return dict(kind='Pod', metadata=dict(name=job + '-x', labels={'job-name': job, **{'lab.put.gd/' + k: v for k, v in labels.items()}}),
                spec=dict(containers=[dict(resources=dict(requests=dict(cpu=cpu, memory=memory))), {}], **dict(nodeName=node) if node else {}),
                status=dict(phase=phase))


def job(name, *conditions):
    return dict(kind='Job', metadata=dict(name=name), status=dict(conditions=[dict(type=t, reason=r, status='True') for t, r in conditions]))


def node(name, *taints, cpu='20', memory='32Gi', gpu='50'):
    return dict(metadata=dict(name=name), spec=dict(taints=[dict(key=t, effect='NoSchedule') for t in taints]) if taints else {},
                status=dict(allocatable={'cpu': cpu, 'memory': memory, 'pods': '110', 'lab.put.gd/gpu': gpu, 'lab.put.gd/fuse': '50'}))


class Order(unittest.TestCase):
    def test_closed_times(self):
        for clock, seconds in (('06:44:00', 60), ('06:45:00', 0), ('09:09:59', 0), ('09:10:00', 185 * 60),
                               ('12:15:00', 0), ('13:29:59', 0), ('13:30:00', 1035 * 60), ('00:15:00', 390 * 60)):
            self.assertEqual(idle.left(at(clock)), seconds, clock)
        self.assertEqual(idle.left(at('05:00:00'), '05:32'), 32 * 60)

    def test_never_ran_then_oldest_and_finished_ones_wait_for_the_next_nightly(self):
        old, older = dict(status='passed', build=OLD, at='2026-12-30T10:00:00Z'), dict(status='couldnt_run', build=OLD, at='2026-12-29T10:00:00Z')
        inventory = dict(checks=[
            dict(check='a.old', results={MINT: old, KDE: dict(status='never_run')}),
            dict(check='b.older', results={MINT: older, KDE: dict(status='passed', build=TAG, at='2026-12-31T01:00:00Z')}),
            dict(check='c.absent', results={MINT: dict(status='not_here', reason='x'), KDE: dict(status='never_run')}),
            dict(check='d.alone', results={MINT: dict(status='never_run')})])
        pool = {MINT: {'a.old', 'b.older', 'c.absent'}, KDE: {'a.old', 'b.older', 'c.absent'}}.get
        self.assertEqual([(c, p) for _, c, p in idle.waiting(inventory, {}, TAG, pool)],
                         [('a.old', KDE), ('c.absent', KDE), ('b.older', MINT), ('a.old', MINT)])
        # One that couldn't run has no public result. It waits for its next turn all the same.
        tried = {KDE + ' a.old': dict(at='2026-12-31T02:00:00Z', build=TAG), KDE + ' c.absent': dict(at='2026-12-30T12:00:00Z', build=OLD)}
        self.assertEqual([(c, p) for _, c, p in idle.waiting(inventory, tried, TAG, pool)],
                         [('b.older', MINT), ('a.old', MINT), ('c.absent', KDE)])

    def test_a_failure_after_a_pass_comes_first_and_only_once(self):
        passed = dict(status='passed', build=OLD, at='2026-12-30T10:00:00Z')
        failed = dict(status='failed_unexplained', build=TAG, at='2026-12-31T01:50:00Z')
        never, key = dict(status='never_run'), MINT + ' b.broke'

        def order(cell, tried, tag=TAG, pool=('a.new', 'b.broke')):
            inventory = dict(checks=[dict(check='a.new', results={MINT: never}), dict(check='b.broke', results={MINT: cell})])
            return [check for _, check, _ in idle.waiting(inventory, tried, tag, lambda profile: pool)]

        def after(cell, tried, failures, at):
            return idle.remembered({MINT + ' a.new': never, key: cell}, tried, TAG, [(MINT, ['a.new', 'b.broke'], failures)], at)
        first = after(passed, {}, ['a.new', 'b.broke'], '2026-12-31T02:00:00Z')
        self.assertEqual([k for k, v in first.items() if v.get('again')], [key])     # a.new never passed
        self.assertNotIn('again', after(passed, {}, [], '2026-12-31T02:00:00Z')[key])
        for status in ('failed_unexplained', 'failed_confirmed', 'couldnt_run', 'never_run'):
            self.assertNotIn('again', after(dict(passed, status=status), {}, ['b.broke'], '2026-12-31T02:00:00Z')[key], status)

        due = {key: first[key]}
        for cell in (failed, passed):   # also when its failure didn't get into the public record
            for tag in (TAG, 'v26.1231.12999-nightly'):
                self.assertEqual(order(cell, due, tag), ['b.broke', 'a.new'])
            second = after(cell, due, ['b.broke'], '2026-12-31T03:00:00Z')
            self.assertEqual(second[key], dict(at='2026-12-31T03:00:00Z', build=TAG))
            self.assertEqual(order(cell, {key: second[key]}), ['a.new'])
        self.assertEqual(order(failed, due, pool=['a.new']), ['a.new'])
        self.assertEqual(order(dict(status='not_here', reason='x'), due), ['a.new'])
        # A daily run has answered it meanwhile.
        self.assertEqual(order(dict(passed, build=TAG, at='2026-12-31T02:30:00Z'), due), ['a.new'])

    def test_every_desktop_gets_a_turn_and_its_own_package(self):
        config = dict(nightly=[['kde', 'appimage']], desktops={
            'mint': dict(checks=MINT, package='ubuntu24.04'), 'kde': dict(checks=KDE, package='fedora45'),
            'copy': dict(checks=KDE, package='debian13', publishChecks=False), 'none': dict(package='nix')})
        pairs = sorted(('', f'a.n{i:02}', p) for i in range(idle.BATCH + 1) for p in (MINT, KDE))
        rows = idle.batches(config, pairs)
        self.assertEqual([(d, p, len(names)) for d, p, names in rows],
                         [('kde', 'appimage', idle.BATCH), ('mint', 'ubuntu24.04', idle.BATCH), ('kde', 'appimage', 1), ('mint', 'ubuntu24.04', 1)])


class Room(unittest.TestCase):
    def setUp(self):
        self.lab = SimpleNamespace(KUBECTL=['agent'], jobs={'one', 'two', 'three'})
        self.guard = idle.Guard(self.lab, time.monotonic() + 100, time.monotonic() + 200)
        self.guard.given_up = {name: threading.Event() for name in ('one', 'two', 'three')}
        self.guard.begun = dict.fromkeys(self.guard.given_up, time.monotonic())
        self.guard.on = dict(one='lab1', two='lab2')
        self.runs, self.nodes, self.scheduled, self.answers = [], [node('lab1'), node('lab2')], [], True
        self.kubectl = self.enterContext(patch.object(idle.subprocess, 'run', side_effect=self.delete))

    def delete(self, command, **options):
        self.assertEqual(command[:2], ['agent', 'delete'])
        self.assertLess(options['timeout'], 60)
        if not self.answers:
            raise idle.subprocess.CalledProcessError(1, 'kubectl')

    def look(self):
        def listed(*command):
            if command[0] == 'agent':
                own = [p['metadata']['labels']['job-name'] for p in self.runs if p['kind'] == 'Pod']
                known = [j['metadata']['name'] for j in self.runs if j['kind'] == 'Job']
                return self.runs + [job(name) for name in own if name not in known]
            return self.nodes if 'nodes' in command else self.scheduled
        with patch.object(idle, 'listed', listed):
            self.guard.look()
        self.kubectl.assert_not_called()
        self.guard.sweep()
        self.assertLessEqual(self.kubectl.call_count, 1)    # one that hangs must not hold up the others
        self.kubectl.reset_mock()
        return {'one', 'two', 'three'} - self.lab.jobs

    def test_leaves_only_the_machine_of_a_build(self):
        self.runs = [pod('one', 'lab1', queue='idle'), pod('two', 'lab2', queue='idle'), pod('person', 'lab1', run='desktop'),
                     pod('build', 'lab1', run='build'), pod('done', 'lab2', 'Succeeded', run='build'), pod('later', run='build', phase='Pending')]
        self.assertEqual(self.look(), {'one'})
        self.assertEqual(self.guard.away, {'one'})
        self.assertIsNone(self.guard.over)

    def test_leaves_a_quiet_machine_and_keeps_out_of_other_marks(self):
        self.nodes = [node('lab1', 'other/mark'), node('lab2', 'lab.put.gd/quiet')]
        self.runs = [pod('one', 'lab1', queue='idle'), pod('two', 'lab2', queue='idle')]
        self.assertEqual(self.look(), {'two'})

    def choices(self, count=9):
        """The machines that COUNT desktops get, one after the other."""
        chosen = []
        for thread in range(count):
            with patch.object(idle.threading, 'get_ident', return_value=thread):
                chosen.append(self.guard.choose())
        self.guard.chosen.clear()
        return [node for node in chosen if node]

    def test_a_desktop_starts_only_where_there_is_room_to_spare(self):
        self.nodes = [node('lab1', cpu='4', memory='16Gi')]
        for others, places in (([], 2), ([pod('person', 'lab1', cpu='1750m')], 1), ([pod('person', 'lab1', cpu='2')], 0),
                               ([pod('unit', 'lab1', memory='11Gi')], 1), ([pod('unit', 'lab1', memory='11500Mi')], 0),
                               ([pod('done', 'lab1', 'Succeeded', cpu='4')], 2),
                               ([pod('elsewhere', 'lab2', cpu='4'), pod('later', cpu='4', phase='Pending')], 2),
                               ([pod('one', 'lab1', queue='idle')], 2)):     # its own ones count from the choice on, not twice
            with self.subTest(others=[p['metadata']['name'] for p in others]):
                self.runs = others
                self.look()
                self.assertEqual(self.choices(), ['lab1'] * places)

    def test_takes_the_machine_with_the_most_room_and_none_that_is_kept_free(self):
        self.nodes = [node('lab1', cpu='6'), node('lab2', cpu='8'), node('lab3', 'node-role.kubernetes.io/control-plane'),
                      node('lab4', 'lab.put.gd/quiet'), node('lab5', gpu='0'), node('lab6')]
        self.nodes[-1]['spec']['unschedulable'] = True
        self.look()
        self.assertEqual(self.choices(5), ['lab2', 'lab2', 'lab1', 'lab2', 'lab1'])

    def test_leaves_the_last_place_at_the_graphics_chip_to_others(self):
        self.nodes = [node('lab1', gpu='8')]
        for others, places in ((0, 7), (6, 1), (7, 0)):
            with self.subTest(others=others):
                self.runs = [pod(f'person{n}', 'lab1') for n in range(others)]
                for person in self.runs:
                    person['spec']['containers'][0]['resources']['requests']['lab.put.gd/gpu'] = 1
                self.look()
                self.assertEqual(self.choices(), ['lab1'] * places)

    def test_a_number_it_cannot_read_costs_only_that_machine(self):
        for unread in ('2Pi', 'x', ''):
            with self.subTest(unread=unread):
                self.runs = [pod('strange', 'lab1', memory=unread)]
                self.look()
                self.assertEqual(set(self.guard.free), {'lab2'})

    def test_one_that_could_not_be_deleted_still_takes_its_room(self):
        self.nodes, self.answers = [node('lab1', cpu='3')], False
        self.runs = [pod('one', 'lab1', queue='idle')]
        self.guard.remove('one')
        self.kubectl.reset_mock()
        self.look()
        self.assertEqual(self.choices(), [])

    def test_a_machine_that_needed_room_rests_from_the_queue(self):
        self.runs = [job('one', EVICTED), pod('build', 'lab2', run='build')]
        self.look()
        self.assertEqual(self.choices(1), [])
        self.runs = []
        self.look()
        self.assertEqual(self.choices(1), [])       # the build is over, but the next one may come
        self.guard.needed['lab1'] -= idle.AGAIN
        self.assertEqual(self.choices(1), ['lab1'])
        self.guard.needed['lab2'] -= idle.AGAIN
        self.assertEqual(set(self.choices(2)), {'lab1', 'lab2'})

    def test_one_that_finds_its_place_taken_does_not_wait_for_it(self):
        self.runs = [pod('one', queue='idle', phase='Pending'), pod('two', 'lab2', queue='idle', phase='Pending'), job('three')]
        self.assertEqual(self.look(), set())
        self.guard.begun = dict.fromkeys(self.guard.begun, time.monotonic() - idle.UNPLACED - 1)
        self.guard.placed.add('three')
        self.assertEqual(self.look(), {'one'})      # `two` has its place and fetches its image
        self.assertEqual(set(self.guard.needed), {'lab1'})

    def test_one_without_a_place_leaves_at_once_when_its_machine_is_taken(self):
        self.runs = [pod('one', queue='idle', phase='Pending'), pod('two', queue='idle', phase='Pending'), pod('build', 'lab1', run='build')]
        self.assertEqual(self.look(), {'one'})

    def test_asks_for_what_the_chart_asks_for(self):
        chart = (Path(idle.__file__).parents[1] / 'charts/desktop/templates/desktop.yaml').read_text()
        self.assertIn('requests: { cpu: "1", memory: {{ if $scratch }}{{ add 2048 $mib }}Mi{{ else }}2Gi{{ end }}, lab.put.gd/gpu: 1, lab.put.gd/fuse: 1 }', chart)
        self.assertEqual(idle.DESKTOP, {'cpu': 1, 'memory': idle.amount('2Gi'), 'lab.put.gd/gpu': 1, 'lab.put.gd/fuse': 1})
        self.assertEqual([idle.amount(v) for v in ('250m', '1.5', '2048Mi', '1e3', 4)], [.25, 1.5, 2 * idle.GIB, 1000, 4])

    def test_a_scheduled_run_or_the_end_clears_everything(self):
        self.runs = [pod('one', 'lab1', queue='idle'), pod('two', queue='idle', phase='Pending'), pod('stranger', 'lab1', queue='idle'),
                     job('three')]  # its pod isn't there yet
        self.scheduled = [pod('nightly', 'lab3', 'Succeeded')]
        self.assertEqual(self.look(), set())
        self.scheduled = [pod('matrix', 'lab3')]
        self.assertEqual(self.look(), {'one', 'two', 'three'})
        self.assertIn('scheduled', self.guard.over)
        self.assertNotIn('stranger', self.guard.away)
        self.setUp()
        self.runs = [pod('one', 'lab1', queue='idle')]
        self.guard.ends = 0
        self.assertEqual(self.look(), {'one'})

    def test_late_ones_without_a_place_are_given_up(self):
        self.runs = [pod('one', 'lab1', queue='idle'), pod('two', queue='idle', phase='Pending'), job('three')]
        self.guard.placed.add('three')  # it ran, and its job ends in a moment
        self.assertEqual(self.look(), set())
        self.guard.starts = 0
        self.assertEqual(self.look(), {'two'})
        self.assertTrue(self.guard.given_up['two'].is_set())

    def test_a_job_whose_pod_was_taken_away_is_not_waited_for(self):
        self.runs = [job('one', ('FailureTarget', 'PodFailurePolicy'), ('Failed', 'PodFailurePolicy')), job('two', ('Failed', 'DeadlineExceeded')),
                     job('three'), job('person', ('Failed', 'PodFailurePolicy'))]
        self.look()
        self.assertEqual(self.guard.away, {'one'})
        self.assertEqual([self.guard.given_up[n].is_set() for n in ('one', 'two', 'three')], [True, True, False])

    def test_deletes_again_what_it_could_not_delete(self):
        self.answers = False
        self.guard.remove('one')
        self.assertIn('one', self.lab.jobs)
        self.guard.sweep()
        self.assertIn('one', self.lab.jobs)
        self.answers = True
        self.guard.sweep()
        self.assertEqual((self.lab.jobs, self.guard.unwanted), ({'two', 'three'}, set()))

    def test_the_watch_survives_any_error_and_ends_the_round_when_the_cluster_does_not_answer(self):
        self.answers = False
        self.guard.done = Mock(wait=Mock(side_effect=[False, False, False, True]))
        with patch.object(idle, 'listed', side_effect=RuntimeError):
            self.guard.run()
            self.assertIsNone(self.guard.over)
            self.guard.done.wait.side_effect = [False, True]
            self.guard.seen = 0
            self.guard.run()
        self.assertIn('not answer', self.guard.over)
        self.assertEqual(self.guard.away, {'one', 'two', 'three'})
        self.answers = True
        self.guard.done.wait.side_effect = [False, True]
        with patch.object(self.guard, 'look'):
            self.guard.run()
        self.assertFalse(self.lab.jobs)


class Round(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(idle, 'STATE', self.root / 'idle'))
        self.enterContext(patch.object(idle, 'LOOK', 0.01))
        self.enterContext(patch.object(idle, 'AGAIN', 0))    # there is only one machine here
        (self.root / 'idle').mkdir()
        self.fate, self.started, self.condition = {}, [], ('Failed', 'BackoffLimitExceeded')
        self.lab = SimpleNamespace(
            KUBECTL=['agent'], jobs=set(), LOGS=None, LAB=self.root, Failed=RuntimeError, start=self.start, pod=self.pod,
            follow=self.follow, Harness=Mock(return_value=SimpleNamespace(commit='a' * 40)), checks=self.checks,
            remove=Mock(side_effect=AssertionError), run=lambda *a, **k: json.dumps(job('x', *[self.condition] if self.condition else [])),
            CONFIG=dict(nightly=[], desktops={'mint': dict(checks=MINT, package='ubuntu24.04'), 'kde': dict(checks=KDE, package='fedora45')}))
        self.published, self.staged = Mock(), Mock(return_value='record')
        modules = dict(
            map_publish=SimpleNamespace(publish=self.published, stage=self.staged, flush=Mock(), TransportError=ConnectionError,
                                        dispatch=lambda c, d, p, n, t: SimpleNamespace(requested=tuple(n), run=None, archive_sha256=None, termination=None, rejection=None)),
            suite_plan=SimpleNamespace(_pool=lambda profile: ['a.one', 'a.two']))
        self.inventory = inventory = dict(checks=[dict(check=c, results={p: dict(status='never_run') for p in (MINT, KDE)})
                                                  for c in ('a.one', 'a.two')])
        surface_map = SimpleNamespace(coverage_inventory=SimpleNamespace(build_inventory=lambda *a: inventory),
                                      evidence_results=SimpleNamespace(fetch=Mock()))
        self.enterContext(patch.dict(sys.modules, {**modules, 'tools': Mock(), 'tools.lab': Mock(), 'tools.lab.surface_map': surface_map}))
        self.enterContext(patch.object(idle.matrix, 'sync'))
        self.enterContext(patch.object(idle.matrix, 'audit', return_value=None))
        self.enterContext(patch.object(idle.failures, 'keep', return_value='pictures'))
        self.enterContext(patch.object(idle, 'listed', side_effect=lambda *command: [node('lab1')] if 'nodes' in command else []))
        self.enterContext(patch.object(idle.subprocess, 'run'))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def start(self, name, chart, values):
        self.lab.jobs.add(name)
        self.started.append((name, chart, values))

    def pod(self, name, what, cancelled=None):
        self.assertFalse(cancelled.is_set())
        return name + '-x'

    def follow(self, name, log, line_seen):
        """The end of a desktop: 'passed' and 'failed' deliver results, 'lost' breaks off in the middle of that."""
        fate = self.fate.get(name.removeprefix('checks-'), 'passed')
        line_seen('RESULTS x {"results": []}')     # a desktop can print this too
        line_seen('RESULTS of a check')
        if fate in ('passed', 'failed', 'stopped after its results'):
            line_seen('RESULTS id ' + json.dumps(dict(results=[dict(recipe='a.one', result='passed' if fate == 'passed' else 'failed')])))
        if fate == 'lost':
            raise RuntimeError('copying results from kde failed')
        return fate in ('passed', 'stopped', 'stopped after its results')

    def checks(self, source, desktop, version, recipes, package, chosen, minutes, *, delivery):
        name = 'checks-' + desktop
        self.lab.start(name, 'desktop', dict(image='x'))
        where = self.lab.pod(name, desktop)
        fate = self.fate.get(desktop, 'passed')
        if fate == 'broken':
            raise RuntimeError('kubectl exec')
        try:
            self.assertEqual(where, name + '-x')
            passed = self.lab.follow(name, None, lambda line: line.startswith('RESULTS id ') and setattr(delivery, 'archive_sha256', 'f' * 64))
            if passed and fate != 'passed':
                raise RuntimeError('No results, or they disagree')
            if fate == 'ended':
                return [dict(recipe=recipes, result='couldnt-run', reason='private')]
            delivery.run = self.root / 'run' / name
            delivery.run.mkdir(parents=True)
            return [dict(recipe=r, result=fate, folder=str(self.root), reason='private') for r in recipes.split(',')]
        finally:
            self.lab.remove(name)

    def round(self, publish=True, desktops=2):
        before = self.lab.start, self.lab.pod, self.lab.follow
        idle.run(self.lab, None, TAG, time.monotonic() + idle.STARTS + idle.FINISH, desktops, publish)
        self.assertEqual((self.lab.start, self.lab.pod, self.lab.follow), before)
        self.assertFalse(self.lab.jobs)
        return json.loads((idle.STATE / 'tried.json').read_text())

    def test_a_finished_round_is_published_once_and_remembered(self):
        self.fate['kde'] = 'failed'
        tried = self.round()
        self.published.assert_called_once()
        self.assertEqual(len(self.published.call_args.args[1]), 2)
        self.assertEqual(set(tried), {f'{p} {c}' for p in (MINT, KDE) for c in ('a.one', 'a.two')})
        self.assertIn('failed: a.one', self.output.getvalue())
        self.assertNotIn('private', self.output.getvalue())
        for _, chart, values in self.started:
            self.assertEqual((chart, values['image'], values['node']), ('desktop', 'x', 'lab1'))
            self.assertTrue(60 <= values['idle'] <= idle.STARTS + idle.FINISH + 60)

    def again(self, **fate):
        """One more round, with a fresh output, published records and results folder."""
        shutil.rmtree(self.root / 'run', ignore_errors=True)
        self.published.reset_mock()
        self.output.seek(0), self.output.truncate()
        self.fate.update(fate)
        return self.round()

    def test_what_passed_before_and_fails_runs_once_more_in_a_record_of_its_own(self):
        cells = self.inventory['checks'][0]['results']
        cells[KDE] = dict(status='passed', build=OLD, at='2026-12-30T10:00:00Z')
        self.fate['kde'] = 'failed'
        self.round()
        self.published.assert_called_once()
        self.assertIn('failed now, runs once more in the next round: a.one on ' + KDE, self.output.getvalue())
        self.assertNotIn('next round: a.two', self.output.getvalue())
        cells[KDE] = dict(status='failed_unexplained', build=TAG, at='2026-12-31T02:00:00Z')
        self.condition = EVICTED
        self.assertTrue(self.again(kde='ended')[KDE + ' a.one']['again'])       # it made room, so it is still due
        self.published.assert_not_called()
        self.assertNotIn('Second run', self.output.getvalue())
        self.condition = ('Failed', 'BackoffLimitExceeded')
        self.assertNotIn('again', self.again(kde='failed')[KDE + ' a.one'])
        self.assertEqual([d.requested for d in self.published.call_args.args[1]], [('a.one',)])
        self.assertIn(f'Second run of a.one on {KDE}: failed\n', self.output.getvalue())
        self.again()
        self.published.assert_not_called()

    def test_the_second_run_starts_before_everything_else(self):
        self.lab.CONFIG['desktops']['kde']['checks'] = MINT + '-2'     # sorts behind Mint
        for check in self.inventory['checks']:
            check['results'] = {MINT: dict(status='never_run'), MINT + '-2': dict(status='failed_unexplained', build=TAG, at='2026-12-31T01:00:00Z')}
        with patch.object(sys.modules['suite_plan'], '_pool', lambda profile: ['a.one', 'a.two']):
            for due, first in (({}, 'checks-mint'), ({MINT + '-2 a.two': dict(at='2026-12-31T02:00:00Z', build=TAG, again=True)}, 'checks-kde')):
                (idle.STATE / 'tried.json').write_text(json.dumps(due))
                self.started.clear()
                shutil.rmtree(self.root / 'run', ignore_errors=True)
                self.round(desktops=1)
                self.assertEqual(self.started[0][0], first)

    def test_says_how_the_second_run_ended(self):
        def refuse(work, items, source):
            items[0].rejection = 'evidence'
        for cell in (dict(status='passed', build=OLD, at='2026-12-30T10:00:00Z'), dict(status='failed_unexplained', build=TAG, at='2026-12-31T01:50:00Z')):
            self.inventory['checks'][0]['results'] = {KDE: cell}
            self.inventory['checks'][1]['results'] = {}
            for fate, publish, how in (('passed', None, 'passed'), ('failed', None, 'failed'), ('couldnt-run', None, 'gave no result'),
                                       ('passed', refuse, 'passed, but this was not published'), ('failed', refuse, 'failed, but this was not published'),
                                       ('passed', ValueError, 'passed, but this was not published'), ('passed', ConnectionError, 'passed')):
                with self.subTest(fate=fate, publish=publish, cell=cell['status']):
                    (idle.STATE / 'tried.json').write_text(json.dumps({KDE + ' a.one': dict(at='2026-12-31T02:00:00Z', build=TAG, again=True)}))
                    self.published.side_effect = publish
                    with self.assertRaises(publish) if isinstance(publish, type) else contextlib.nullcontext():
                        self.again(kde=fate)
                    self.assertNotIn('again', json.loads((idle.STATE / 'tried.json').read_text())[KDE + ' a.one'])
                    self.assertIn(f'Second run of a.one on {KDE}: {how}\n', self.output.getvalue())
        # Nothing to publish, and its desktop was refused as well.
        (idle.STATE / 'tried.json').write_text(json.dumps({KDE + ' a.one': dict(at='2026-12-31T02:00:00Z', build=TAG, again=True)}))
        dispatch = sys.modules['map_publish'].dispatch
        with patch.object(sys.modules['map_publish'], 'dispatch', lambda *a: SimpleNamespace(**{**vars(dispatch(*a)), 'rejection': 'missing'})):
            self.again(kde='couldnt-run')
        self.assertIn(f'Second run of a.one on {KDE}: gave no result\n', self.output.getvalue())

    def test_an_evicted_desktop_leaves_no_result_and_keeps_its_place(self):
        self.condition = EVICTED
        self.fate['kde'] = 'ended'
        tried = self.round()
        self.assertEqual(set(tried), {MINT + ' a.one', MINT + ' a.two'})
        self.assertEqual([d.run for d in self.published.call_args.args[1]], [self.root / 'run' / 'checks-mint'])
        self.assertIn('kde on lab1: made room, its 2 checks stay in the queue', self.output.getvalue())
        self.assertIn('0 failed, 0 without a result', self.output.getvalue())

    def test_a_desktop_that_was_told_to_stop_keeps_its_place_however_far_it_came(self):
        # (what became of it, what its job says)
        for fate, condition in (('stopped', None), ('stopped after its results', None), ('lost', EVICTED), ('lost', ('Complete', 'CompletionsReached')),
                                ('broken', EVICTED), ('broken', ('Complete', 'CompletionsReached')), ('failed', EVICTED)):
            with self.subTest(fate=fate, condition=condition):
                self.fate['kde'], self.condition = fate, condition
                (idle.STATE / 'tried.json').unlink(missing_ok=True)
                idle.shutil.rmtree(self.root / 'run', ignore_errors=True)
                self.assertEqual(set(self.round()), {MINT + ' a.one', MINT + ' a.two'})
                self.assertEqual([d.requested for d in self.published.call_args.args[1]], [('a.one', 'a.two')])
                self.assertEqual([p.name for p in (self.root / 'run').iterdir()], ['checks-mint'])  # or the publisher refuses all

    def test_a_desktop_that_ends_by_itself_goes_to_the_back(self):
        for fate in ('ended', 'lost', 'broken'):
            with self.subTest(fate=fate):
                self.fate['kde'] = fate
                (idle.STATE / 'tried.json').unlink(missing_ok=True)
                idle.shutil.rmtree(self.root / 'run', ignore_errors=True)
                self.assertIn(KDE + ' a.one', self.round())
        self.assertIn('kde on lab1: 0 passed, 0 failed, 2 without a result', self.output.getvalue())

    def test_nothing_starts_once_the_round_is_over_even_if_it_had_its_turn(self):
        checks = self.lab.checks

        def slow(*args, **options):
            self.guard.over = 'its time is up'
            return checks(*args, **options)
        self.lab.checks = slow
        made = idle.Guard
        with patch.object(idle, 'Guard', side_effect=lambda *a: setattr(self, 'guard', made(*a)) or self.guard):
            self.assertEqual(self.round(), {})
        self.assertFalse(self.started)

    def test_waits_for_room_and_says_which_machine_it_was(self):
        self.fate['kde'], self.condition, looks, starts, start = 'ended', EVICTED, [], [], self.lab.start

        def listed(*command):
            if 'nodes' not in command:
                return []
            looks.append(1)
            return [node('lab7', *['lab.put.gd/quiet'] if len(looks) < 3 else [])]
        self.lab.start = lambda *args: starts.append(len(looks)) or start(*args)
        with patch.object(idle, 'listed', side_effect=listed):
            self.round()
        self.assertEqual(len(starts), 2)
        self.assertGreaterEqual(min(starts), 3)
        self.assertEqual({values['node'] for _, _, values in self.started}, {'lab7'})
        self.assertIn('kde on lab7: made room, its 2 checks stay in the queue\n', self.output.getvalue())
        self.assertIn('mint on lab7: 2 passed, 0 failed, 0 without a result\n', self.output.getvalue())

    def test_the_next_desktop_takes_the_room_of_the_one_before(self):
        only_one = node('lab1', cpu='4', memory='6Gi')
        with patch.object(idle, 'listed', side_effect=lambda *command: [only_one] if 'nodes' in command else []), patch.object(idle, 'STARTS', 2):
            self.assertEqual(len(self.round()), 4)
        self.assertEqual(len(self.started), 2)

    def test_a_round_without_room_ends_with_no_desktop(self):
        with patch.object(idle, 'listed', return_value=[]), patch.object(idle, 'STARTS', .1):
            self.assertEqual(self.round(), {})
        self.assertFalse(self.started)

    def test_a_desktop_that_starts_a_second_time_keeps_its_waiting_place(self):
        checks, pod, seen = self.lab.checks, self.lab.pod, []

        def unwatched(name, desktop, *args):
            seen.append(name)
            time.sleep(.05)     # long enough for the other one, if it could
            if 'first' in name:
                raise self.lab.Failed('the container beside it does not start')
            return pod(name, desktop, *args)

        def twice(source, desktop, *args, **options):
            self.lab.start('checks-first-' + desktop, 'desktop', dict(image='x'))
            with self.assertRaisesRegex(self.lab.Failed, 'beside it'):
                self.lab.pod('checks-first-' + desktop, desktop)
            self.lab.remove('checks-first-' + desktop)
            time.sleep(.05)
            return checks(source, desktop, *args, **options)
        self.lab.checks, self.lab.pod = twice, unwatched
        with patch.object(idle, 'WAITING', 1), patch.object(idle.threading, 'Semaphore', threading.BoundedSemaphore):  # refuses one too many
            self.assertEqual(len(self.round()), 4)
        self.assertEqual(len(self.started), 4)
        one, other = seen[0].removeprefix('checks-first-'), seen[2].removeprefix('checks-first-')
        self.assertEqual({one, other}, {'kde', 'mint'})
        self.assertEqual(seen, ['checks-first-' + one, 'checks-' + one, 'checks-first-' + other, 'checks-' + other])
        self.assertNotIn('without a result (', self.output.getvalue())

    def test_says_when_a_desktop_could_not_be_removed(self):
        with patch.object(idle.subprocess, 'run', side_effect=OSError):
            idle.run(self.lab, None, TAG, time.monotonic() + 7200, 2, True)
        self.assertIn('Could not remove 2 desktops', self.output.getvalue())

    def test_a_trial_publishes_nothing(self):
        self.round(publish=False)
        self.published.assert_not_called()
        self.staged.assert_called_once()

    def test_a_failed_publication_ends_the_job_but_keeps_the_state(self):
        self.published.side_effect = ValueError('no')
        with self.assertRaises(ValueError):
            self.round()
        self.assertEqual(len(json.loads((idle.STATE / 'tried.json').read_text())), 4)

    def test_nothing_starts_when_the_round_is_over(self):
        with patch.object(idle.Guard, 'look', lambda guard: setattr(guard, 'over', 'a scheduled run needs the machines')):
            self.assertEqual(self.round(), {})
        self.assertFalse(self.started)
        self.published.assert_not_called()

    def test_more_desktops_than_waiting_places_all_get_their_turn(self):
        with patch.object(idle, 'BATCH', 1), patch.object(idle, 'WAITING', 1):
            self.assertEqual(len(self.round(desktops=4)), 4)
        self.assertEqual(len(self.started), 4)


class Start(unittest.TestCase):
    def test_only_the_cronjob_and_only_outside_closed_times(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit):
            idle.main(None, None, None)
        state = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'idle'
        self.enterContext(patch.object(idle, 'STATE', state))
        for left, there, word in ((1200, [], 'Closed'), (7200, [pod('matrix')], 'scheduled')):
            with patch.dict(os.environ, NIGHTLY=str(idle.STATE), IDLE_DESKTOPS='4'), patch.object(idle, 'left', return_value=left), \
                    patch.object(idle, 'listed', return_value=there), \
                    patch.object(idle, 'run') as run, contextlib.redirect_stdout(io.StringIO()) as told:
                idle.main(None, None, None)
            run.assert_not_called()
            self.assertIn(word, told.getvalue())

    def test_a_failed_sdk_costs_the_round_nothing_and_a_short_one_makes_none(self):
        self.enterContext(patch.object(idle, 'STATE', Path(self.enterContext(tempfile.TemporaryDirectory()))))
        putgd = SimpleNamespace(TAG=re.compile('.*'))
        for left, made, word in ((7200, ValueError('http://machine'), 'ValueError'), (7200, ['New AWS SDK'], 'New AWS SDK'), (3600, None, '')):
            with patch.dict(os.environ, NIGHTLY=str(idle.STATE), IDLE_DESKTOPS='4'), patch.object(idle, 'left', return_value=left), \
                    patch.object(idle, 'listed', return_value=[]), patch.object(idle.signal, 'signal'), patch.object(idle.signal, 'alarm'), \
                    patch.object(idle.sdk, 'refresh', side_effect=made) as refresh, \
                    patch.object(idle, 'run') as run, contextlib.redirect_stdout(io.StringIO()) as told:
                began = time.monotonic()
                idle.main(None, lambda: TAG[1:], putgd)
            # The time for the SDK is part of the round: Kubernetes ends the whole job after two hours.
            self.assertAlmostEqual(run.call_args.args[3] - began, min(left - idle.PUBLISH, 5400), delta=5)
            self.assertEqual(refresh.called, made is not None)
            self.assertIn(word, told.getvalue())
            self.assertNotIn('machine', told.getvalue())
        self.assertIn('machine', (idle.STATE / 'sdk-error.txt').read_text())

    def test_an_error_keeps_its_text_to_itself(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'idle'
        with patch.object(idle, 'STATE', state), patch.dict(os.environ, NIGHTLY=str(state), IDLE_DESKTOPS='4'), \
                patch.object(idle, 'left', return_value=7200), patch.object(idle, 'listed', return_value=[]), \
                patch.object(idle.signal, 'signal'), patch.object(idle.signal, 'alarm'), self.assertRaises(SystemExit) as end:
            idle.main(None, Mock(side_effect=ValueError('http://machine')), None)
        self.assertIn('ValueError', str(end.exception))
        self.assertNotIn('machine', str(end.exception))
        self.assertIn('machine', (state / 'error.txt').read_text())


if __name__ == '__main__':
    unittest.main()
