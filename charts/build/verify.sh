#!/bin/bash
# Already in a clean source checkout in an ephemeral, credential-free build pod.
set -euo pipefail
export LC_ALL=C.UTF-8 LANG=C.UTF-8
if [[ -n $TARGET || -n $TEST_NAME ]]; then
  [[ ( $VERIFY == unit || $VERIFY == sanitizers ) && $TARGET =~ ^[a-zA-Z0-9_][a-zA-Z0-9_-]{0,119}$ &&
     $TEST_NAME =~ ^[a-zA-Z0-9_][a-zA-Z0-9_-]{0,119}$ ]] || exit 2
fi
case "$VERIFY" in
  contracts)
    echo "== Preparing Python contract dependencies"
    failed=0
    unset PUTGD_MAP_HARNESS PYTHONPATH
    # Leave Git's lazy fetching on: some contracts make partial clones of their own. The source's
    # promisor is /dev/null (build.sh), so an object missing there still fails.
    export PYTHONDONTWRITEBYTECODE=1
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
      packages+=(curl ffmpeg fontconfig fonts-liberation fonts-noto-core gnu-coreutils nodejs python3-gi qemu-utils)
    fi
    bash tools/ci/install-packages.sh --no-install-recommends "${packages[@]}" || failed=1
    if $pinned; then
      # test_surface_release_checks needs headless Chrome. Ubuntu's Chromium is a snap.
      # Select only Google's active primary key and its signing subkeys from the
      # downloaded bundle (https://www.google.com/linuxrepositories/).
      # The CI image's /etc/apt is mode 0700. The _apt verifier needs to
      # traverse the public key's path, just as it does for Ubuntu's keyring.
      root=${PUTGD_VERIFY_ROOT:-}
      apt_root=$root/etc/apt
      key=$root/usr/share/keyrings/putgd-chrome.asc
      source_file=$apt_root/sources.list.d/putgd-chrome.sources
      install_chrome() {
        mkdir -p "$root/usr/share/keyrings" || return 1
        curl -fsSL --proto '=https' --retry 3 --max-time 30 --retry-max-time 90 -o "$key" \
          https://dl.google.com/linux/linux_signing_key.pub || return 1
        cat > "$source_file" <<EOF || return 1
Types: deb
URIs: https://dl.google.com/linux/chrome/deb/
Suites: stable
Components: main
Architectures: amd64
Signed-By: $key EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796
EOF
        PUTGD_PKG_ATTEMPTS=3 PUTGD_PKG_BACKOFF=5 PUTGD_PKG_TIMEOUT=180 PUTGD_PKG_STALL=90 \
          bash tools/ci/install-packages.sh --no-install-recommends google-chrome-stable
      }
      if ! install_chrome; then
        echo "== Failed to install Chrome for surface contracts"
        failed=1
      fi
      # Chrome's postinstall can add a second source in this disposable image.
      for file in "$key" "$source_file" "$apt_root"/sources.list.d/google-chrome.{list,sources}; do
        if [[ -f $file ]]; then rm -- "$file" || failed=1; fi
      done
      tmp=$(mktemp -d /tmp/pg.XXXXXX)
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
      if ! gnu_sleep=$(command -v gnusleep) || ! "${run[@]}" mkdir "$tmp/bin" ||
         ! "${run[@]}" ln -s "$gnu_sleep" "$tmp/bin/sleep"; then
        echo "== Cannot prepare GNU sleep for recorder contracts"
        failed=1
      fi
      surface_env=(env CI=true PATH="$tmp/bin:$PATH")
      check surface "${surface_env[@]}" python3 -B "$runner" surface --harness "$pin"
      check provenance env PUTGD_MAP_HARNESS="$pin" python3 -B -m pytest -v -p no:cacheprovider \
        tests/desktop/test_surface_harness.py \
        tests/desktop/test_surface_live_evidence.py::GatePinProvenance \
        tests/desktop/test_map_suite_round.py::Machines::test_the_nightlys_whole_code_reads_results_from_its_archive \
        --junitxml=build/contracts/desktop-provenance.xml
      check desktop "${surface_env[@]}" PUTGD_MAP_HARNESS="$pin" python3 -B - "$pin" <<'PYTHON'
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


