"""The container that notes resets of the graphics chip beside a desktop. No registry, no cluster."""
import contextlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_source import lab

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / 'charts/desktop'
spec = importlib.util.spec_from_file_location('graphics', CHART / 'graphics.py')
graphics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(graphics)

# As lab69 wrote it on 2026-12-31.
HANG = '''<5>[  290.519514] i915 0000:00:02.0: [drm] Resetting rcs0 for preemption time out
<6>[  290.529298] i915 0000:00:02.0: [drm] GPU HANG: ecode 9:1:85dffffb, in krfb [14017]
'''


LATER = HANG.replace('290.', '300.').replace('krfb', 'labwc')


class Log(unittest.TestCase):
    def resets(self, log):
        return list(graphics.resets(log).values())

    def test_a_reset_is_counted_once_and_names_the_program(self):
        self.assertEqual(self.resets(HANG), ['krfb'])

    def test_every_kind_of_reset_counts(self):
        for line, program in [
                ('i915 0000:00:02.0: [drm] GPU HANG: ecode 9:1:85dffffb, in Web Content [7]', 'Web_Content'),
                ('i915 0000:00:02.0: [drm] GPU HANG: ecode 9:0:00000000', 'unknown'),
                ('amdgpu 0000:04:00.0: amdgpu: ring gfx_0.0.0 timeout, signaled seq=5, emitted seq=7', 'unknown'),
                ('amdgpu 0000:04:00.0: amdgpu: GPU reset begin!', 'unknown')]:
            self.assertEqual(self.resets('<3>[    7.000001] ' + line + '\n'), [program], line)

    def test_other_lines_and_other_writers_do_not_count(self):
        hang = 'i915 0000:00:02.0: [drm] GPU HANG: ecode 9:1:85dffffb, in krfb [7]'
        for line in ('<6>[    7.000001] i915 0000:00:02.0: [drm] GuC firmware loaded',
                     '<30>[    7.000001] ' + hang,                                  # not the kernel
                     f"<6>[    7.000001] overlayfs: failed to resolve '{hang}'",    # a file with that name
                     f'<6>[    7.000001] traps: \r<6>[    7.000001] {hang}',        # a program with that name
                     hang[5:]):                                                     # the oldest line is often cut
            self.assertEqual(self.resets(line + '\n'), [], line)

    def test_a_program_cannot_write_more_than_its_name(self):
        for name, clean in (('\x1b[31m é"\\ 1 passed', '31m_1_passed'), ('"\r"', 'unknown'), ('x' * 50, 'x' * 32)):
            self.assertEqual(self.resets(f'<6>[    7.000001] i915 0000:00:02.0: [drm] GPU HANG: ecode 9, in {name} [7]\n'), [clean])


class Watch(unittest.TestCase):
    def setUp(self):
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'resets'
        self.enterContext(patch.object(graphics, 'RESETS', self.file))
        self.enterContext(patch.object(graphics.signal, 'signal'))
        self.pause = self.enterContext(patch.object(graphics.signal, 'pause'))
        self.enterContext(patch.object(graphics.time, 'sleep'))
        self.enterContext(patch.object(graphics.time, 'time', return_value=1798700000.4))

    def watch(self, *logs):
        """What the file holds after these looks at the log."""
        self.file.unlink(missing_ok=True)
        with patch.object(graphics, 'read', side_effect=[*logs, KeyboardInterrupt]), self.assertRaises(KeyboardInterrupt):
            graphics.main()
        return self.file.read_text()

    def test_only_resets_since_the_start_are_written_and_each_once(self):
        self.assertEqual(self.watch(HANG, HANG, HANG + LATER, HANG + LATER, LATER), '1798700000 labwc\n')

    def test_the_file_is_there_before_the_first_reset(self):
        self.assertEqual(self.watch(HANG), '')

    def test_lines_out_of_order_or_at_the_same_time_count_once(self):
        earlier = '<6>[  290.529290] x: written by another processor\n'
        self.assertEqual(self.watch(HANG + earlier, HANG + earlier, HANG + earlier), '')
        cause, hang = HANG.replace('290.519514', '290.529298').splitlines(keepends=True)
        self.assertEqual(self.watch(cause, cause + hang), '1798700000 krfb\n')

    def test_two_lines_about_one_reset_are_one(self):
        amd = '<3>[    8.0] amdgpu 0000:04:00.0: amdgpu: ring gfx_0.0.0 timeout\n<6>[    8.1] amdgpu 0000:04:00.0: amdgpu: GPU reset begin!\n'
        self.assertEqual(self.watch('', amd), '1798700000 unknown\n')

    def test_without_the_log_there_is_no_file_and_the_container_stays(self):
        for answers in ([PermissionError(1, 'no')], [HANG, PermissionError(1, 'no')], [ValueError('<6>[ 1.0] a line of the log')]):
            self.pause.reset_mock()
            with patch.object(graphics, 'read', side_effect=answers), patch('builtins.print') as said:
                graphics.main()
            self.assertFalse(self.file.exists())
            self.assertIn('stay unnoticed', said.call_args.args[0])
            self.assertNotIn('a line of the log', said.call_args.args[0])
            self.pause.assert_called_once()

    def test_a_reset_that_was_written_stays_when_the_log_is_lost(self):
        with patch.object(graphics, 'read', side_effect=['', HANG, OSError(28, 'full')]), contextlib.redirect_stdout(None):
            graphics.main()
        self.assertEqual(self.file.read_text(), '1798700000 krfb\n')


