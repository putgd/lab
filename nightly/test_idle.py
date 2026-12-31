"""Offline tests of the idle queue. No cluster, release service or publisher access."""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import idle

TAG = 'v26.1231.12657-nightly'
OLD = 'v26.1230.12563-nightly'
MINT, KDE = 'mint-cinnamon-x11', 'fedora45-kde-wayland'


def at(clock):
    return datetime.datetime.fromisoformat(f'2026-12-31T{clock}+00:00')


def pod(job, node=None, phase='Running', **labels):
    return dict(kind='Pod', metadata=dict(name=job + '-x', labels={'job-name': job, **{'lab.put.gd/' + k: v for k, v in labels.items()}}),
                spec=dict(nodeName=node) if node else {}, status=dict(phase=phase))


def job(name, *conditions):
    return dict(kind='Job', metadata=dict(name=name), status=dict(conditions=[dict(type=t, reason=r, status='True') for t, r in conditions]))


def node(name, *taints):
    return dict(metadata=dict(name=name), spec=dict(taints=[dict(key=t) for t in taints]) if taints else {})


class Order(unittest.TestCase):
    def test_closed_times(self):
        for clock, seconds in (('12:14:00', 60), ('12:15:00', 0), ('13:29:59', 0), ('13:30:00', 285 * 60),
                               ('18:15:00', 0), ('20:39:59', 0), ('20:40:00', 935 * 60), ('00:15:00', 720 * 60)):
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
        self.lab = SimpleNamespace(KUBECTL=['agent'], jobs=set(), remove=Mock())
        self.guard = idle.Guard(self.lab, time.monotonic() + 100, time.monotonic() + 200)
        self.guard.given_up = {name: threading.Event() for name in ('one', 'two', 'three')}
        self.runs, self.nodes, self.scheduled = [], [node('lab1'), node('lab2')], []

    def look(self):
        def listed(*command):
            if command[0] == 'agent':
                return self.runs
            return self.nodes if 'nodes' in command else self.scheduled
        with patch.object(idle, 'listed', listed):
            self.guard.look()
        return {name for call in self.lab.remove.call_args_list for name in call.args}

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

    def test_a_scheduled_run_or_the_end_clears_everything(self):
        self.runs = [pod('one', 'lab1', queue='idle'), pod('two', queue='idle', phase='Pending'), pod('stranger', 'lab1', queue='idle')]
        self.scheduled = [pod('nightly', 'lab3', 'Succeeded')]
        self.assertEqual(self.look(), set())
        self.scheduled = [pod('matrix', 'lab3')]
        self.assertEqual(self.look(), {'one', 'two'})
        self.assertIn('scheduled', self.guard.over)
        self.setUp()
        self.runs = [pod('one', 'lab1', queue='idle')]
        self.guard.ends = 0
        self.assertEqual(self.look(), {'one'})

    def test_late_ones_without_a_place_are_given_up(self):
        self.runs = [pod('one', 'lab1', queue='idle'), pod('two', queue='idle', phase='Pending')]
        self.assertEqual(self.look(), set())
        self.guard.starts = 0
        self.assertEqual(self.look(), {'two'})
        self.assertTrue(self.guard.given_up['two'].is_set())

    def test_a_job_whose_pod_was_taken_away_is_not_waited_for(self):
        self.runs = [job('one', ('Failed', 'PodFailurePolicy')), job('two', ('Failed', 'DeadlineExceeded')), job('three'),
                     job('person', ('Failed', 'PodFailurePolicy'))]
        self.look()
        self.assertEqual(self.guard.away, {'one'})
        self.assertEqual([self.guard.given_up[n].is_set() for n in ('one', 'two', 'three')], [True, True, False])

    def test_success_without_results_means_that_it_was_told_to_stop(self):
        self.runs = [job('one', ('SuccessCriteriaMet', 'CompletionsReached'), ('Complete', 'CompletionsReached')), job('two', ('Failed', 'BackoffLimitExceeded'))]
        self.look()
        self.assertTrue(self.guard.given_up['one'].is_set())
        self.assertTrue(self.guard.made_room('one', False))
        self.assertFalse(self.guard.made_room('one', True))
        self.assertFalse(self.guard.made_room('two', False))

    def test_ends_when_the_cluster_does_not_answer(self):
        self.guard.seen = 0
        self.guard.done = Mock(wait=Mock(side_effect=[False, True]))
        with patch.object(idle, 'listed', side_effect=OSError):
            self.guard.run()
        self.assertIn('not answer', self.guard.over)
        self.assertEqual(self.guard.away, {'one', 'two', 'three'})


