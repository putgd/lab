#!/bin/bash
# Already in a clean source checkout in an ephemeral, credential-free build pod.
set -euo pipefail
export LC_ALL=C.UTF-8 LANG=C.UTF-8
if [[ -n $TARGET || -n $TEST_NAME ]]; then
  [[ $VERIFY != contracts && $TARGET =~ ^[a-zA-Z0-9_][a-zA-Z0-9_-]{0,119}$ &&
     $TEST_NAME =~ ^[a-zA-Z0-9_][a-zA-Z0-9_-]{0,119}$ ]] || exit 2
fi
case "$VERIFY" in
  contracts)
    echo "== Preparing Python contract dependencies"
    failed=0
    unset PUTGD_MAP_HARNESS PYTHONPATH
    export GIT_NO_LAZY_FETCH=1 PYTHONDONTWRITEBYTECODE=1
    umask 022
    packages=(dwz psmisc python3-cryptography python3-dbus python3-pil python3-pytest tesseract-ocr zstd)
    runner=tools/ci/contracts.py
    stage=tools/ci/harness_tree.py
    helper=tools/lab/surface_map/harness.py
    # Registry-only releases have the old helper but no staged contracts.
    pinned=false
    if [[ -f $stage || -f tools/maintenance/harness.py ]] || grep -q -- '--harness' "$runner"; then
      pinned=true
      if [[ -f tools/maintenance/harness.py ]]; then helper=tools/maintenance/harness.py; fi
      packages+=(curl ffmpeg fontconfig fonts-liberation gnu-coreutils nodejs python3-gi qemu-utils)
    fi
    bash tools/ci/install-packages.sh --no-install-recommends "${packages[@]}" || failed=1
    if $pinned; then
      # Ubuntu's chromium-browser starts a snap, which needs a login session.
      tmp=$(mktemp -d /tmp/pg.XXXXXX)
      if ! curl -fsSL --proto '=https' --retry 3 --max-time 120 -o "$tmp/chrome.deb" \
          https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb ||
         ! DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends install "$tmp/chrome.deb"; then
        echo "== Failed to install Chrome for surface contracts"
        failed=1
      fi
      chown putgd-ci:putgd-ci "$tmp"
      pin=$tmp/test-harness
    fi
    # Permission contracts must run without root’s write override.
    chown -R putgd-ci:putgd-ci "$PWD"
    run=(runuser -u putgd-ci --)
    check() {
      local group=$1
      shift
      echo "== Running $group contracts"
      if ! "${run[@]}" "$@"; then
        echo "== Failed $group contracts"
        failed=1
      fi
    }
    check release python3 "$runner" release
    if ! $pinned; then
      check lab python3 "$runner" lab
    elif [[ ! -f $stage || ! -f $helper ]] || ! "${run[@]}" python3 -I -B -S "$helper" "$pin"; then
      echo "== Cannot stage lab and surface contracts with this source's harness pin"
      failed=1
    else
      check lab python3 -B "$runner" lab --harness "$pin"
      # The recorder fixture copies sleep as putgd-record. Ubuntu's multicall
      # executable rejects that name. Use the standalone GNU binary here only.
      "${run[@]}" ln -s "$(command -v gnusleep)" "$tmp/sleep" || failed=1
      check surface env CI=true PATH="$tmp:$PATH" python3 -B "$runner" surface --harness "$pin"
      check provenance env PUTGD_MAP_HARNESS="$pin" python3 -B -m pytest -v -p no:cacheprovider \
        tests/desktop/test_surface_harness.py \
        tests/desktop/test_surface_live_evidence.py::GatePinProvenance \
        tests/desktop/test_map_suite_round.py::Machines::test_the_nightlys_whole_code_reads_results_from_its_archive \
        --junitxml=build/contracts/desktop-provenance.xml
      check desktop env CI=true python3 -B - "$pin" <<'PYTHON'
import json
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree
from tools.ci import contracts, harness_tree

# Both unittest and pytest can exit zero on skips. Match their summary lines,
# including pytest counts such as "11 passed, 1 subtests skipped".
skip_summary = re.compile(
    r'^(?:OK \(skipped=\d+|'
    r'(?:=+ )?(?:\d+ \w+(?: \w+)*, )*\d+ (?:subtests? )?skipped\b)'
)

