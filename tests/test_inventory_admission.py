"""Offline admission and receipt contracts for private inventory comparisons."""
from contextlib import redirect_stderr
from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import Path
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import compare
import inventory_proof

lab = compare.lab
COMMIT = 'a' * 40
TREE = 'b' * 40
HARNESS = 'c' * 40
WRONG = 'f' * 64
NIGHTLY = ('--published-nightly', '26.1225.11794-nightly', '--package-sha256', 'd' * 64)


def options(*flags, desktop='kubuntu', recipe='settings.demo-detail'):
    return compare.options(['--source', 'fixture', '--desktop', desktop, '--recipe', recipe, *flags])


def bundle(commit, files):
    data = json.dumps(dict(commit=commit, files=files)).encode()
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w:gz') as tar:
        entry = tarfile.TarInfo('tools/lab/map_suite/source.json')
        entry.size = len(data)
        tar.addfile(entry, io.BytesIO(data))
    return stream.getvalue()


class InventoryOptions(unittest.TestCase):
    def test_inventory_is_opt_in_and_can_use_private_or_published_before(self):
        self.assertFalse(options('--trusted-compiler').inventory_only)
        for extra in ((), ('--compress', '--edit'), NIGHTLY,
                      (*NIGHTLY, '--compiler-seed', 'e' * 64, '--node', 'lab71', '--overlap-build')):
            with self.subTest(extra=extra):
                args = options('--inventory-only', '--trusted-compiler', *extra)
                self.assertTrue(args.inventory_only)
                self.assertTrue(args.trusted_compiler)
                self.assertEqual(args.overlap_build, '--overlap-build' in extra)

    def test_reject_missing_trust_and_incompatible_baselines(self):
        for flags, message in (
                (('--inventory-only',), 'requires --trusted-compiler'),
                (('--inventory-only', '--trusted-compiler', '--cold'), 'incompatible with --cold'),
                (('--inventory-only', '--trusted-compiler', *NIGHTLY[:-2]), 'together'),
                (('--inventory-only', '--trusted-compiler', *NIGHTLY, '--compiler-seed', 'e' * 64,
                  '--overlap-build'), '--node lab71')):
            with self.subTest(flags=flags), redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as stop:
                    options(*flags)
                self.assertEqual(stop.exception.code, 2)
                self.assertIn(message, error.getvalue())

    def test_requires_one_exact_recipe_name(self):
        for recipe in ('auto', 'settings.demo,history.other', 'settings.*', '../history.other'):
            with self.subTest(recipe=recipe), redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit):
                    options('--inventory-only', '--trusted-compiler', recipe=recipe)
                self.assertIn('one exact local recipe ID', error.getvalue())


class DesktopSubmitted(Exception):
    """Stop at the job submission boundary before any desktop or transfer."""