class Round(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(idle, 'STATE', self.root / 'idle'))
        self.enterContext(patch.object(idle, 'LOOK', 0.01))
        (self.root / 'idle').mkdir()
        self.fate, self.started, self.condition = {}, [], 'BackoffLimitExceeded'
        self.lab = SimpleNamespace(
            KUBECTL=['agent'], jobs=set(), LOGS=None, LAB=self.root, Failed=RuntimeError, start=self.start, pod=self.pod,
            follow=self.follow, Harness=Mock(return_value=SimpleNamespace(commit='a' * 40)), checks=self.checks,
            remove=lambda *names: self.lab.jobs.difference_update(names), run=lambda *a, **k: json.dumps(job('x', ('Failed', self.condition))),
            CONFIG=dict(nightly=[], desktops={'mint': dict(checks=MINT, package='ubuntu24.04'), 'kde': dict(checks=KDE, package='fedora45')}))
        self.published, self.staged = Mock(), Mock(return_value='record')
        modules = dict(
            map_publish=SimpleNamespace(publish=self.published, stage=self.staged, flush=Mock(), TransportError=ConnectionError,
                                        dispatch=lambda c, d, p, n, t: SimpleNamespace(requested=tuple(n), run=None, announced=False, termination=None, rejection=None)),
            suite_plan=SimpleNamespace(_pool=lambda profile: ['a.one', 'a.two']))
        inventory = dict(checks=[dict(check=c, results={p: dict(status='never_run') for p in (MINT, KDE)}) for c in ('a.one', 'a.two')])
        surface_map = SimpleNamespace(coverage_inventory=SimpleNamespace(build_inventory=lambda *a: inventory),
                                      evidence_results=SimpleNamespace(fetch=Mock()))
        self.enterContext(patch.dict(sys.modules, {**modules, 'tools': Mock(), 'tools.lab': Mock(), 'tools.lab.surface_map': surface_map}))
        self.enterContext(patch.object(idle.matrix, 'sync'))
        self.enterContext(patch.object(idle.matrix, 'audit', return_value=None))
        self.enterContext(patch.object(idle.failures, 'keep', return_value='pictures'))
        self.enterContext(patch.object(idle, 'listed', return_value=[]))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def start(self, name, chart, values):
        self.lab.jobs.add(name)
        self.started.append((name, chart, values))

    def pod(self, name, what, cancelled=None):
        self.assertFalse(cancelled.is_set())
        return name + '-x'

    def follow(self, name, log, line_seen):
        return self.fate.get(name.removeprefix('checks-')) != 'ended'

    def checks(self, source, desktop, version, recipes, package, chosen, minutes, *, delivery):
        name = 'checks-' + desktop
        self.lab.start(name, 'desktop', dict(image='x'))
        where = self.lab.pod(name, desktop)
        fate = self.fate.get(desktop, 'passed')
        if fate == 'broken':
            raise RuntimeError('kubectl exec')
        self.assertEqual(where, name + '-x')
        if not self.lab.follow(name, None, None):
            self.lab.remove(name)
            return [dict(recipe=recipes, result='couldnt-run', reason='private')]
        if fate in ('stopped', 'lost'):
            delivery.announced = fate == 'lost'
            self.lab.remove(name)
            raise RuntimeError('No results')
        delivery.run = self.root
        self.lab.remove(name)
        return [dict(recipe=r, result=fate, folder=str(self.root), reason='private') for r in recipes.split(',')]

    def round(self, publish=True, desktops=2):
        before = self.lab.start, self.lab.pod, self.lab.follow
        idle.run(self.lab, None, TAG, 7200, desktops, publish)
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
            self.assertEqual((chart, values['image']), ('desktop', 'x'))
            self.assertTrue(60 <= values['idle'] <= idle.STARTS + idle.FINISH + 60)

    def test_an_evicted_desktop_leaves_no_result_and_keeps_its_place(self):
        self.condition = 'PodFailurePolicy'
        self.fate['kde'] = 'ended'
        tried = self.round()
        self.assertEqual(set(tried), {MINT + ' a.one', MINT + ' a.two'})
        self.assertEqual([d.run for d in self.published.call_args.args[1]], [self.root])
        self.assertIn('kde: made room, its 2 checks stay in the queue', self.output.getvalue())
        self.assertIn('0 failed, 0 without a result', self.output.getvalue())

    def test_a_desktop_that_was_told_to_stop_and_ended_with_success_keeps_its_place(self):
        self.fate.update(kde='stopped', mint='lost')
        self.assertEqual(set(self.round()), {MINT + ' a.one', MINT + ' a.two'})
        self.assertIn('kde: made room', self.output.getvalue())
        self.assertIn('mint: 0 passed, 0 failed, 2 without a result (worker.', self.output.getvalue())
        self.published.assert_not_called()

    def test_a_desktop_that_ends_by_itself_goes_to_the_back(self):
        self.fate['kde'] = 'ended'
        self.assertIn(KDE + ' a.one', self.round())
        self.assertIn('kde: 0 passed, 0 failed, 2 without a result', self.output.getvalue())

    def test_an_eviction_seen_only_by_the_guard_counts_too(self):
        self.fate.update(kde='broken', mint='broken')

        def listed(*command):
            return [job('checks-kde', ('Failed', 'PodFailurePolicy'))] if command[0] == 'agent' else []
        with patch.object(idle, 'listed', listed), patch.object(idle, 'LOOK', 0.05):
            self.assertEqual(set(self.round()), {MINT + ' a.one', MINT + ' a.two'})
        self.published.assert_not_called()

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
        with patch.dict(os.environ, NIGHTLY=str(idle.STATE), IDLE_DESKTOPS='4'), patch.object(idle, 'left', return_value=1200), \
                patch.object(idle, 'run') as run, contextlib.redirect_stdout(io.StringIO()) as told:
            idle.main(None, None, None)
        run.assert_not_called()
        self.assertIn('Closed', told.getvalue())


if __name__ == '__main__':
    unittest.main()