# The staged groups use the pin's copies except for the desktop map tests.
# Keep exercising new or edited suites on the app too, with its offline driver.
pin = Path(sys.argv[1])
harness_tree.harness.verify(pin)
failed = False
for suite in sorted(Path('tests/desktop').glob('test_*.py')):
    if suite.name == 'test_surface_harness.py' or str(suite) in harness_tree.MAP_TESTS:
        continue
    if (pin / suite).is_file() and suite.read_bytes() == (pin / suite).read_bytes():
        continue
    print('== Running desktop copy of', suite, flush=True)
    # unittest writes its summary to stderr. Keep streaming both channels.
    with subprocess.Popen(contracts.suite_command(str(suite)), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors='replace') as process:
        for line in process.stdout:
            print(line, end='', flush=True)
            if skip_summary.match(line):
                print('Skipped desktop contracts in', suite, flush=True)
                failed = True
    if process.returncode:
        failed = True

# A successful maintenance-only lab report must never stand in for the pin.
report = json.loads(Path('build/contracts/lab-contracts.json').read_text())
ran = {row['command'][-1] for row in report['suites']}
expected = {s for s in contracts.suites('lab', pin) if s.startswith('tests/desktop/')}
if not expected or expected - ran:
    print('Missing pinned lab contracts:', sorted(expected - ran))
    failed = True
# The lab JSON has suite exit codes only.
with Path('build/contracts/lab-contracts.log').open() as log:
    for line in log:
        if skip_summary.match(line):
            print('Skipped lab contracts:', line.rstrip())
            failed = True
for name in ('surface-tests', 'desktop-provenance'):
    cases = ElementTree.parse(f'build/contracts/{name}.xml').findall('.//testcase')
    if not cases or any(case.find('skipped') is not None for case in cases):
        print('Empty or skipped contracts in', name)
        failed = True
sys.exit(failed)
PYTHON
    fi
    check proton python3 "$runner" proton
    check evidence python3 "$runner" evidence
    exit "$failed" ;;
  unit) preset=dev; scale=3 ;;
  sanitizers) preset=clang-asan; scale=5 ;;
  *) exit 2 ;;
esac
echo "== Building the pinned SDK"
export PUTGD_SDK_JOBS=8
bash tools/ci/provision-linux-sdk.sh
options=()
runtime=()
if [[ $preset == dev ]]; then
  echo "== Preparing Proton"
  python3 tools/proton/provision_runtime.py
  options+=(-DPUTGD_BUNDLE_PROTON=ON)
  runtime+=(PUTGD_REQUIRE_ORT=1)
else
  echo "== Preparing instrumented QtCore"
  # The pod owns a fresh workspace and drops it on exit.
  sed -E '/^rm -[fr]+ "\$(prefix|work)"$/d' tools/ci/provision-qt-asan.sh | PUTGD_QT_JOBS=8 bash -s -- build/qt-asan
  runtime+=("LD_LIBRARY_PATH=$PWD/build/qt-asan/lib" "ASAN_SYMBOLIZER_PATH=$(command -v llvm-symbolizer)")
fi
echo "== Configuring $preset"
cmake --preset "$preset" -DPUTGD_TEST_TIMEOUT_SCALE="$scale" \
  -DPUTGD_AWS_SOURCE_DIR="$PWD/build/sdk/share/putgd-ci/aws-sdk-source-licenses" "${options[@]}"
targets=()
tests=()
if [[ -n $TEST_NAME ]]; then
  targets=(--target "$TARGET")
  tests=(-R "^$TEST_NAME$")
fi
echo "== Building $preset ${TARGET:-all}"
cmake --build --preset "$preset" --parallel 8 "${targets[@]}"
tmp=$(mktemp -d /tmp/pgci.XXXXXX)
python3 tools/ci/ctest_preflight.py --build "build/$preset" --tmp "$tmp" --user putgd-ci
chown -R putgd-ci:putgd-ci "build/$preset" "$tmp"
echo "== Running CTest $preset ${TEST_NAME:-preset selection}"
runuser -u putgd-ci -- env TMPDIR="$tmp" PUTGD_TEST_TIME_SCALE="$scale" "${runtime[@]}" \
  ctest --preset "$preset" --parallel 4 --no-tests=error --output-junit "$tmp/report.xml" --resource-spec-file "$PWD/tools/ci/ctest-resources.json" "${tests[@]}"

# A focused test can return CTest's skip code even when the command succeeds.
python3 - "$tmp/report.xml" "$TEST_NAME" <<'PYTHON'
import sys
from xml.etree import ElementTree
cases = ElementTree.parse(sys.argv[1]).findall('.//testcase')
if sys.argv[2] and [case.get('name') for case in cases] != [sys.argv[2]]:
    raise SystemExit('CTest did not run precisely the requested test')
ran = sum(case.find('skipped') is None and case.get('status') not in ('notrun', 'disabled') for case in cases)
print(f'== {ran} tests ran, {len(cases) - ran} skipped')
if not ran:
    raise SystemExit('No test ran')
PYTHON
