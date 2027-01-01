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
from tools.lab.surface_driver import collect
from tools.lab.surface_map import proven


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
        plan['recipes'] = [dict(name='review.trim', interactions=['review.trim-in', 'review.trim-out'],
                                checks=kwargs.get('checks', []))]
        path.write_text(json.dumps(plan))
        return run

    def delivery(self, run, pin=None, *, requested=('review.trim',)):
        item = map_publish.Delivery(requested)
        item.announced = True
        item.archive_sha256 = 'e' * 64
        item.bind(run.resolve(), self.pin if pin is None else pin, b'bundle')
        return item

    profiles = {'kubuntu': 'kubuntu-kde-wayland', 'debian': 'debian-kde-wayland', 'mint': 'mint-cinnamon-x11'}

    def dedicated_fixture(self):
        config = json.loads((Path(matrix.__file__).resolve().parents[1] / 'lab.json').read_bytes())
        args = SimpleNamespace(scheduled=True, tier='weekly', tag='v26.1222.9030-nightly',
                               seed='123', desktop=None, recipe=[])
        return config, args

    def test_dedicated_checks_require_an_explicit_schedule_and_matching_pin(self):
        config, args = self.dedicated_fixture()
        rows = matrix.batches(config, args, suite_plan.plan)

        def extra():
            return matrix.dedicated_batches(config, args, self.harness, rows)

        name = 'monitors.drag_across'
        self.assertEqual(extra(), [])
        with patch.dict(matrix.DEDICATED_SCHEDULE, weekly=(self.pin, (name,))):
            with patch.object(args, 'scheduled', False):
                self.assertEqual(extra(), [])
            with patch.object(args, 'tier', 'nightly'):
                self.assertEqual(extra(), [])
            with patch.object(map_publish, 'reviewed', return_value='d' * 40), self.assertRaises(ValueError):
                extra()
            with patch.object(self.harness, 'commit', 'e' * 40), self.assertRaises(ValueError):
                extra()
            for change in (dict(desktop='debian'), dict(recipe=[name])):
                with patch.multiple(args, **change), self.assertRaises(ValueError):
                    extra()
            for names in ((), (name, name), ('monitors.*',), ('monitors.bar_other_monitor',),
                          ('editor.tool_line,editor.mouse_pan',), ('outcomes_live.s3_region_upload',)):
                with self.subTest(names=names), patch.dict(matrix.DEDICATED_SCHEDULE, weekly=(self.pin, names)):
                    with self.assertRaises(ValueError):
                        extra()
            with patch.dict(config['desktops']['debian'], checks='other'), self.assertRaises(ValueError):
                extra()
            with patch.dict(config['packages']['debian13'], format='RPM'), self.assertRaises(ValueError):
                extra()
            with self.assertRaises(ValueError):
                matrix.dedicated_batches(config, args, self.harness, [('debian', 'appimage', ['review.trim'])])
            with patch('tools.lab.surface_driver.run.discover',
                       return_value=[SimpleNamespace(name=name, destinations=('s3',))]), self.assertRaises(ValueError):
                extra()
            rows.append(('debian', 'debian13', [name]))
            with self.assertRaises(ValueError):
                extra()

    def test_dedicated_checks_get_separate_ordinary_jobs_and_the_same_audit(self):
        config, args = self.dedicated_fixture()
        config['desktops'] = {d: config['desktops'][d] for d in ('mint', 'debian')}
        mint = ('events.panel_theme_changed', 'editor.mouse_pan', 'editor.tool_line')
        debian = ('monitors.display_changed', 'monitors.drag_across', 'monitors.tab_between')
        calls = []

        def worker(source, desktop, version, recipe, package, node, minutes, *, delivery):
            calls.append((desktop, package, version, recipe, delivery))
            delivery.run = lab.LOGS / desktop / recipe / 'run'
            (delivery.run / 'recipes' / recipe).mkdir(parents=True)
            return [dict(recipe=recipe, result='passed', folder=str(delivery.run.parent))]

        lab = SimpleNamespace(CONFIG=config, LOGS=self.root, Harness=lambda: self.harness,
                              has_image=lambda _: True, checks=worker)
        with (patch.dict(matrix.DEDICATED_SCHEDULE, weekly=(self.pin, mint + debian)),
              patch.object(suite_plan, 'plan', return_value=['review.trim']),
              patch.object(nightly_desktops, 'verdict', return_value={'green': True}) as verdict,
              patch.object(map_publish, 'publish') as publish, patch('matrix_samples.publish')):
            self.assertTrue(matrix.run(lab, nightly_desktops, args, self.root, time.monotonic() + 5400))
        expected = [(d, p, args.tag[1:], name) for d, p, names in (
            ('mint', 'ubuntu24.04', mint), ('debian', 'debian13', debian)) for name in ('review.trim', *names)]
        self.assertCountEqual([call[:4] for call in calls], expected)
        self.assertCountEqual([call.args[1] for call in verdict.call_args_list], [row[3] for row in expected])
        publish.assert_called_once()
        deliveries = publish.call_args.args[1]
        self.assertEqual(len(set(deliveries)), len(expected))
        self.assertCountEqual(deliveries, [call[-1] for call in calls])
        for desktop, _, _, name, delivery in calls:
            self.assertEqual(delivery.requested, (name,))
            self.assertEqual(delivery.audited, {name})
            self.assertEqual(delivery.target, dict(desktop=self.profiles[desktop], package='deb', tag=args.tag))
        self.remote.assert_not_called()

    def scheduled(self, dispatch_desktop, *, missing=False, work='work', **changes):
        profile = self.profiles[dispatch_desktop]
        config = dict(desktops={dispatch_desktop: dict(checks=profile)})
        item = map_publish.dispatch(config, dispatch_desktop, 'appimage', ['review.trim'], 'v26.1222.9030-nightly')
        item.announced = True
        if not missing:
            changes.setdefault('desktop', profile)
            run = self.run_folder(f'{work}/{dispatch_desktop}-appimage-abcd/one', **changes)
            item.archive_sha256 = 'e' * 64
            item.bind(run.resolve(), self.pin, self.harness.bundle)
            if changes.get('result', 'passed') == 'passed':
                item.audited = {'review.trim'}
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

    def test_red_failure_is_refused_before_export_without_losing_a_sibling(self):
        bad = self.scheduled('mint', result='failed', red=True)
        good = self.scheduled('debian')
        map_publish.publish(self.fixture.base / 'work', [bad, good], self.harness)
        self.assertEqual([bad.rejection, good.rejection], ['receipt', None])
        self.assertEqual([r['desktop'] for r in self.sent()['checks']], [self.profiles['debian']])

    def test_every_scheduled_attempt_requires_ordinary_clean_source(self):
        for result in ('passed', 'failed', 'couldnt-run'):
            for change in (dict(red=True), dict(older=True), dict(breaks=[{}]), dict(source=None),
                           dict(source=dict(self.identity, changed=False)),
                           dict(source=dict(self.identity, changed=['file'])),
                           dict(source=dict(self.identity, commit='d' * 40))):
                with self.subTest(result=result, change=change):
                    with tempfile.TemporaryDirectory(dir=self.fixture.base) as root:
                        run = self.run_folder(f'{root}/mint-appimage-abcd/run', desktop=self.profiles['mint'],
                                              result=result, **change)
                        item = self.scheduled('mint', missing=True)
                        item.archive_sha256 = 'e' * 64
                        item.bind(run.resolve(), self.pin, self.harness.bundle)
                        with self.assertRaises(map_publish.ProvenanceError):
                            map_publish.validate(Path(root).resolve(), item)

    def test_scheduled_plan_and_results_must_match_the_dispatched_declarations(self):
        for result in ('passed', 'failed', 'couldnt-run'):
            for field, value in (('checks', ['unknown.fixture']), ('checks', ['history.copy-delete']),
                                 ('checks', None), ('interactions', ['review.trim-out', 'review.trim-in'])):
                for change in ('plan', 'results', 'both'):
                    with (self.subTest(result=result, field=field, value=value, change=change),
                          tempfile.TemporaryDirectory(dir=self.fixture.base) as root):
                        work = Path(root).resolve()
                        run = self.run_folder(work / 'mint-appimage-abcd/run', desktop=self.profiles['mint'],
                                              result=result)
                        item = self.scheduled('mint', missing=True)
                        for side, file, key in [('plan', 'run.json', 'recipes'), ('results', 'results.json', 'results')]:
                            if change in (side, 'both'):
                                doc = json.loads((run / file).read_bytes())
                                doc[key][0][field] = value
                                (run / file).write_text(json.dumps(doc))
                        item.archive_sha256 = 'e' * 64
                        item.bind(run.resolve(), self.pin, self.harness.bundle)
                        with self.assertRaisesRegex(map_publish.ProvenanceError, 'declarations'):
                            map_publish.validate(work, item)

    def test_check_only_recipe_keeps_its_declared_key_and_empty_interactions(self):
        config = dict(desktops=dict(mint=dict(checks=self.profiles['mint'])))
        name = 'active_monitor.countdown_monitor'
        item = map_publish.dispatch(config, 'mint', 'appimage', [name], 'v26.1222.9030-nightly')
        self.assertEqual(item.declarations[name], dict(checks=['two.countdown-monitor'], interactions=[]))
        with self.assertRaisesRegex(map_publish.ProvenanceError, 'Unknown scheduled recipe'):
            map_publish.dispatch(config, 'mint', 'appimage', ['unknown.fixture'], 'v26.1222.9030-nightly')

    @staticmethod
    def mark_inventory(path, keys, marker):
        doc = node = json.loads(path.read_bytes())
        for key in keys:
            node = node[key]
        node['inventorySha256'] = marker
        path.write_text(json.dumps(doc))
        if path.name in ('receipt.json', 'coverage.json') and path.with_name('terminal.json').exists():
            # Keep the file digest valid without copying the marker to the terminal.
            terminal = path.with_name('terminal.json')
            proof = json.loads(terminal.read_bytes())
            proof['files'][path.name] = collect.digest(path)
            terminal.write_text(json.dumps(proof))

    def test_inventory_marker_is_rejected_before_export(self):
        # Include blockers. They need no public row, so reconciliation alone
        # cannot detect that the exporter silently dropped one.
        cases = [
            ('run.json', (), 'couldnt-run'),
            ('run.json', ('recipes', 0), 'passed'),
            ('results.json', (), 'couldnt-run'),
            ('results.json', ('results', 0), 'failed'),
            ('results.json', ('results', 0), 'couldnt-run'),
            ('results.json', ('results', 0, 'source'), 'passed'),
            ('result.json', (), 'couldnt-run'),
            ('recipes/review.trim/result.json', (), 'passed'),
            ('recipes/review.trim/terminal.json', (), 'couldnt-run'),
            ('recipes/review.trim/terminal.json', ('files',), 'passed'),
            ('recipes/review.trim/receipt.json', (), 'failed'),
            ('recipes/review.trim/receipt.json', ('environment',), 'passed'),
            ('recipes/review.trim/receipt.json', ('interactions', 0), 'couldnt-run'),
            ('recipes/review.trim/coverage.json', (), 'failed'),
            ('recipes/review.trim/coverage.json', ('entries', 0), 'passed'),
            ('coverage.json', ('checks', 0), 'passed'),
            ('recipes/review.trim-coverage.json', ('entries', 0), 'couldnt-run'),
            ('recipes/review.trim.abcdef/receipt.json', (), 'couldnt-run'),
            ('review.trim-red/result.json', (), 'failed'),
        ]
        for file, keys, result in cases:
            for marker in (None, 'd' * 64):
                with (self.subTest(file=file, keys=keys, result=result, marker=marker),
                      tempfile.TemporaryDirectory(dir=self.fixture.base) as root):
                    work = Path(root).resolve()
                    code = {'passed': 0, 'failed': 1, 'couldnt-run': 2}[result]
                    run = self.run_folder(work / 'mint-appimage-abcd/run', desktop=self.profiles['mint'],
                                          result=result, exit_code=code)
                    path = run / file
                    if not path.exists():
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(json.dumps({keys[0]: [{}]} if keys else {}))
                    self.mark_inventory(path, keys, marker)
                    if file == 'recipes/review.trim/receipt.json' and result == 'couldnt-run':
                        path.with_name('terminal.json').unlink()
                    self.assert_inventory_refused(run)

    def test_inventory_marker_precedes_deliberate_failure_filtering(self):
        run = self.run_folder('work/mint-appimage-abcd/run', desktop=self.profiles['mint'],
                              red=True, breaks=[dict(recipe='review.trim', inventorySha256=None)])
        self.assert_inventory_refused(run)

    def test_matching_inventory_proof_is_still_private(self):
        run = self.run_folder('work/mint-appimage-abcd/run', desktop=self.profiles['mint'])
        out = run / 'recipes/review.trim'
        self.mark_inventory(out / 'receipt.json', ('environment',), 'd' * 64)
        self.mark_inventory(out / 'terminal.json', (), 'd' * 64)
        collect.require_terminal(out)
        self.assert_inventory_refused(run)

    def assert_inventory_refused(self, run):
        # Bind after mutation so the dispatch hashes match the marked files.
        work = run.parent.parent
        bad = self.scheduled('mint', missing=True)
        bad.archive_sha256 = 'e' * 64
        bad.bind(run.resolve(), self.pin, self.harness.bundle)
        good = self.scheduled('debian', work=work)
        self.remote.reset_mock()
        with patch.object(map_publish, 'export_batch', wraps=map_publish.export_batch) as export:
            replay = [self.delivery(good.run), self.delivery(run)]
            with self.assertRaisesRegex(map_publish.ProvenanceError, '^Private inventory in map receipt$'):
                map_publish.stage(work, replay, self.queue)
            export.assert_not_called()
            map_publish.publish(work, [bad, good], self.harness)
            export.assert_called_once()
            self.assertEqual(export.call_args.args[0], [good])
        self.assertEqual([bad.rejection, good.rejection], ['receipt', None])
        doc = self.sent()
        self.assertEqual([(r['desktop'], r['result']) for r in doc['checks']], [(self.profiles['debian'], 'passed')])
        self.assertFalse(doc.get('unexplained'))

    def test_unmarked_blocker_without_driver_files_keeps_its_sibling(self):
        run = self.run_folder('work/mint-appimage-abcd/run', desktop=self.profiles['mint'],
                              result='couldnt-run', exit_code=2)
        out = run / 'recipes/review.trim'
        (out / 'terminal.json').unlink()
        (out / 'receipt.json').unlink()
        blocked = self.scheduled('mint', missing=True)
        blocked.archive_sha256 = 'e' * 64
        blocked.bind(run.resolve(), self.pin, self.harness.bundle)
        good = self.scheduled('debian')
        map_publish.publish(run.parent.parent, [blocked, good], self.harness)
        self.assertEqual([blocked.rejection, good.rejection], [None, None])
        self.assertEqual([r['desktop'] for r in self.sent()['checks']], [self.profiles['debian']])

    def append_attempt(self, run, name, result, **changes):
        desktop = json.loads((run / 'run.json').read_bytes())['desktop']
        other = self.run_folder(name, desktop=desktop, result=result, **changes)
        out = run / 'recipes' / name
        (other / 'recipes/review.trim').rename(out)
        for file, field in [('receipt.json', 'interactions'), ('coverage.json', 'entries')]:
            path = out / file
            doc = json.loads(path.read_bytes())
            for row in doc[field]:
                row.update(recipe=name)
            path.write_text(json.dumps(doc))
        collect.mark_terminal(out, int(result == 'failed'))
        attempt, = json.loads((other / 'results.json').read_bytes())['results']
        # Keep the fixture commit's code blob. All recipes in this lane share review.py.
        self.assertEqual(name.partition('.')[0], attempt['recipe'].partition('.')[0])
        attempt.update(recipe=name, evidence=name)
        planned = dict(name=name, interactions=attempt['interactions'], checks=attempt['checks'])
        for file, field, row in [('run.json', 'recipes', planned), ('results.json', 'results', attempt)]:
            path = run / file
            doc = json.loads(path.read_bytes())
            doc[field].append(row)
            path.write_text(json.dumps(doc))

    def test_scheduled_hml_receipts_stay_outside_the_debian_map(self):
        args = SimpleNamespace(scheduled=True, tier='weekly', tag='v26.1222.9030-nightly',
                               seed='123', desktop=None, recipe=[])
        profile = self.profiles['debian']
        # The real exporter fixture uses AppImage receipts. Both desktops still share one map identity.
        config = dict(registry='fixture', nightly=[], desktops={
            'debian': dict(checks=profile, package='appimage'),
            'hml': dict(checks=profile, package='appimage', publishChecks=False),
        })

        def worker(source, desktop, version, recipe, package, node, minutes, *, delivery=None, logs=None):
            root = lab.LOGS if logs is None else logs
            run = self.run_folder(root / f'{desktop}-{package}-abcd/run', desktop=profile)
            if delivery is not None:
                delivery.announced = True
                delivery.archive_sha256 = 'e' * 64
                delivery.bind(run, source.commit, source.bundle)
            return [dict(recipe=recipe, result='passed', folder=str(run.parent))]

        lab = SimpleNamespace(CONFIG=config, LOGS=self.root, Harness=lambda: self.harness,
                              has_image=lambda _: True, checks=worker)
        with (patch.object(suite_plan, 'plan', return_value=['review.trim']),
              patch('matrix_samples.publish') as gallery):
            self.assertTrue(matrix.run(lab, nightly_desktops, args, self.root, time.monotonic() + 5400))
        self.assertEqual([(r['desktop'], r['result']) for r in self.sent()['checks']], [(profile, 'passed')])
        rows = json.loads((self.root / 'weekly.json').read_text())['rows']
        self.assertEqual([(r['desktop'], r['passed']) for r in rows], [('debian', 1), ('hml', 1)])
        self.assertIsNone(gallery.call_args.args[5][1])

    def test_interrupted_pass_is_excluded_on_read_back(self):
        self.exercise_interrupted_pass(outage=False)

    def test_interrupted_pass_is_excluded_from_queue_and_retry(self):
        self.exercise_interrupted_pass(outage=True)

    def exercise_interrupted_pass(self, *, outage):
        trim, play, speed = 'review.trim', 'review.playback', 'review.speeds'
        mint = self.run_folder('mint', desktop=self.profiles['mint'])
        self.append_attempt(mint, play, 'passed', interactions=['review.play'])
        self.append_attempt(mint, speed, 'failed', interactions=['review.speed'])
        out = mint / 'recipes' / trim
        receipt = json.loads((out / 'receipt.json').read_bytes())
        receipt['environment']['interrupted'] = True
        (out / 'receipt.json').write_text(json.dumps(receipt))
        collect.mark_terminal(out, 0)
        # The real exporter accepts both passes. Only the matrix sees the interruption.
        control = self.fixture.record([mint])
        self.assertCountEqual([(r['recipe'], r['result']) for r in control['checks']],
                              [(trim, 'passed'), (play, 'passed')])
        self.assertEqual([r['recipe'] for r in control['unexplained']], [speed])
        verdict = nightly_desktops.verdict(out, trim)
        self.assertEqual((verdict['status'], verdict['terminal']['exit_code']), ('not_run', 0))

        args = SimpleNamespace(scheduled=True, tier='weekly', tag='v26.1222.9030-nightly',
                               seed='123', desktop=None, recipe=[])
        config = dict(registry='fixture', nightly=[], desktops={
            key: dict(checks=profile, package='appimage') for key, profile in self.profiles.items()})

        def plan(profile, tier, seed):
            return [trim, play, speed] if profile == self.profiles['mint'] else [trim]

        def worker(source, desktop, version, recipes, package, node, minutes, *, delivery):
            run = lab.LOGS / f'{desktop}-appimage-abcd/run'
            if desktop == 'mint':
                run.parent.mkdir()
                mint.rename(run)
            else:
                self.run_folder(run, desktop=self.profiles[desktop],
                                result='failed' if desktop == 'kubuntu' else 'passed')
            delivery.announced = True
            delivery.archive_sha256 = 'e' * 64
            delivery.bind(run, source.commit, source.bundle)
            return [dict(recipe=row['recipe'], result=row['result'], folder=str(run.parent))
                    for row in json.loads((run / 'results.json').read_bytes())['results']]

        lab = SimpleNamespace(CONFIG=config, LOGS=self.root, Harness=lambda: self.harness,
                              has_image=lambda _: True, checks=worker)
        with patch.object(suite_plan, 'plan', plan), patch('matrix_samples.publish'):
            deadline = time.monotonic() + 5400
            if outage:
                self.remote.side_effect = ConnectionError()
                with self.assertRaises(map_publish.TransportError):
                    matrix.run(lab, nightly_desktops, args, self.root, deadline)
            else:
                self.assertTrue(matrix.run(lab, nightly_desktops, args, self.root, deadline))     # failed checks are results

        report = json.loads((self.root / 'weekly.json').read_bytes())
        rows = {row['desktop']: row for row in report['rows']}
        row = rows['mint']
        self.assertEqual((row['passed'], row['unverified'], row['failed']), (1, [trim], [speed]))
        self.assertEqual(row['diagnosis'][trim], 'audit.other')
        self.assertNotIn('delivery_error', row)
        self.assertEqual(rows['debian']['passed'], 1)
        self.assertEqual(rows['kubuntu']['failed'], [trim])
        doc = self.sent()
        self.assertCountEqual([(r['desktop'], r['recipe'], r['result']) for r in doc['checks']],
                              [(self.profiles['mint'], play, 'passed'), (self.profiles['debian'], trim, 'passed')])
        self.assertCountEqual([(r['desktop'], r['recipe']) for r in doc['unexplained']],
                              [(self.profiles['mint'], speed), (self.profiles['kubuntu'], trim)])
        if outage:
            self.assertEqual(row['delivery'], 'queued')
            record, = self.queue.iterdir()
            _, text, attachments = map_publish.checked_record(record)
            self.assertEqual((text, attachments), self.remote.call_args.args[1:])
            self.remote.side_effect = None
            map_publish.flush(self.queue)
            self.assertEqual(self.remote.call_args_list[0], self.remote.call_args_list[1])
        self.assertFalse(list(self.queue.iterdir()))

    def test_no_queue_entry_without_any_matrix_approval(self):
        item = self.scheduled('mint')
        item.audited = frozenset()
        with self.assertRaisesRegex(ValueError, 'No eligible'):
            map_publish.publish(self.fixture.base / 'work', [item], self.harness)
        self.remote.assert_not_called()
        self.assertFalse(self.queue.exists())

    def test_unverified_pass_still_requires_exact_attempt_before_filtering(self):
        item = self.scheduled('mint')
        item.audited = frozenset()
        map_publish.validate(item.run.parent.parent, item)
        row = item.expected['review.trim']
        for checks in ([], [dict(row, desktop=self.profiles['debian'])]):
            with self.subTest(checks=checks):
                item.rejection = None
                map_publish.reconcile([item], {'one': checks})
                self.assertEqual(item.rejection, 'evidence')

    def test_unknown_failure_cannot_leave_its_dispatch_pass_in_the_queue(self):
        # Two real terminal receipts. Only the failed recipe has an unknown
        # check, which the pinned exporter silently leaves out of both lists.
        desktop = self.profiles['mint']
        run = self.run_folder('work/mint-appimage-abcd/run', desktop=desktop)
        name = 'review.playback'
        self.append_attempt(run, name, 'failed', interactions=['review.play'], checks=['unknown.fixture'])
        names = ['review.trim', name]
        bad = map_publish.dispatch(dict(desktops=dict(mint=dict(checks=desktop))), 'mint', 'appimage',
                                   names, 'v26.1222.9030-nightly')
        # Model a pinned driver with a new key the reader does not know yet.
        # This test still needs to reach reconciliation after admission.
        bad.declarations[name]['checks'] = ['unknown.fixture']
        bad.announced = True
        bad.archive_sha256 = 'e' * 64
        bad.bind(run.resolve(), self.pin, self.harness.bundle)
        bad.audited = {'review.trim'}
        good = self.scheduled('debian')
        held = self.scheduled('kubuntu', result='failed')
        self.remote.side_effect = ConnectionError()
        with (patch.object(map_publish, 'reconcile', wraps=map_publish.reconcile) as reconcile,
              self.assertRaises(map_publish.TransportError)):
            map_publish.publish(self.fixture.base / 'work', [bad, good, held], self.harness)
        # The exporter admitted Mint. Its pass reached reconciliation without
        # the expected failure, so rejecting the whole run earlier cannot pass.
        items, found = reconcile.call_args_list[0].args
        self.assertIn(bad, items)
        self.assertEqual(bad.expected[name]['result'], 'failed')
        self.assertEqual([(r['recipe'], r['result']) for group in found.values() for r in group
                          if r['desktop'] == desktop], [('review.trim', 'passed')])
        self.assertEqual([r['desktop'] for r in found.unexplained], [self.profiles['kubuntu']])
        self.assertEqual([bad.rejection, good.rejection, held.rejection], ['evidence', None, None])
        doc = self.sent()
        self.assertEqual([r['desktop'] for r in doc['checks']], [self.profiles['debian']])
        self.assertEqual([r['desktop'] for r in doc['unexplained']], [self.profiles['kubuntu']])
        row = dict(passed=1, planned=2, failed=[name], unverified=[])
        with contextlib.redirect_stdout(io.StringIO()):
            matrix.summarize(dict(export_error='transport'), [('mint', 'appimage', names)], [row], [bad])
        self.assertEqual((row['passed'], row['failed'], row['unverified']), (0, [name], ['review.trim']))
        self.assertEqual(row['delivery'], 'not delivered')
        self.remote.side_effect = None
        map_publish.flush(self.queue)
        self.assertEqual(self.remote.call_args_list[0], self.remote.call_args_list[1])

    def test_undeclared_key_refuses_even_a_matching_plan_and_summary_but_preserves_siblings(self):
        bad = self.scheduled('mint', checks=['history.copy-delete'])
        good = self.scheduled('debian')
        failure = self.scheduled('kubuntu', result='failed')
        map_publish.publish(self.fixture.base / 'work', [bad, good, failure], self.harness)
        self.assertEqual([bad.rejection, good.rejection, failure.rejection], ['receipt', None, None])
        doc = self.sent()
        self.assertEqual([r['desktop'] for r in doc['checks']], [self.profiles['debian']])
        self.assertEqual([r['desktop'] for r in doc['unexplained']], [self.profiles['kubuntu']])

    def test_retry_fact_cannot_cover_an_unknown_failure_in_the_current_record(self):
        old = self.run_folder('old', desktop=self.profiles['mint'], result='failed')
        map_publish.export([old], self.queue)
        dropped = self.scheduled('mint', result='failed', checks=['unknown.fixture'])
        dropped.declarations['review.trim']['checks'] = ['unknown.fixture']
        sibling = self.scheduled('debian')
        _, found = map_publish.publish(self.fixture.base / 'work', [dropped, sibling], self.harness)
        self.assertEqual(self.remote.call_count, 2)
        self.assertEqual([dropped.rejection, sibling.rejection], ['evidence', None])
        self.assertEqual([r['desktop'] for rows in found.values() for r in rows], [self.profiles['debian']])

    def test_unexplained_failure_requires_every_public_fact_field(self):
        item = self.scheduled('mint', result='failed')

        def sent(*args):
            (item.run / 'results.json').unlink()
            return 'verified'

        self.remote.side_effect = sent
        _, found = map_publish.publish(self.fixture.base / 'work', [item], self.harness)
        self.assertIsNone(item.rejection)
        self.assertEqual(list(found.values()), [[]])
        fact, = self.sent()['unexplained']
        for change in (dict(recipe='review.play'), dict(desktop=self.profiles['debian']), dict(scale=125),
                       dict(package='deb'), dict(placement='guest'), dict(build='v26.1222.9031-nightly'),
                       dict(at='2000-01-01T00:00:00Z')):
            with self.subTest(change=change):
                item.rejection = None
                found.unexplained = [dict(fact, **change)]
                map_publish.reconcile([item], found)
                self.assertEqual(item.rejection, 'evidence')
        item.rejection = None
        found.unexplained = [fact]
        item.audited = {'review.trim'}
        map_publish.reconcile([item], found)
        self.assertEqual(item.rejection, 'evidence')

    def test_confirmed_failure_requires_exact_check_identity(self):
        item = self.scheduled('mint', result='failed', issue=7)
        with patch.object(proven, 'agreed', return_value=[dict(recipe='review.trim', fault=7)]):
            map_publish.publish(self.fixture.base / 'work', [item], self.harness)
        self.assertIsNone(item.rejection)
        row, = self.sent()['checks']
        self.assertEqual(row['result'], 'failed')
        for change in (dict(result='passed'), dict(result='couldnt-run'), dict(red=True), dict(issue=8),
                       dict(commit='f' * 40), dict(code='other'), dict(source=dict(row['source'], files='0' * 64)),
                       dict(scale=125),
                       dict(at='2000-01-01T00:00:00Z'), dict(desktop=self.profiles['debian'])):
            with self.subTest(change=change):
                item.rejection = None
                map_publish.reconcile([item], {'one': [dict(row, **change)]})
                self.assertEqual(item.rejection, 'evidence')

    def test_invalid_current_record_during_transport_is_provenance(self):
        item = self.scheduled('mint', result='failed')

        def damage(*args):
            record, = self.queue.iterdir()
            (record / 'README.md').write_text('changed')
            raise ConnectionError()

        self.remote.side_effect = damage
        with self.assertRaises(map_publish.ProvenanceError):
            map_publish.publish(self.fixture.base / 'work', [item], self.harness)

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
