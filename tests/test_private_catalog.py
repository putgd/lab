"""Exercise the private catalog block without touching a package manager or desktop."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = (Path(__file__).resolve().parents[1] / 'charts/build/build.sh').read_text()
CATALOG = SCRIPT.split('step "Rendering the private UI catalog"', 1)[1].split('  mkdir /work/putgd', 1)[0]
SETUP = '''set -euo pipefail
src=$PWD
bash() { echo "install $*"; }
nproc() { echo 2; }
python3() { echo "validate $*"; }
'''


class PrivateCatalog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'build/release').mkdir(parents=True)
        (self.root / 'bin').mkdir()

    def run_block(self, *, session='', fmt='DEB', missing='', real=False, seed=''):
        for command in ('Xvfb', 'xvfb-run'):
            if command != missing:
                (self.root / 'bin' / command).symlink_to('/bin/true')
        script = SETUP
        if not real:
            script += 'cmake() { echo "cmake $*"; }\n'
            renderer = self.root / 'build/release/putgd-ui-catalog'
            renderer.write_text('#!/bin/sh\necho "render $QT_QPA_PLATFORM $PUTGD_CATALOG_THEME $1"\n')
            renderer.chmod(0o755)
        env = dict(os.environ, FORMAT=fmt, COMPILER_SESSION=session, COMPILER_SEED=seed, PATH=f'{self.root}/bin')
        if real:
            env['PATH'] += os.pathsep + os.environ['PATH']
        else:
            (self.root / 'bin/cat').symlink_to(shutil.which('cat'))
        result = subprocess.run(['/bin/bash', '-c', script + CATALOG], cwd=self.root, env=env,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout

    def test_installed_tools_still_build_render_and_validate(self):
        log = self.run_block()
        self.assertNotIn('install ', log)
        self.assertNotIn('CMAKE_CXX_FLAGS_RELEASE', log)
        self.assertIn('--target putgd-ui-catalog', log)
        self.assertIn('render offscreen dark /work/catalog', log)
        self.assertIn('render_problem(Path("/work/catalog"))', log)

    def test_seeded_comparison_uses_the_full_parallel_renderer(self):
        log = self.run_block(session='worktree', seed='a' * 64)
        self.assertIn('install tools/ci/install-packages.sh xvfb libfaketime', log)
        self.assertIn('--scheme dark --output /work/catalog --sharded', log)
        self.assertIn('render_problem(Path("/work/catalog"))', log)
        self.assertNotIn('render offscreen', log)

    def test_missing_server(self):
        self.assertIn('install tools/ci/install-packages.sh xvfb', self.run_block(missing='Xvfb'))

    def test_missing_wrapper(self):
        self.assertIn('install tools/ci/install-packages.sh xorg-x11-server-Xvfb',
                      self.run_block(fmt='RPM', missing='xvfb-run'))

    def test_seed_and_build_reuse_the_same_private_catalog_inputs(self):
        log = self.run_block(session='worktree')
        self.assertNotIn('CMAKE_CXX_FLAGS_RELEASE', log)
        self.assertIn('CMAKE_PROJECT_putgd_INCLUDE', log)
        self.assertIn('render offscreen dark /work/catalog', log)

    @unittest.skipUnless(all(shutil.which(c) for c in ('cmake', 'ninja', 'c++')), 'needs a native build image')
    def test_ninja_reuses_the_library_but_rebuilds_the_review_timer(self):
        (self.root / 'CMakePresets.json').write_text('''{
          "version": 5, "configurePresets": [{"name":"release","generator":"Ninja",
            "binaryDir":"${sourceDir}/build/release","cacheVariables":{"CMAKE_BUILD_TYPE":"Release"}}],
          "buildPresets": [{"name":"release","configurePreset":"release"}]
        }''')
        (self.root / 'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.24)
project(putgd LANGUAGES CXX)
add_library(putgd_build_options INTERFACE)
target_compile_definitions(putgd_build_options INTERFACE KEEP_ME)
add_library(product STATIC common.cpp src/record/ReviewWindow.cpp)
target_link_libraries(product PUBLIC putgd_build_options)
if(BUILD_TESTING)
  target_compile_definitions(putgd_build_options INTERFACE PUTGD_TESTING_HOOKS=1)
  add_executable(putgd-ui-catalog tests/gui/ui_catalog.cpp)
  target_link_libraries(putgd-ui-catalog PRIVATE product)
endif()
''')
        (self.root / 'src/record').mkdir(parents=True)
        (self.root / 'tests/gui').mkdir(parents=True)
        (self.root / 'common.cpp').write_text('int common() { return 1; }\n')
        (self.root / 'src/record/ReviewWindow.cpp').write_text('''int review() {
#ifdef PUTGD_TESTING_HOOKS
  return 1;
#else
  return 0;
#endif
}
''')
        (self.root / 'tests/gui/ui_catalog.cpp').write_text('''
#if defined(PUTGD_TESTING_HOOKS) || !defined(KEEP_ME) || !defined(NDEBUG)
#error Unexpected catalog profile
#endif
int common(), review();
int main() { return common() + review() != 2; }
''')
        subprocess.run(['cmake', '--preset', 'release', '-DBUILD_TESTING=OFF'], cwd=self.root, check=True)
        subprocess.run(['cmake', '--build', '--preset', 'release'], cwd=self.root, check=True)
        log = self.run_block(real=True)
        self.assertNotIn('common.cpp.o', log)
        self.assertIn('ReviewWindow.cpp.o', log)
