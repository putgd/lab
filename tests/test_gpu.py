"""Offline contracts for lab checks --gpu."""
from importlib.machinery import SourceFileLoader
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    loader = SourceFileLoader(name, str(ROOT / path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


lab = load('lab', 'lab')
gpu = load('gpu', 'charts/desktop/gpu.py')


class Selection(unittest.TestCase):
    def test_cli_both_build_types_and_default(self):
        for source, vendor in [(False, None), (False, 'intel'), (True, 'amd')]:
            argv = ['lab', 'checks', *(['--source', '.'] if source else ['26.1225.1']), 'one', '--desktop', 'ubuntu']
            if vendor:
                argv.extend(['--gpu', vendor])
            with tempfile.TemporaryDirectory() as root, patch.object(sys, 'argv', argv), \
                    patch.object(lab, 'LOGS', Path(root) / 'logs'), patch.object(lab.signal, 'signal'), \
                    patch.object(lab, 'Harness'), patch.object(lab, 'Source'), patch.object(lab, 'build'), \
                    patch.object(lab, 'private_recipes', return_value='one'), \
                    patch.object(lab, 'checks', return_value=[dict(result='passed')]) as check:
                self.assertEqual(lab.main(), 0)
                self.assertEqual(check.call_args.kwargs['gpu'], vendor)

    def test_node_intersection_before_build(self):
        self.assertEqual(lab.gpu_nodes('intel', ''), ['lab66', 'lab74'])
        self.assertEqual(lab.gpu_nodes('intel', 'lab74'), ['lab74'])
        self.assertEqual(lab.gpu_nodes('amd', ''), ['lab71'])
        for vendor, node in [('amd', 'lab66'), ('intel', 'lab71'), ('intel', 'other')]:
            argv = ['lab', 'checks', '--source', '.', 'one', '--gpu', vendor, '--node', node]
            with patch.object(sys, 'argv', argv), patch.object(lab, 'Harness') as harness, self.assertRaises(lab.Failed):
                lab.main()
            harness.assert_not_called()

    @unittest.skipUnless(shutil.which('helm'), 'needs Helm')
    def test_required_affinity_and_unmodified_default(self):
        def render(*options):
            return subprocess.check_output(['helm', 'template', 'checks-example', ROOT / 'charts/desktop',
                                            '--set', 'image=fixture,test=driver,node=lab74', *options], text=True)

        ordinary = render()
        self.assertIn('nodeSelector: { kubernetes.io/hostname: lab74 }', ordinary)
        self.assertNotIn('nodeAffinity:', ordinary)
        self.assertNotIn('gpu.py:', ordinary)
        job = render('--set', 'settings.gpu=intel,gpuNodes={lab66,lab74}')
        for expected in ('gpu.py:', 'requiredDuringSchedulingIgnoredDuringExecution:', 'operator: In',
                         'values: ["lab66","lab74"]', 'nodeSelector: { kubernetes.io/hostname: lab74 }',
                         'lab.put.gd/gpu: 1', 'automountServiceAccountToken: false'):
            self.assertIn(expected, job)


class Device(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(os, 'open', return_value=42))
        self.close = self.enterContext(patch.object(os, 'close'))
        self.info = self.enterContext(patch.object(os, 'fstat')).return_value
        self.info.st_mode, self.info.st_rdev = stat.S_IFCHR, os.makedev(226, 128)
        self.vendor = self.enterContext(patch.object(Path, 'read_text', autospec=True))

    def test_pci_vendor_of_open_render_device(self):
        for name, pci in [('intel', '0x8086'), ('amd', '0x1002')]:
            self.vendor.return_value = pci + '\n'
            receipt = gpu.probe(name)
            self.assertEqual(receipt, dict(requested=name, vendor=name, vendorId=pci,
                                           renderNode='/dev/dri/renderD128', pod=os.uname().nodename))
            self.vendor.assert_called_with(Path('/sys/dev/char/226:128/device/vendor'))
            self.close.assert_called_with(42)

    def test_mismatch_unknown_missing_and_non_render_device(self):
        for value in ('0x1002', '0xffff', ''):
            self.vendor.return_value = value
            with self.assertRaises(RuntimeError):
                gpu.probe('intel')
        self.vendor.side_effect = FileNotFoundError
        with self.assertRaises(FileNotFoundError):
            gpu.probe('intel')
        self.close.assert_called_with(42)
        for mode, number in [(stat.S_IFREG, (226, 128)), (stat.S_IFCHR, (1, 3)), (stat.S_IFCHR, (226, 0))]:
            self.info.st_mode, self.info.st_rdev = mode, os.makedev(*number)
            with self.assertRaises(RuntimeError):
                gpu.probe('intel')
        os.open.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            gpu.probe('intel')


class Receipt(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.receipt = dict(requested='amd', vendor='amd', vendorId='0x1002', renderNode='/dev/dri/renderD128', pod='pod')

    def test_receipt_requires_one_run_exact_device_and_pod(self):
        run = self.root / 'one'
        run.mkdir()
        (run / 'run.json').write_text('{}')
        path = run / 'gpu.json'
        altered = [json.dumps(self.receipt | {key: 'wrong'}) for key in self.receipt]
        for content in (None, '{', 'null', ' ' * 4097, '{}', *altered):
            if content is not None:
                path.write_text(content)
            with self.assertRaises(lab.Failed):
                lab.check_gpu_receipt(self.root, 'amd', 'pod')
        path.write_text(json.dumps(self.receipt))
        lab.check_gpu_receipt(self.root, 'amd', 'pod')
        (self.root / 'two').mkdir()
        (self.root / 'two/run.json').touch()
        with self.assertRaises(lab.Failed):
            lab.check_gpu_receipt(self.root, 'amd', 'pod')

    def test_controller_rejects_wrong_worker_missing_results_and_missing_receipt(self):
        source = SimpleNamespace(commit='a' * 40, bundle=b'')
        archive = self.root / 'package.tar'
        archive.touch()
        with patch.object(lab, 'LOGS', self.root), patch.object(lab, 'start') as start, \
                patch.object(lab, 'pod', return_value='pod'), patch.object(lab, 'remove'), \
                patch.object(lab, 'run', return_value=b'lab66') as run, patch.object(lab, 'follow') as follow, \
                patch.object(lab, 'private_transfer'):
            def check():
                lab.checks(source, 'ubuntu', None, 'one', 'ubuntu26.04', '', 30, gpu='amd', archive=archive, identity={})

            with self.assertRaisesRegex(lab.Failed, 'Unexpected worker'):
                check()
            follow.assert_not_called()
            run.return_value = b'lab71'
            follow.return_value = True
            with self.assertRaisesRegex(lab.Failed, 'Missing GPU'):
                check()

            def logs(name, path, step):
                values = start.call_args.args[2]
                self.assertEqual(values['gpuNodes'], ['lab71'])
                self.assertEqual(values['settings']['gpu'], 'amd')
                rows = [dict(recipe='one', result='passed', seconds=1, reason='ok')]
                step('RESULTS ' + values['settings']['resultsId'] + ' ' + json.dumps(rows))
                return True
            follow.side_effect = logs
            with self.assertRaisesRegex(lab.Failed, 'Expected one GPU'):
                check()
