"""Synthetic controller fixtures only. No renderer, desktop, package tools or cluster."""
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import baseline
from compare import lab
import inventory_transport as transport

PACKAGE = 'ubuntu26.04'
COMMIT = 'a' * 40
TREE = 'b' * 40
VERSION = '26.1226.42~dev+g' + COMMIT[:12]
DEB = 'putgd/putgd_' + VERSION + '_amd64.deb'
INFO = 'putgd/build-info.json'
SUMS = 'putgd/SHA256SUMS'
MANIFEST = 'catalog/manifest.json'
FIELD = 'catalog/01-history-list.controls.json'
TEXT = 'catalog/01-history-list.text.json'
LEDGER = 'catalog/widths/widths-captures.json'
EXTRA = 'catalog/00-tray-upload-status'
MENU = 'catalog/00-tray-menu-idle'
PILL = 'catalog/46a-capture-countdown.controls.json'
REF = 'e' * 64


def digest(data):
    return sha256(data).hexdigest()


def sums(data):
    return f"{digest(data)}  {DEB.split('/')[1]}\n".encode()


def fixture():
    build = dict(schemaVersion=1, gitCommit=COMMIT, gitTree=TREE, commitCount=42,
                 baseVersion='26.1226.42', packageVersion=VERSION, version=VERSION.replace('~', '-'),
                 dirty=False, sourceProvenance='git')
    inputs = dict(schema=1, package=PACKAGE, build=build, settings=dict(lab.CONFIG['packages'][PACKAGE]),
                  image='builder@sha256:' + 'c' * 64, controllerAndChartSha256='d' * 64)
    files = {'putgd': None, 'catalog': None, DEB: b'synthetic package', INFO: baseline.encode(build)}
    files[SUMS] = sums(files[DEB])
    captures = []

    def state(stem):
        name = stem.split('/')[-1]
        capture = dict(file=name + '.png', width=40, height=20)
        if stem in transport.NO_SIDECARS:
            return capture
        capture['controls'] = name + '.controls.json'
        row = {'class': 'Widget', 'name': 'sample', 'text': '', 'enabled': True, 'rect': [0, 0, 40, 20]}
        rows = [dict(row, kind='field', echo=2, readOnly=False, sensitive=True),
                dict(row, kind='text-area', name='propertyOnly', sensitive=True)]
        cls = 'Widget'
        if stem in transport.MENUS:
            rows = [dict(row, kind='menu-item', submenu=False)]
            cls = 'QMenu'
        elif stem == '46a-capture-countdown':
            rows = [dict(row, kind='button', name='captureCountdown')]
        if stem not in transport.MENUS:
            widget = {'path': '', 'class': cls, 'visible': False, 'text': 'hidden fixture'}
            files['catalog/' + stem + '.text.json'] = baseline.encode({'class': cls, 'widgets': [widget]})
        files['catalog/' + stem + '.controls.json'] = baseline.encode(
            {'class': cls, 'width': 40, 'height': 20, 'controls': rows, 'keys': []})
        return capture

    state('00-tray-upload-status')
    for stem in sorted(transport.REQUIRED | {'29a-editor-saving', 'additional-state'}):
        captures.append(state(stem))
    widths = [f'width-{i}' for i in range(52)]
    large = [f'large-{i}' for i in range(11)] + sorted(
        stem.split('/')[1] for stem in transport.NO_SIDECARS if stem.startswith('large-text/'))
    for folder, names in [('widths', widths), ('widths-large-text', widths), ('large-text', large)]:
        files['catalog/' + folder] = None
        ledger = [state(folder + '/' + name) for name in names]
        index = 'large-text-captures.json' if folder == 'large-text' else 'widths-captures.json'
        files[f'catalog/{folder}/{index}'] = baseline.encode(ledger)
        for child in ledger:
            captures.append(dict(file=folder + '/' + child['file'], width=40, height=20))
    files[MANIFEST] = baseline.encode(dict(kind='synthetic-ui-inventory', build=build, qtVersion='6.8.1',
        platform='offscreen', scope=baseline.SCOPE, desktopAcceptance=False, networkActions=0,
        credentialFixture='synthetic session only', sourceReads=0, skippedCaptures=[], images=[], captures=captures))
    return inputs, files


def catalog_hashes(files):
    return {name[8:]: digest(data) for name, data in files.items()
            if name.startswith('catalog/') and data is not None}


def archive(files, extra=()):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w', format=tarfile.GNU_FORMAT) as tar:
        for name, data in [*files.items(), *extra]:
            entry = tarfile.TarInfo(name)
            entry.uid = 123
            if data is None:
                entry.type = tarfile.DIRTYPE
                tar.addfile(entry)
            elif data in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                entry.type = data
                entry.linkname = MANIFEST
                tar.addfile(entry)
            else:
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
    stream.seek(0)
    return stream


