"""Exercise the retry queue without GitHub or cluster credentials."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import map_publish
import test_map_export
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