def check_lab(path):
    # A successful maintenance-only lab report must never stand in for the pin.
    rows = json.loads(path.read_text())['suites']
    ran = set()
    for row in rows:
        command = row['command']
        if not isinstance(command, list) or not command or not isinstance(command[-1], str):
            raise ValueError('Invalid lab suite command')
        # A long suite runs in parts, each named by its test ids.
        ran.add(command[-1].partition('::')[0])
    expected = {s for s in contracts.suites('lab', pin) if s.startswith('tests/desktop/')}
    if not expected or expected - ran:
        raise ValueError(f'Missing pinned lab contracts: {sorted(expected - ran)}')


def check_log(path):
    # The lab JSON has suite exit codes only.
    skipped = []
    with path.open() as log:
        empty = True
        for line in log:
            if line.strip():
                empty = False
            if skip_summary.match(line):
                skipped.append(line.rstrip())
        if empty:
            raise ValueError('Empty lab log')
    if skipped:
        raise ValueError('Skipped lab contracts: ' + ', '.join(skipped))


def check_junit(path):
    cases = ElementTree.parse(path).findall('.//testcase')
    if not cases or any(case.find('skipped') is not None for case in cases):
        raise ValueError('Empty or skipped contracts')


# One report per surface suite, and none may be missing. Older sources write a single report.
surface = ['surface-tests.xml']
folder = Path('build/contracts/surface-tests')
if folder.is_dir():
    names = {Path(suite).stem + '.xml' for suite in contracts.suites('surface', pin)}
    surface = [f'surface-tests/{name}' for name in sorted(names | {path.name for path in folder.glob('*.xml')})]
for name, validate in [('lab-contracts.json', check_lab), ('lab-contracts.log', check_log),
                       *((name, check_junit) for name in surface),
                       ('desktop-provenance.xml', check_junit)]:
    try:
        validate(Path('build/contracts') / name)
    except (OSError, ValueError, LookupError, TypeError, ElementTree.ParseError) as error:
        print(f'== Invalid or missing {name}: {error}')
        failed = True
sys.exit(failed)
PYTHON
    fi
    check proton python3 "$runner" proton
    check evidence python3 "$runner" evidence
    exit "$failed" ;;
  unit|stress) preset=dev; scale=3 ;;
  sanitizers) preset=clang-asan; scale=5 ;;
  *) exit 2 ;;
esac
# The lab passes a finished SDK only if its pin, scripts and image are those of this source. put.gd's own check decides.
finished_sdk() {
  [[ -d /sdk/build/sdk ]] || return
  mkdir -p build && cp -a /sdk/build/sdk /sdk/build/sdk-cache.json build/ &&
    python3 tools/ci/sdk_cache.py verify --key "$(python3 tools/ci/sdk_cache.py key --contract tools/ci/provision-linux-sdk.sh)"
}
if finished_sdk; then
  echo "== Using the finished SDK"
else
  echo "== Building the pinned SDK: the lab has no finished one for this source and image"
  for path in build/sdk build/sdk-cache.json build/ci-sdk-environment.json; do # one that does not match
    [[ ! -e $path && ! -L $path ]] || find "$path" -delete
  done
  export PUTGD_SDK_JOBS=8
  bash tools/ci/provision-linux-sdk.sh
fi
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
expected=()
if [[ -n $TEST_NAME ]]; then
  targets=(--target "$TARGET")
  tests=(-R "^$TEST_NAME$")
  expected=("$TEST_NAME")
