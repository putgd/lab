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
    packages=(dwz python3-pytest zstd)
    runner=tools/ci/contracts.py
    bash tools/ci/install-packages.sh --no-install-recommends "${packages[@]}" || failed=1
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
    check proton python3 "$runner" proton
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