class InventoryTransfer(unittest.TestCase):
    def setUp(self):
        self.inputs, self.files = fixture()
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'clean.tar'

    def inspect(self, files, *, extra=(), inputs=None):
        self.path.write_bytes(archive(files, extra).getvalue())
        return transport.inspect_inventory(lab, self.path, self.inputs if inputs is None else inputs)

    def reject(self, files, **options):
        with self.assertRaises((ValueError, lab.Failed)) as caught:
            self.inspect(files, **options)
        self.assertNotIn('hidden fixture', str(caught.exception))

    def test_sanitized_inventory_matches_gnu_and_is_distinct_from_baseline(self):
        # Run the producer's GNU pipeline on a separate fixture tree.
        root = self.path.parent / 'catalog'
        for name, data in self.files.items():
            if name.startswith('catalog/') and data is not None:
                path = self.path.parent / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        payload = b''
        for command in (['find', '.', '-type', 'f', '-print0'], ['env', 'LC_ALL=C', 'sort', '-z'],
                        ['xargs', '-0', 'sha256sum'], ['sha256sum']):
            payload = subprocess.run(command, cwd=root, input=payload, stdout=subprocess.PIPE, check=True).stdout
        expected = payload.split()[0].decode('ascii')
        with self.path.open('wb') as output:
            lab.take_private_build(archive(self.files), output, PACKAGE)
        artifact = transport.inspect_inventory(lab, self.path, self.inputs)
        self.assertEqual(artifact, dict(build=self.inputs['build'], file=DEB[6:],
            packageSha256=digest(self.files[DEB]), archiveSha256=digest(self.path.read_bytes()),
            catalogManifestSha256=digest(self.files[MANIFEST]), inventoryTreeSha256=expected,
            files=catalog_hashes(self.files)))
        with self.assertRaises(ValueError):
            baseline.inspect_build(lab, self.path, self.inputs)

    def test_tar_order_and_implicit_directories_do_not_affect_tree(self):
        files = {k: v for k, v in reversed(self.files.items()) if v is not None}
        original = self.inspect(self.files)
        artifact = self.inspect(files)
        self.assertNotEqual(artifact['archiveSha256'], original['archiveSha256'])
        self.assertEqual(artifact['inventoryTreeSha256'], original['inventoryTreeSha256'])
        self.assertEqual(artifact['files'], catalog_hashes(self.files))

    def test_configured_native_targets(self):
        for package in ('ubuntu24.04', 'ubuntu26.04', 'debian13', 'fedora44', 'fedora45'):
            with self.subTest(package=package):
                settings = dict(lab.CONFIG['packages'][package])
                inputs = dict(self.inputs, package=package, settings=settings)
                files = self.files.copy()
                if package.startswith('fedora'):
                    name = f'putgd-{VERSION}-1.fc{package[6:]}.x86_64.rpm'
                    files['putgd/' + name] = files.pop(DEB)
                    files[SUMS] = f"{digest(self.files[DEB])}  {name}\n".encode()
                    self.reject(self.files, inputs=inputs)
                    self.reject(files)
                    other = 'fedora45' if package == 'fedora44' else 'fedora44'
                    self.reject(files, inputs=dict(inputs, package=other, settings=lab.CONFIG['packages'][other]))
                else:
                    name = DEB[6:]
                with self.path.open('wb') as output:
                    lab.take_private_build(archive(files), output, package)
                result = transport.inspect_inventory(lab, self.path, inputs)
                self.assertEqual(result['file'], name)
                self.assertEqual(result['packageSha256'], digest(files['putgd/' + name]))
                self.assertEqual(result['files'], catalog_hashes(files))

    def test_recipe_validation(self):
        for changes in (dict(image='mutable'), dict(image='builder@sha256:' + '0' * 64),
                        dict(controllerAndChartSha256=''), dict(package='ubuntu24.04'),
                        dict(schema=True), dict(settings={'format': 'RPM'})):
            with self.subTest(changes=changes):
                self.reject(self.files, inputs=dict(self.inputs, **changes))

    def test_package_checksum_name_and_full_build_identity(self):
        self.reject({**self.files, DEB: b'', SUMS: sums(b'')})
        self.reject({**self.files, SUMS: self.files[SUMS].rstrip()})
        self.reject({**self.files, DEB: b'replaced'})
        wrong = self.files.copy()
        wrong[DEB.replace(COMMIT[:12], 'e' * 12)] = wrong.pop(DEB)
        self.reject(wrong)
        for change in (dict(gitCommit=COMMIT[:12] + 'e' * 28), dict(gitTree='e' * 40),
                       dict(dirty=0), dict(dirty=True), dict(sourceProvenance='supplied'),
                       dict(commitCount=43), dict(version='other'), dict(schemaVersion=True)):
            with self.subTest(change=change):
                build = dict(self.inputs['build'], **change)
                self.reject({**self.files, INFO: baseline.encode(build)})
                self.manifest(build=build)

    def test_current_build_is_supplied_by_controller(self):
        # A different full commit with the same short ID keeps the package name.
        build = dict(self.inputs['build'], gitCommit=COMMIT[:12] + 'e' * 28, gitTree='f' * 40)
        inputs = dict(self.inputs, build=build)
        manifest = dict(json.loads(self.files[MANIFEST]), build=build)
        files = {**self.files, INFO: baseline.encode(build), MANIFEST: baseline.encode(manifest)}
        self.reject(files)
        self.reject(self.files, inputs=inputs)
        self.assertEqual(self.inspect(files, inputs=inputs)['build'], build)
        for change in (dict(dirty=True), dict(sourceProvenance='supplied'), dict(gitTree='0' * 40),
                       dict(commitCount=43), dict(schemaVersion=True), dict(version='other')):
            wrong = dict(build, **change)
            self.reject({**files, INFO: baseline.encode(wrong), MANIFEST: baseline.encode(dict(manifest, build=wrong))},
                        inputs=dict(inputs, build=wrong))

    def manifest(self, **changes):
        doc = dict(json.loads(self.files[MANIFEST]), **changes)
        self.reject({**self.files, MANIFEST: baseline.encode(doc)})

    def test_full_render_shard_or_unclean_manifest(self):
        for change in (dict(kind='synthetic-ui-catalog'), dict(images=['about.png']), dict(sequence={}),
                       dict(inventoryShardSha256=REF), dict(skippedCaptures=['skipped']), dict(qtVersion=''),
                       dict(sourceReads=False), dict(networkActions=1), dict(desktopAcceptance=0),
                       dict(platform='other'), dict(scope=dict(baseline.SCOPE, review=1)),
                       dict(scope=dict(baseline.SCOPE, parts=[])), dict(credentialFixture='other')):
            with self.subTest(change=change):
                self.manifest(**change)

    def test_missing_mixed_duplicate_or_unexpected_entries(self):
        for name in (MANIFEST, INFO, SUMS, DEB, FIELD, TEXT, LEDGER, 'catalog/large-text',
                     EXTRA + '.controls.json', EXTRA + '.text.json', MENU + '.controls.json',
                     'catalog/widths-large-text/width-0.text.json', 'catalog/large-text/large-0.controls.json'):
            files = self.files.copy()
            del files[name]
            with self.subTest(missing=name):
                self.reject(files)
        for name in ('catalog/a.png', 'catalog/catalog-check.json', 'catalog/30-review.json',
                     'catalog/tray-native-layout.txt', 'catalog/unused.controls.json', MENU + '.text.json',
                     'catalog/29a-editor-saving.text.json', 'catalog/widths/manifest.json',
                     '/catalog/bad.json', 'catalog/../bad.json', 'catalog//bad.json', 'catalog/new',
                     'catalog/a\\b.text.json', 'catalog/a\nb.text.json', 'catalog/é.text.json'):
            with self.subTest(extra=name):
                content = self.files[FIELD if name.endswith('.controls.json') else TEXT]
                self.reject({**self.files, name: content if name != 'catalog/new' else None})
        for name, data in ((FIELD, self.files[FIELD]), ('catalog', None), ('catalog/link.json', tarfile.SYMTYPE),
                           ('catalog/hard.json', tarfile.LNKTYPE), (DEB.replace(COMMIT[:12], 'e' * 12), b'other')):
            self.reject(self.files, extra=[(name, data)])

    def test_state_and_child_declarations(self):
        rows = json.loads(self.files[MANIFEST])['captures']
        for change in (dict(file='../bad.png'), dict(controls='elsewhere.controls.json'),
                       dict(width=True), dict(height=21), dict(part='main-1')):
            self.manifest(captures=[dict(rows[0], **change), *rows[1:]])
        self.manifest(captures=rows + [rows[0]])
        self.manifest(captures=[r for r in rows if r['file'] != '46a-capture-countdown.png'])
        self.manifest(captures=rows[:-1])
        self.manifest(captures=[*rows[:-1], dict(rows[-1], controls='other.controls.json')])
        children = json.loads(self.files[LEDGER])
        for bad in (children[::-1], children[1:], [dict(children[0], height=True), *children[1:]],
                    [dict(children[0], controls='wrong.controls.json'), *children[1:]]):
            self.reject({**self.files, LEDGER: baseline.encode(bad)})

    def test_consistent_but_short_width_sweeps(self):
        files = self.files.copy()
        doc = json.loads(files[MANIFEST])
        for folder in ('widths', 'widths-large-text'):
            name = f'catalog/{folder}/widths-captures.json'
            rows = json.loads(files[name])
            stem = rows.pop()['file'][:-4]
            files[name] = baseline.encode(rows)
            doc['captures'] = [row for row in doc['captures'] if row['file'] != f'{folder}/{stem}.png']
            for suffix in ('.text.json', '.controls.json'):
                del files[f'catalog/{folder}/{stem}{suffix}']
        files[MANIFEST] = baseline.encode(doc)
        self.reject(files)

    def test_sensitive_flags_geometry_and_malformed_json(self):
        doc = json.loads(self.files[FIELD])
        for change in (dict(sensitive=False), dict(sensitive=1), dict(echo=True), dict(echo=4),
                       dict(rect=[0, 0, False, 20])):
            bad = dict(doc, controls=[dict(doc['controls'][0], **change)])
            self.reject({**self.files, FIELD: baseline.encode(bad)})
        del doc['controls'][0]['sensitive']
        self.reject({**self.files, FIELD: baseline.encode(doc)})
        pill = json.loads(self.files[PILL])
        pill['controls'][0]['rect'][2] -= 1
        self.reject({**self.files, PILL: baseline.encode(pill)})
        for bad in (b'', b'\xff', self.files[FIELD].replace(b'"echo":2', b'"echo":NaN'),
                    self.files[FIELD].replace(b'"echo":2', b'"echo":0,"echo":2')):
            self.reject({**self.files, FIELD: bad})

    def test_invalid_shortcuts_text_and_sensitivity(self):
        controls = json.loads(self.files[FIELD])
        key = dict(keys=['Ctrl+F'], enabled=True, context=1, name='find', text='Find')
        widgets = json.loads(self.files[TEXT])
        widget = dict(widgets['widgets'][0], accessibleName='Search', items=['A'], tabs=[{'text': 'Find'}])
        self.inspect({**self.files, FIELD: baseline.encode(dict(controls, keys=[key])),
                      TEXT: baseline.encode(dict(widgets, widgets=[widget]))})
        for change in (dict(context=True), dict(enabled=1), dict(keys=[]), dict(keys=[False])):
            self.reject({**self.files, FIELD: baseline.encode(dict(controls, keys=[dict(key, **change)]))})
        for change in (dict(visible=1), dict(accessibleName=[]), dict(items=[0]), dict(tabs=[{'text': False}])):
            self.reject({**self.files, TEXT: baseline.encode(dict(widgets, widgets=[dict(widget, **change)]))})
        pill = json.loads(self.files[PILL])
        pill['controls'][0]['sensitive'] = True
        self.reject({**self.files, PILL: baseline.encode(pill)})

    def test_fresh_digest_covers_every_raw_byte_including_manifest(self):
        original = self.inspect(self.files)
        controls = json.loads(self.files[FIELD])
        del controls['controls'][1]['sensitive']
        manifest = json.loads(self.files[MANIFEST])
        rows = manifest['captures']
        rows[0], rows[1] = rows[1], rows[0]
        for path, data in ((FIELD, baseline.encode(controls)), (TEXT, self.files[TEXT].replace(b'hidden', b'edited')),
                           (LEDGER, self.files[LEDGER] + b'\n'), (MANIFEST, self.files[MANIFEST] + b'\n'),
                           (MANIFEST, baseline.encode(manifest))):
            with self.subTest(path=path):
                changed = self.inspect({**self.files, path: data})
                self.assertNotEqual(original['inventoryTreeSha256'], changed['inventoryTreeSha256'])
                self.assertEqual(changed['files'], {**original['files'], path[8:]: digest(data)})
                self.assertEqual(changed['catalogManifestSha256'], changed['files']['manifest.json'])

    def test_truncation_trailer_and_limits(self):
        data = archive(self.files).getvalue()
        for raw in (data[:513], data[:-10240], data + b'X'):
            self.path.write_bytes(raw)
            with self.assertRaises((ValueError, lab.Failed)):
                transport.inspect_inventory(lab, self.path, self.inputs)
        for module, field, value in ((lab, 'MAX_ENTRIES', 4), (lab, 'BUILD_BYTES', len(data) - 1),
                                     (transport, 'LIMIT', len(self.files[MANIFEST]) - 1),
                                     (transport, 'CATALOG_LIMIT', len(self.files[MANIFEST]))):
            with patch.object(module, field, value):
                self.reject(self.files)
