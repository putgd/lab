"""Exercise the retry queue without GitHub or cluster credentials."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import map_publish
import matrix
import suite_plan
import test_map_export
from tools.lab import nightly_desktops
from tools.lab.map_suite import api, source


class Publish(unittest.TestCase):
    def setUp(self):
        self.fixture = test_map_export.MapExportTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.queue = self.root / 'pending-map'
        self.enterContext(patch.dict(os.environ, NIGHTLY=str(self.root)))
        self.remote = self.enterContext(patch.object(map_publish.evidence, 'publish_record', return_value='verified'))
        # The old harness fixture uses a synthetic identity without a Git checkout.
        self.identity = getattr(self.fixture, 'identity', dict(commit='b' * 40, files='c' * 64, changed=[]))
        self.pin = self.identity['commit']
        self.harness = SimpleNamespace(commit=self.pin, bundle=b'bundle')
        self.enterContext(patch.object(map_publish, 'reviewed', return_value=self.pin))
        if not hasattr(self.fixture, 'identity'):
            self.enterContext(patch.object(source, 'now', return_value=self.identity))

    def run_folder(self, *args, **kwargs):
        # Both harness fixtures omit the recipe list that the worker supplies.
        run = self.fixture.run_folder(*args, **kwargs)
        path = run / 'run.json'
        plan = json.loads(path.read_bytes())
        plan['recipes'] = [dict(name='review.trim')]
        path.write_text(json.dumps(plan))
        return run

    def delivery(self, run, pin=None, *, requested=('review.trim',)):
        item = map_publish.Delivery(requested)
        item.announced = True
        item.archive_sha256 = 'e' * 64
        item.bind(run.resolve(), self.pin if pin is None else pin, b'bundle')
        return item

    profiles = {'kubuntu': 'kubuntu-kde-wayland', 'debian': 'debian-kde-wayland', 'mint': 'mint-cinnamon-x11'}

    def scheduled(self, dispatch_desktop, *, missing=False, **changes):
        profile = self.profiles[dispatch_desktop]
        config = dict(desktops={dispatch_desktop: dict(checks=profile)})
        item = map_publish.dispatch(config, dispatch_desktop, 'appimage', ['review.trim'], 'v26.1222.9030-nightly')
        item.announced = True
        if not missing:
            changes.setdefault('desktop', profile)
            run = self.run_folder(f'work/{dispatch_desktop}-appimage-abcd/one', **changes)
            item.archive_sha256 = 'e' * 64
            item.bind(run.resolve(), self.pin, self.harness.bundle)
        return item

    def sent(self):
        self.remote.assert_called_once()
        data, = self.remote.call_args.args[2].values()
        self.assertNotIn(b'private runtime', data)
        return json.loads(data)

    def test_announced_transfer_missing_keeps_both_failure_and_blocker(self):
        failed = self.scheduled('kubuntu', result='failed')
        absent = self.scheduled('mint', missing=True)
        blocked = self.scheduled('debian', result='couldnt-run', exit_code=2)
        batch = [failed, absent, blocked]
        map_publish.publish(self.fixture.base / 'work', batch, self.harness)
        doc = self.sent()
        self.assertEqual([r['desktop'] for r in doc['unexplained']], [self.profiles['kubuntu']])
        self.assertEqual([(r['desktop'], r['result']) for r in doc['checks']],
                         [(self.profiles['debian'], 'couldnt-run')])
        self.assertEqual([item.rejection for item in batch], [None, 'missing', None])

    def test_changed_receipt_and_transport_outage_leave_exactly_the_valid_subset(self):
        first, bad, last = [self.scheduled(d) for d in self.profiles]
        receipt = bad.run / 'recipes/review.trim/terminal.json'
        receipt.write_bytes(receipt.read_bytes() + b' ')
        self.remote.side_effect = ConnectionError('private example')
        with self.assertRaises(map_publish.TransportError):
            map_publish.publish(self.fixture.base / 'work', [first, bad, last], self.harness)
        self.assertEqual(bad.rejection, 'receipt')
        record, = self.queue.iterdir()
        self.assertEqual(sorted(p.suffix for p in record.iterdir()), ['.json', '.md'])
        self.assertCountEqual([r['desktop'] for r in self.sent()['checks']],
                              [self.profiles['kubuntu'], self.profiles['mint']])
        self.remote.side_effect = None
        self.assertIsNone(map_publish.flush(self.queue))
        self.assertEqual(self.remote.call_args_list[0], self.remote.call_args_list[1])
        self.assertFalse(list(self.queue.iterdir()))

    def test_same_recipes_cannot_substitute_another_desktop_or_hide_its_failure(self):
        bad = self.scheduled('mint', desktop=self.profiles['kubuntu'])
        good = self.scheduled('kubuntu', result='failed')
        other = self.scheduled('debian')
        map_publish.publish(self.fixture.base / 'work', [bad, good, other], self.harness)
        self.assertEqual(bad.rejection, 'receipt')
        doc = self.sent()
        self.assertEqual([r['desktop'] for r in doc['checks']], [self.profiles['debian']])
        self.assertEqual([r['desktop'] for r in doc['unexplained']], [self.profiles['kubuntu']])

    @staticmethod
    def withhold(run):
        index = run / 'recipes/review.trim/frame-masks.json'
        marker = dict(redacted=True, length=3, present=True)
        index.write_text(json.dumps(dict(frames={'frames/show_secret.png': marker})))

    def test_silent_omission_keeps_sibling_passes_but_matrix_stays_red(self):
        args = SimpleNamespace(scheduled=True, tier='weekly', tag='v26.1222.9030-nightly',
                               seed='123', desktop=None, recipe=[])
        config = dict(registry='fixture', nightly=[], desktops={
            key: dict(checks=profile, package='appimage') for key, profile in self.profiles.items()})

        def worker(source, desktop, version, recipe, package, node, minutes, *, delivery):
            frame = 'frames/show_secret.png' if desktop == 'mint' else 'frames/after.png'
            run = self.run_folder(lab.LOGS / f'{desktop}-appimage-abcd/run',
                                  desktop=self.profiles[desktop], frame=frame)
            if desktop == 'mint':
                self.withhold(run)
            delivery.announced = True
            delivery.archive_sha256 = 'e' * 64
            delivery.bind(run, source.commit, source.bundle)
            return [dict(recipe=recipe, result='passed', folder=str(run.parent))]

        lab = SimpleNamespace(CONFIG=config, LOGS=self.root, Harness=lambda: self.harness,
                              has_image=lambda _: True, checks=worker)
        with (patch.object(suite_plan, 'plan', return_value=['review.trim']),
              patch('matrix_samples.publish') as gallery, contextlib.redirect_stdout(io.StringIO()) as output):
            self.assertFalse(matrix.run(lab, nightly_desktops, args, self.root, time.monotonic() + 5400))
        gallery.assert_not_called()
        raw = (self.root / 'weekly.json').read_bytes()
        self.assertEqual(raw, (self.root / 'weekly-last-failure.json').read_bytes())
        report = json.loads(raw)
        self.assertEqual(report['stage'], 'incomplete')
        rows = {row['desktop']: row for row in report['rows']}
        self.assertEqual([rows[d]['passed'] for d in ('kubuntu', 'mint', 'debian')], [1, 0, 1])
        self.assertEqual(rows['mint']['unverified'], ['review.trim'])
        self.assertEqual(rows['mint']['delivery'], 'not delivered')
        self.assertEqual(rows['mint']['delivery_error'], 'evidence')
        self.assertIn('mint (appimage): not delivered (evidence)', output.getvalue())
        self.assertNotIn('mint (appimage): 1/1', output.getvalue())
        self.assertNotIn('show_secret', output.getvalue() + raw.decode())
        self.assertCountEqual([row['desktop'] for row in self.sent()['checks']],
                              [self.profiles['debian'], self.profiles['kubuntu']])

    def test_withheld_pass_is_not_queued_as_delivered_alongside_failure(self):
        omitted = self.scheduled('mint', frame='frames/show_secret.png')
        self.withhold(omitted.run)
        failed, good = self.scheduled('kubuntu', result='failed'), self.scheduled('debian')
        self.remote.side_effect = ConnectionError('private example')
        with self.assertRaises(map_publish.TransportError):
            map_publish.publish(self.fixture.base / 'work', [omitted, failed, good], self.harness)
        self.assertEqual([item.rejection for item in (omitted, failed, good)], ['evidence', None, None])
        doc = self.sent()
        self.assertEqual([row['desktop'] for row in doc['checks']], [self.profiles['debian']])
        self.assertEqual([row['desktop'] for row in doc['unexplained']], [self.profiles['kubuntu']])

    def test_retry_of_same_pass_cannot_cover_current_omission(self):
        old = self.run_folder('old', desktop=self.profiles['mint'])
        map_publish.export([old], self.queue)
        omitted = self.scheduled('mint', frame='frames/show_secret.png')
        self.withhold(omitted.run)
        good = self.scheduled('debian')
        _, found = map_publish.publish(self.fixture.base / 'work', [omitted, good], self.harness)
        self.assertEqual(self.remote.call_count, 2)
        self.assertEqual([row['desktop'] for group in found.values() for row in group], [self.profiles['debian']])
        self.assertEqual([omitted.rejection, good.rejection], ['evidence', None])

    def test_no_record_when_every_pass_is_withheld(self):
        omitted = self.scheduled('mint', frame='frames/show_secret.png')
        self.withhold(omitted.run)
        with self.assertRaisesRegex(ValueError, 'No eligible'):
            map_publish.publish(self.fixture.base / 'work', [omitted], self.harness)
        self.assertEqual(omitted.rejection, 'evidence')
        self.remote.assert_not_called()

    def test_only_the_exact_public_attempt_can_prove_a_scheduled_pass(self):
        item = self.scheduled('mint')
        _, found = map_publish.publish(self.fixture.base / 'work', [item], self.harness)
        self.assertIsNone(item.rejection)
        row, = next(iter(found.values()))
        for changes in (dict(at='2000-01-01T00:00:00Z'), dict(result='couldnt-run'),
                        dict(commit='f' * 40), dict(build='v26.1222.9031-nightly'),
                        dict(source=dict(row['source'], files='0' * 64)), dict(code='other'),
                        dict(desktop=self.profiles['debian']), dict(package='deb'), dict(scale=125),
                        dict(placement='guest'), dict(recipe='editor.undo'), dict(red=True)):
            with self.subTest(changes=changes):
                item.rejection = None
                map_publish.reconcile([item], {'one': [dict(row, **changes)], 'two': []})
                self.assertEqual(item.rejection, 'evidence')
        item.rejection = None
        map_publish.reconcile([item], {'one': [], 'two': [row, row]})
        self.assertIsNone(item.rejection)
        item.audited = {'review.trim', 'editor.undo'}
        map_publish.reconcile([item], {'one': [row, row]})
        self.assertEqual(item.rejection, 'evidence')

    def test_wrong_dispatch_and_incomplete_bind_cannot_poison_a_sibling(self):
        good = self.scheduled('kubuntu')
        wrong = self.scheduled('mint', missing=True)
        wrong.archive_sha256 = 'e' * 64
        run = self.run_folder('work/mint-appimage-0000/one', desktop=self.profiles['mint'])
        (run / 'run.json').write_text('{"recipes":[{"name":"review.trim","name":"review.trim"}]}')
        wrong.bind(run.resolve(), self.pin, self.harness.bundle)
        broken = self.scheduled('debian', missing=True)
        broken.archive_sha256 = 'e' * 64
        run = self.run_folder('work/debian-appimage-0001/one', desktop=self.profiles['debian'])
        (run / 'results.json').unlink()
        with self.assertRaises(map_publish.ProvenanceError):
            broken.bind(run.resolve(), self.pin, self.harness.bundle)
        map_publish.publish(self.fixture.base / 'work', [broken, good, wrong], self.harness)
        self.assertEqual([wrong.rejection, broken.rejection], ['receipt', 'receipt'])
        self.assertEqual([r['desktop'] for r in self.sent()['checks']], [self.profiles['kubuntu']])

    def test_refused_frame_or_harness_identity_never_enters_queue(self):
        good = self.scheduled('kubuntu')
        frame = self.scheduled('debian')
        (frame.run / 'recipes/review.trim/frames/after.png').write_bytes(b'changed')
        source = self.scheduled('mint', result='failed', source=dict(self.identity, files='d' * 64))
        map_publish.publish(self.fixture.base / 'work', [frame, good, source], self.harness)
        self.assertEqual([frame.rejection, source.rejection], ['evidence', 'evidence'])
        self.assertEqual([r['desktop'] for r in self.sent()['checks']], [self.profiles['kubuntu']])
        self.assertFalse(list(self.queue.iterdir()))

    def test_integrity_errors_do_not_trigger_partial_publication(self):
        first, last = self.scheduled('mint'), self.scheduled('debian')
        work = self.fixture.base / 'work'
        with self.assertRaises(map_publish.ProvenanceError):
            map_publish.publish(work, [first, self.scheduled('mint', missing=True)], self.harness)
        with patch.object(last, 'run', first.run), self.assertRaises(map_publish.ProvenanceError):
            map_publish.publish(work, [first, last], self.harness)
        with patch.object(last, 'bundle_sha256', '0' * 64), self.assertRaises(map_publish.ProvenanceError):
            map_publish.publish(work, [first, last], self.harness)

        def reject_combined(runs, output, *, harness_commits):
            self.assertEqual(harness_commits, {run: self.pin for run in runs})
            if len(runs) > 1:
                raise map_publish.automated.ResultError('combined proof gate')

        with patch.object(map_publish, 'export', reject_combined), self.assertRaises(map_publish.ProvenanceError):
            map_publish.publish(work, [first, last], self.harness)
        self.run_folder('work/unclaimed')
        with self.assertRaises(map_publish.ProvenanceError):
            map_publish.publish(work, [first, last], self.harness)
        self.remote.assert_not_called()
        self.assertFalse(self.queue.exists())

    def test_dispatch_requires_distinct_exact_names(self):
        for names in ([], ['review.*'], ['review.trim', 'review.trim'], ['review.trim,editor.undo']):
            with self.subTest(names=names), self.assertRaises(map_publish.ProvenanceError):
                map_publish.Delivery(names)

    def test_wrong_dispatch_blocks_the_whole_batch_before_export(self):
        good = self.delivery(self.run_folder('first'))
        run = self.run_folder('last', result='failed')
        plan, results = run / 'run.json', run / 'results.json'
        trim, other = 'review.trim', 'editor.undo'
        with patch.object(map_publish, 'export', autospec=True) as export:
            for planned, attempted in [([other], [other]), ([], []), ([trim, other], [trim, other]),
                                       ([trim, trim], [trim, trim]), ([other], [trim]), ([trim], [other]),
                                       ([trim], []), ([trim], [trim, trim])]:
                with self.subTest(planned=planned, attempted=attempted):
                    plan.write_text(json.dumps(dict(recipes=[dict(name=n) for n in planned])))
                    results.write_text(json.dumps(dict(results=[dict(recipe=n, result='failed') for n in attempted])))
                    # Bind after substitution. Every hash matches the worker's files.
                    bad = self.delivery(run)
                    with self.assertRaisesRegex(map_publish.ProvenanceError, 'disagree with dispatch'):
                        map_publish.publish(run.parent, [good, bad], self.harness)
            for malformed in ('{}', '{"recipes":[{"name":"editor.undo","name":"review.trim"}]}'):
                plan.write_text(malformed)
                with self.assertRaisesRegex(map_publish.ProvenanceError, 'Invalid map recipe list'):
                    map_publish.stage(run.parent, [good, self.delivery(run)], self.queue)
            export.assert_not_called()
        self.assertFalse(self.queue.exists())
        self.remote.assert_not_called()

    def test_registry_order_and_blockers_survive_an_unannounced_desktop(self):
        run = self.run_folder()
        names = ['editor.undo', 'review.trim']
        (run / 'run.json').write_text(json.dumps(dict(recipes=[dict(name=n) for n in reversed(names)])))
        rows = [dict(recipe='review.trim', result='failed'), dict(recipe='editor.undo', result='couldnt-run')]
        (run / 'results.json').write_text(json.dumps(dict(results=rows)))
        item = self.delivery(run, requested=names)
        names.clear()
        absent = map_publish.Delivery(['editor.redo'])
        calls = []

        def exporter(runs, output, *, harness_commits):
            calls.append((runs, harness_commits))

        with patch.object(map_publish, 'export', exporter):
            map_publish.stage(run.parent, [absent, item], self.queue)
        self.assertEqual(calls, [([run.resolve()], {run.resolve(): self.pin})])

    def test_retry_keeps_only_validated_rows(self):
        run = self.run_folder()
        self.remote.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            map_publish.publish(run.parent, [self.delivery(run)], self.harness)
        record, = self.queue.iterdir()
        self.assertEqual(sorted(p.suffix for p in record.iterdir()), ['.json', '.md'])
        self.remote.side_effect = None
        map_publish.flush(self.queue)
        self.assertEqual(self.remote.call_args_list[0], self.remote.call_args_list[1])
        self.assertFalse(list(self.queue.iterdir()))

    def test_refuse_modified_record(self):
        record = map_publish.export([self.run_folder()], self.queue)
        (record / 'README.md').write_text('arbitrary text')
        with self.assertRaises(ValueError):
            map_publish.flush(self.queue)
        self.remote.assert_not_called()

    def test_no_credit_for_a_deliberate_failure(self):
        run = self.run_folder(red=True)
        with self.assertRaisesRegex(ValueError, 'No eligible'):
            map_publish.publish(run.parent, [self.delivery(run)], self.harness)
        self.remote.assert_not_called()

    def test_substituted_failure_cannot_leave_a_pass_in_the_retry_queue(self):
        good = self.run_folder('first', age=100)
        bad = self.run_folder('last', result='failed', source=dict(self.identity, commit='d' * 40))
        with self.assertRaises(map_publish.ProvenanceError):
            map_publish.publish(good.parent, [self.delivery(good), self.delivery(bad)], self.harness)
        self.assertFalse(list(self.queue.glob('*-map-results-*')))
        self.remote.assert_not_called()

    def test_replay_passes_distinct_original_pins_together_without_a_fallback(self):
        first = self.run_folder('first')
        last = self.run_folder('last', result='failed', source=dict(self.identity, commit='d' * 40))
        items = [self.delivery(first), self.delivery(last, 'd' * 40)]
        calls = []

        def exporter(runs, output, *, harness_commits=None):
            calls.append((set(runs), output, harness_commits))
            raise TypeError('inside exporter')

        with patch.object(map_publish, 'export', exporter):
            with self.assertRaises(map_publish.ProvenanceError):
                map_publish.publish(first.parent, items, self.harness)
            with self.assertRaisesRegex(TypeError, 'inside exporter'):
                map_publish.stage(first.parent, items, self.queue)
        pins = {first.resolve(): self.pin, last.resolve(): 'd' * 40}
        self.assertEqual(calls, [(set(pins), self.queue, pins)])
        self.remote.assert_not_called()

    def test_incomplete_duplicate_unbound_or_modified_delivery_blocks_every_run(self):
        run = self.run_folder()
        item = self.delivery(run)
        rejected = map_publish.Delivery(['editor.undo'])
        rejected.announced = True
        with patch.object(map_publish, 'export') as export:
            for batch in ([], [item, item], [item, rejected], [self.delivery(run, 'HEAD')]):
                with self.assertRaises(map_publish.ProvenanceError):
                    map_publish.stage(run.parent, batch, self.queue)
            for name in ('results.json', 'run.json', 'recipes/review.trim/terminal.json'):
                path = run / name
                original = path.read_bytes()
                path.write_bytes(original + b' ')
                with self.assertRaises(map_publish.ProvenanceError):
                    map_publish.publish(run.parent, [item], self.harness)
                path.write_bytes(original)
            with patch.object(self.harness, 'bundle', b'other'), self.assertRaises(map_publish.ProvenanceError):
                map_publish.publish(run.parent, [item], self.harness)
            self.run_folder('unbound', result='failed')
            with self.assertRaises(map_publish.ProvenanceError):
                map_publish.publish(run.parent, [item], self.harness)
            export.assert_not_called()
        self.assertFalse(self.queue.exists())
        self.remote.assert_not_called()

    def test_legacy_export_requires_matching_dispatch_checkout_and_attempt(self):
        run = self.run_folder()
        item = self.delivery(run)
        calls = []

        def legacy(runs, output):
            calls.append(runs)

        code = getattr(self.fixture, 'code', api.recipe_version('review.trim'))
        with patch.object(map_publish, 'export', legacy), patch.object(source, 'now', return_value=self.identity), \
                patch.object(api, 'recipe_version', return_value=code):
            map_publish.stage(run.parent, [item], self.queue)
            with self.assertRaises(map_publish.ProvenanceError):
                map_publish.stage(run.parent, [self.delivery(run, 'd' * 40)], self.queue)
            with patch.object(source, 'now', return_value=dict(self.identity, commit='d' * 40)), \
                    self.assertRaises(map_publish.ProvenanceError):
                map_publish.stage(run.parent, [item], self.queue)
            other = self.run_folder('other', source=dict(self.identity, commit='d' * 40))
            with self.assertRaises(map_publish.ProvenanceError):
                map_publish.stage(run.parent, [item, self.delivery(other)], self.queue)
        self.assertEqual(calls, [[run.resolve()]])