elif [[ $VERIFY == stress ]]; then
  mapfile -t expected < "$(dirname "$0")/stress-tests.txt"
  [[ ${#expected[@]} == 9 ]] || exit 2
  pattern=$(IFS='|'; echo "${expected[*]}")
  tests=(--repeat until-fail:10 -R "^($pattern)$")
fi
echo "== Building $preset ${TARGET:-all}"
cmake --build --preset "$preset" --parallel 8 "${targets[@]}"
tmp=$(mktemp -d /tmp/pgci.XXXXXX)
python3 tools/ci/ctest_preflight.py --build "build/$preset" --tmp "$tmp" --user putgd-ci
chown -R putgd-ci:putgd-ci "build/$preset" "$tmp"
run=(runuser -u putgd-ci -- env TMPDIR="$tmp" PUTGD_TEST_TIME_SCALE="$scale" "${runtime[@]}"
     ctest --preset "$preset" --parallel 4 --no-tests=error --output-junit "$tmp/report.xml"
     --resource-spec-file "$PWD/tools/ci/ctest-resources.json" "${tests[@]}")
status=0
if [[ $VERIFY == stress ]]; then
  echo "== Running CTest $preset under CPU load: ${tests[*]}"
  load=()
  stop_load() {
    local pid
    for pid in "${load[@]}"; do
      kill "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    done
  }
  trap stop_load EXIT
  for _ in {1..6}; do
    (ulimit -t 3600; exec yes >/dev/null) &
    load+=("$!")
  done
  "${run[@]}" &
  runner=$!
  trap 'kill "$runner" 2>/dev/null || true; exit 1' HUP INT TERM
  # Even on failure CTest writes the names we need for the controller.
  wait "$runner" || status=$?
  if (( status )); then echo "== Stress: CTest failed"; fi
  trap - HUP INT TERM
  # A worker that exited early invalidates the run.
  for pid in "${load[@]}"; do
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "== Stress: load worker exited early"
      if (( status == 0 )); then status=1; fi
      break
    fi
  done
  stop_load
  trap - EXIT
else
  echo "== Running CTest $preset ${TEST_NAME:-preset selection}"
  "${run[@]}"
fi

# CTest can succeed even when requested tests were skipped or missing.
python3 -I - "$tmp/report.xml" "$VERIFY" "$status" "${expected[@]}" <<'PYTHON'
import sys
from xml.etree import ElementTree
report, suite, status, *expected = sys.argv[1:]
status = int(status)
try:
    cases = ElementTree.parse(report).findall('.//testcase')
except (OSError, ValueError, LookupError, ElementTree.ParseError):
    print('== Stress: missing or invalid CTest report' if suite == 'stress' else 'Invalid CTest report')
    sys.exit(status or 1)


def skipped(case):
    return case.find('skipped') is not None or case.get('status') in ('notrun', 'disabled', 'skipped')


names = [case.get('name', '') for case in cases]
if suite == 'stress':
    problems = set()
    if set(names) - set(expected):
        problems.add('unexpected CTest name')
    for name in expected:
        if name not in names:
            problems.add('missing ' + name)
        elif names.count(name) > 1:
            problems.add('duplicate ' + name)
    for case, name in zip(cases, names):
        if name not in expected:
            continue
        if skipped(case):
            problems.add('skipped ' + name)
        if (case.find('failure') is not None or case.find('error') is not None
                or case.get('status') in ('fail', 'failed', 'error')):
            problems.add('failed ' + name)
    for problem in sorted(problems):
        print('== Stress: ' + problem)
    if status or problems:
        sys.exit(status or 1)

if expected and sorted(names) != sorted(expected):
    raise SystemExit(f'Expected CTest names {expected}, got {names}')
ran = sum(not skipped(case) for case in cases)
print(f'== {ran} tests ran, {len(cases) - ran} skipped')
if expected and ran != len(expected):
    raise SystemExit('CTest skipped a requested test')
if not ran:
    raise SystemExit('No test ran')
PYTHON