class Process(unittest.TestCase):
    def test_it_ends_at_once_with_its_desktop(self):
        """As it is here, without the right to read the log, or without its folder."""
        process = subprocess.Popen([sys.executable, '-I', CHART / 'graphics.py'], stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.assertIn('stay unnoticed', process.stdout.readline())
        self.assertIsNone(process.poll())
        process.terminate()
        self.assertEqual(process.wait(5), 0)


@unittest.skipUnless(shutil.which('helm'), 'needs Helm')
class Chart(unittest.TestCase):
    def render(self, name='checks-trial', **values):
        values = {'image': 'desktop:1', 'test': 'driver', 'graphics': True, 'settings': {'profile': 'any', 'recipes': 'x.y'}, **values}
        return subprocess.run(['helm', 'template', name, CHART, '-f', '-'], input=json.dumps(values), check=True,
                              capture_output=True, text=True).stdout

    def test_every_desktop_with_checks_has_one(self):
        arch = {'putgd': 'putgd:1-archlinux', 'settings': {'profile': 'omarchy-hyprland-wayland', 'recipes': 'x.y'}}
        for values in ({}, {'idle': 3600}, {'private': True}, {'sftp': 'sftp:2'}, arch, {**arch, 'sftp': 'sftp:2'}):
            with self.subTest(values=values):
                job = self.render(**values).split('kind: Job')[1]
                self.assertEqual(job.count('initContainers:'), 1)
                beside, desktop = job.split('      initContainers:')[1].split('      containers:')
                beside = beside.split('- name: graphics\n')[1].split('        - name: ')[0]
                self.assertIn('image: localhost:30500/desktop:1', beside)
                self.assertIn('restartPolicy: Always', beside)
                self.assertIn('command: [python3, -I, /graphics.py]', beside)  # NixOS has no shell before it has booted
                self.assertIn('/sw/bin', beside)
                self.assertIn('capabilities: { drop: [ALL], add: [SYSLOG] }', beside)
                self.assertIn('readOnlyRootFilesystem: true', beside)
                self.assertNotIn('lab.put.gd/gpu', beside)
                self.assertIn('{ name: graphics, mountPath: /lab-graphics, readOnly: true }', desktop)
                self.assertNotIn('SYSLOG', desktop)

    def test_other_desktops_have_none(self):
        arch = {'putgd': 'putgd:1-archlinux', 'settings': {'profile': 'omarchy-hyprland-wayland', 'recipes': 'x.y'}}
        for values, others in (({}, 0), ({'test': '', 'graphics': True}, 0), (arch, 1), ({'sftp': 'sftp:2'}, 1), ({**arch, 'sftp': 'sftp:2'}, 1)):
            with self.subTest(values=values):
                rendered = self.render(**{'graphics': False, **values})
                self.assertNotIn('graphics', rendered)
                self.assertEqual(rendered.count('initContainers:'), others)


def pods(state, desktop=None):
    status = dict(phase='Pending', initContainerStatuses=[dict(name='graphics', state=state)],
                  containerStatuses=[dict(name='desktop', state=desktop or dict(waiting=dict(reason='PodInitializing')))])
    return json.dumps(dict(items=[dict(metadata=dict(name='the-pod'), status=status)])).encode()


class NeverInTheWay(unittest.TestCase):
    """A desktop runs its checks also where the container beside it can't start."""
    def setUp(self):
        self.enterContext(patch.object(lab, 'LOGS', Path(self.enterContext(tempfile.TemporaryDirectory()))))
        self.enterContext(patch.object(lab.time, 'sleep'))
        self.enterContext(patch('builtins.print'))

    def test_one_that_does_not_start_is_noticed(self):
        for reason in ('RunContainerError', 'CrashLoopBackOff', 'CreateContainerError'):
            with patch.object(lab, 'run', return_value=pods(dict(waiting=dict(reason=reason)))), \
                    self.assertRaisesRegex(lab.Unwatched, reason):
                lab.pod('checks-a', 'kde')

    def test_one_slow_moment_is_none(self):
        bad, good = pods(dict(waiting=dict(reason='RunContainerError'))), pods(dict(running={}), dict(running={}))
        with patch.object(lab, 'run', side_effect=[bad, bad, good]):
            self.assertEqual(lab.pod('checks-a', 'kde'), 'the-pod')

    def test_a_missing_image_is_the_desktops_own_problem(self):
        with patch.object(lab, 'run', return_value=pods(dict(waiting=dict(reason='ImagePullBackOff', message='not found')))), \
                self.assertRaisesRegex(lab.Failed, 'kde does not start: ImagePullBackOff: not found') as caught:
            lab.pod('checks-a', 'kde')
        self.assertNotIsInstance(caught.exception, lab.Unwatched)

    def test_the_desktop_starts_again_without_it_and_the_first_is_removed(self):
        class Ready(Exception):
            pass

        class Session(lab.SessionJobs):
            pass
        for session in (None, Session()):
            begun, gone = [], []
            owner = lab if session is None else session
            with patch.object(owner, 'start', lambda name, chart, values: begun.append((name, values.get('graphics')))), \
                    patch.object(owner, 'remove', lambda name: gone.append((name, len(begun)))), \
                    patch.object(lab, 'pod', side_effect=[lab.Unwatched('no'), Ready()]) as asked, self.assertRaises(Ready):
                if session is None:
                    lab.checks(None, 'kubuntu', '1-nightly', 'text.three_ways', 'ubuntu26.04', '', 5)
                else:
                    lab.checks(SimpleNamespace(commit='0' * 40), 'kubuntu', None, 'text.three_ways', 'ubuntu26.04', '', 5,
                               archive=Path('a.tar'), identity={}, session=session)
            (first, watched), (second, unwatched) = begun
            self.assertNotEqual(first, second)
            self.assertEqual((watched, bool(unwatched)), (True, False))
            self.assertEqual(gone, [(first, 1)])
            self.assertEqual([call.args[0] for call in asked.call_args_list], [first, second])


if __name__ == '__main__':
    unittest.main()