class InventoryAdmission(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.archive = self.root / 'package.tar'
        self.archive.write_bytes(b'synthetic archive')
        self.harness_files = {'z.py': '2' * 64, 'a.py': '1' * 64}
        self.harness = SimpleNamespace(root=self.root, commit=HARNESS, bundle=bundle(HARNESS, self.harness_files))
        self.snapshot = dict(kind='worktree', head='3' * 40, commit=COMMIT, tree=TREE, dirty=True)
        self.artifact = dict(build=dict(gitCommit=COMMIT, gitTree=TREE, dirty=False),
                             packageSha256='4' * 64, archiveSha256=sha256(self.archive.read_bytes()).hexdigest(),
                             inventoryTreeSha256='5' * 64, files={'example.controls.json': '6' * 64})
        self.compiler = compare.Compiler()
        self.compiler.pod = ('build-pod', 'build-uid')
        self.start = self.enterContext(patch.object(self.compiler.jobs, 'start', side_effect=DesktopSubmitted))
        self.enterContext(patch.object(compare, 'pinned'))
        self.run = self.enterContext(patch.object(lab, 'run'))

    def plan_recipes(self, recipe, category='local'):
        self.run.return_value = json.dumps(dict(recipes=[dict(id=recipe, category=category)])).encode()

    def submit(self, args, directory):
        package = lab.CONFIG['desktops'][args.desktop]['package']
        self.plan_recipes(args.recipe)
        record = dict(snapshot=self.snapshot, compiler={})

        def build(*call_args, record, **kwargs):
            self.assertTrue(kwargs.get('inventory_only'))
            record['artifact'] = self.artifact
            return self.archive

        prepared = SimpleNamespace(identity=self.snapshot), 'seed', 'fixture-builder'
        with (patch.object(self.compiler, 'prepare', return_value=prepared),
              patch.object(lab, 'session_build', side_effect=build),
              patch.object(lab, 'LOGS', directory), self.assertRaises(DesktopSubmitted)):
            self.compiler.check(self.harness, args, {'package': package}, self.root, record)
        folder, = directory.iterdir()
        settings = compare.read(folder / 'source.json')
        _, chart, values = self.start.call_args.args
        self.assertEqual(chart, 'desktop')
        self.assertIs(values['private'], True)
        self.assertEqual(values['settings'], settings)
        return folder, settings, dict(package=package, after=record)

    def write_evidence(self, folder, settings):
        source, profile, recipe = settings['privateSource'], settings['profile'], settings['recipes']
        proof = settings['inventory']
        request = proof['proof']['request']
        identity = dict(build=COMMIT, desktop=profile, package=request['package'],
                        host='container', destination='local')
        row = dict(recipe=recipe, result='passed', seconds=1, reason='synthetic', folder=str(folder))
        result = {key: value for key, value in row.items() if key != 'folder'}
        result.update(evidence=recipe, source=dict(commit=HARNESS, changed=[]), inventorySha256=proof['sha256'])
        run = folder / 'runs' / 'single'
        out = run / 'recipes' / recipe
        out.mkdir(parents=True)
        plan = dict(privateSource=source, commit=COMMIT, tag=request['tag'], desktop=profile, red=False,
                    recipes=[dict(name=recipe)], mode='container', host='container', package=request['package'],
                    asset=request['asset'], sha256=self.artifact['packageSha256'], inventorySha256=proof['sha256'])
        receipt = dict(environment=dict(identity, observed_build=self.artifact['build'],
                                        inventorySha256=proof['sha256'], comparison=dict(theme='dark', frames=[], steps=[])),
                       interactions=[dict(identity, recipe=recipe, interaction='fixture', functional='passed', frames=[])])
        terminal = dict(exit_code=0, inventorySha256=proof['sha256'])
        docs = {run / 'run.json': plan, run / 'results.json': {'results': [result]}, out / 'receipt.json': receipt,
                out / 'terminal.json': terminal, out / 'coverage.json': {}, out / 'frame-masks.json': {'frames': {}}}
        for path, doc in docs.items():
            path.write_text(json.dumps(doc))
        return [row], {path: doc for path, doc in docs.items() if path.name in
                       ('run.json', 'results.json', 'receipt.json', 'terminal.json')}

    def attestation(self, path, doc):
        if path.name == 'receipt.json':
            return doc['environment']
        if path.name == 'results.json':
            return doc['results'][0]
        return doc

    def test_candidate_preparation_rechecks_the_reference_requirement_before_selecting_a_builder(self):
        args = options('--inventory-only', '--trusted-compiler', desktop='mint', recipe='editor.mouse_pan')
        desktop = lab.CONFIG['desktops'][args.desktop]
        source = SimpleNamespace(base=self.snapshot['head'], commit=COMMIT, identity=self.snapshot)
        report = dict(package=desktop['package'], nightlyTip=source.base, baseline=source.base)
        self.compiler.pod = None
        row = dict(id=args.recipe, category='local', requiresReference=False)
        self.run.return_value = json.dumps(dict(recipes=[row])).encode()
        self.assertEqual(lab.private_recipes(self.harness, desktop['checks'], args.recipe, self.snapshot,
                                             inventory_only=True), args.recipe)
        with patch.object(lab, 'Source', return_value=source), patch.object(lab, 'trusted_selection') as select:
            for flag in (True, None, 0, 'false'):
                with self.subTest(flag=flag):
                    row['requiresReference'] = flag
                    self.run.return_value = json.dumps(dict(recipes=[row])).encode()
                    with self.assertRaisesRegex(lab.Failed, 'without --inventory-only'):
                        self.compiler.prepare(self.harness, args, report, self.root, {})
            select.assert_not_called()
            self.start.assert_not_called()

    def test_required_picture_stops_before_either_build_or_desktop(self):
        args = options('--inventory-only', '--trusted-compiler', desktop='mint', recipe='editor.mouse_pan')
        desktop = lab.CONFIG['desktops'][args.desktop]
        mint = self.run.return_value = json.dumps(dict(recipes=[
            dict(id=args.recipe, category='local', requiresReference=True),
            dict(id='other.local', category='local')])).encode()
        with (patch.object(lab, 'git', return_value=HARNESS), patch.object(lab, 'Harness', return_value=self.harness),
              patch.object(compare, 'revisions', return_value=(TREE, COMMIT, 1)),
              patch.object(compare, 'run_sides') as sides, patch.object(compare, 'Overlap') as overlap):
            with self.assertRaisesRegex(lab.Failed, 'without --inventory-only'):
                compare.compare(args, self.root, self.compiler)
            parallel = options('--inventory-only', '--trusted-compiler', *NIGHTLY, '--compiler-seed', 'e' * 64,
                               '--node', 'lab71', '--overlap-build', recipe='history.categories')
            self.run.return_value = json.dumps(dict(recipes=[
                dict(id=parallel.recipe, category='local', requiresReference=True)])).encode()
            with self.assertRaisesRegex(lab.Failed, 'without --inventory-only'):
                compare.compare(parallel, self.root, self.compiler)
            self.run.return_value = mint
            sides.assert_not_called()
            overlap.assert_not_called()
            args.inventory_only = False
            compare.compare(args, self.root, self.compiler)
            sides.assert_called_once()
        self.assertEqual(lab.private_recipes(self.harness, desktop['checks'], 'other.local', self.snapshot,
                                             inventory_only=True), 'other.local')
        identity = dict(self.snapshot, comparisonTheme='dark')
        with self.assertRaisesRegex(lab.Failed, 'without --inventory-only'):
            lab.checks(self.harness, args.desktop, None, args.recipe, desktop['package'], args.node, 15,
                       archive=self.archive, identity=identity, session=self.compiler.jobs, inventory=self.artifact)
        self.start.assert_not_called()

    def test_deb_and_rpm_send_and_verify_the_candidate_proof(self):
        harness_list = ''.join(f'{path} {self.harness_files[path]}\n' for path in ('a.py', 'z.py'))
        for desktop, recipe, native in (('kubuntu', 'settings.demo-detail', 'deb'),
                                        ('gnome', 'history.other_local-step', 'rpm')):
            with self.subTest(desktop=desktop, recipe=recipe):
                directory = self.root / desktop
                directory.mkdir()
                args = options('--inventory-only', '--trusted-compiler', desktop=desktop, recipe=recipe)
                folder, settings, report = self.submit(args, directory)
                package = report['package']
                request = dict(mode='private-inventory-v1', side='after', destination='local', host='container',
                               desktop=lab.CONFIG['desktops'][desktop]['checks'], recipe=recipe, tag='private-' + COMMIT,
                               privateSource=dict(self.snapshot, comparisonTheme='dark', package=package, harness=HARNESS),
                               package=native, asset=f'{package}-x86_64.{native}', sha256=self.artifact['packageSha256'],
                               synthetic=True, red=False, publish=False, release=False)
                expected = dict(request=request, inventoryTreeSha256=self.artifact['inventoryTreeSha256'],
                                build=self.artifact['build'], harnessFiles=sha256(harness_list.encode()).hexdigest(),
                                files=self.artifact['files'])
                canonical = json.dumps(expected, sort_keys=True, separators=(',', ':')).encode()
                self.assertEqual(settings['inventory'], dict(proof=expected, sha256=sha256(canonical).hexdigest()))
                rows, _ = self.write_evidence(folder, settings)
                observed = compare.frames(self.harness, args, report, 'after', directory, rows)
                self.assertEqual(observed.interactions, {'fixture': ('passed', [])})

    def test_reject_changed_source_and_non_candidate_settings(self):
        args = options('--inventory-only', '--trusted-compiler')
        desktop = lab.CONFIG['desktops'][args.desktop]
        source = dict(self.snapshot, harness=HARNESS, comparisonTheme='dark', package=desktop['package'])
        settings = dict(privateSource=source, profile=desktop['checks'], recipes=args.recipe, red=False)
        for changed in (
                dict(privateSource=dict(source, kind='commit')),
                dict(privateSource=dict(source, comparisonTheme='light')),
                dict(privateSource=dict(source, commit='7' * 40)),
                dict(privateSource=dict(source, tree='7' * 40)),
                dict(privateSource=dict(source, harness='7' * 40)),
                dict(red=True), dict(recipes=args.recipe + ',history.misc'), dict(publishedNightly={})):
            with self.subTest(changed=changed), self.assertRaisesRegex(lab.Failed, 'trusted private candidate'):
                inventory_proof.admission(lab, self.harness, dict(settings, **changed), self.artifact)
        other = SimpleNamespace(commit=HARNESS, bundle=bundle('7' * 40, self.harness_files))
        with self.assertRaisesRegex(ValueError, 'Bundle revision changed'):
            inventory_proof.admission(lab, other, settings, self.artifact)

    def test_reject_gated_recipe_or_changed_archive_before_submission(self):
        args = options('--inventory-only', '--trusted-compiler')
        package = lab.CONFIG['desktops'][args.desktop]['package']
        identity = dict(self.snapshot, comparisonTheme='dark')
        for category, artifact, message in (
                ('gated', self.artifact, 'local recipe'),
                ('local', dict(self.artifact, archiveSha256=WRONG), 'archive changed')):
            with self.subTest(category=category):
                self.plan_recipes(args.recipe, category)
                with patch.object(lab, 'LOGS', self.root), self.assertRaisesRegex(lab.Failed, message):
                    lab.checks(self.harness, args.desktop, None, args.recipe, package, args.node, 15,
                               archive=self.archive, identity=identity, session=self.compiler.jobs, inventory=artifact)
                self.start.assert_not_called()

    def test_after_rejects_missing_or_changed_proof_at_each_location(self):
        directory = self.root / 'after'
        directory.mkdir()
        args = options('--inventory-only', '--trusted-compiler')
        folder, settings, report = self.submit(args, directory)
        rows, docs = self.write_evidence(folder, settings)
        settings_path = folder / 'source.json'
        for path, original in {settings_path: settings, **docs}.items():
            for missing in (False, True):
                with self.subTest(path=path.name, missing=missing):
                    doc = deepcopy(original)
                    if path == settings_path:
                        parent, key = doc, 'inventory'
                        wrong = deepcopy(doc[key])
                        wrong['proof']['inventoryTreeSha256'] = WRONG
                    else:
                        parent = self.attestation(path, doc)
                        key, wrong = 'inventorySha256', WRONG
                    if missing:
                        del parent[key]
                    else:
                        parent[key] = wrong
                    path.write_text(json.dumps(doc))
                    with self.assertRaisesRegex(lab.Failed, 'did not attest the selected private inventory'):
                        compare.frames(self.harness, args, report, 'after', directory, rows)
                    path.write_text(json.dumps(original))
        report['after']['artifact'] = dict(self.artifact, files={'other.controls.json': WRONG})
        with self.assertRaisesRegex(lab.Failed, 'did not attest the selected private inventory'):
            compare.frames(self.harness, args, report, 'after', directory, rows)

    def test_reject_inventory_on_the_before_side_or_with_the_option_off(self):
        directory = self.root / 'before'
        directory.mkdir()
        args = options('--inventory-only', '--trusted-compiler')
        folder, settings, report = self.submit(args, directory)
        rows, docs = self.write_evidence(folder, settings)
        full = options('--trusted-compiler')
        with self.assertRaisesRegex(lab.Failed, 'Unexpected inventory in a full comparison'):
            compare.frames(self.harness, full, report, 'after', directory, rows)

        report.update(baseline=COMMIT, before={})
        settings['privateSource']['kind'] = 'commit'
        del settings['inventory']
        (folder / 'source.json').write_text(json.dumps(settings))
        for path, doc in docs.items():
            target = self.attestation(path, doc)
            del target['inventorySha256']
            path.write_text(json.dumps(doc))
        observed = compare.frames(self.harness, args, report, 'before', directory, rows)
        self.assertEqual(observed.interactions, {'fixture': ('passed', [])})

        plan_path = next(path for path in docs if path.name == 'run.json')
        plan_path.write_text(json.dumps(dict(docs[plan_path], inventorySha256=WRONG)))
        with self.assertRaisesRegex(lab.Failed, 'Unexpected inventory in a full comparison'):
            compare.frames(self.harness, args, report, 'before', directory, rows)
