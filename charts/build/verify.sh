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
    bash tools/ci/install-packages.sh --no-install-recommends dwz psmisc python3-cryptography python3-dbus python3-pil python3-pytest tesseract-ocr zstd
    # Permission contracts must run without root’s write override.
    chown -R putgd-ci:putgd-ci "$PWD"
    failed=0
    for group in release lab proton evidence; do
      echo "== Running $group contracts"
      if ! runuser -u putgd-ci -- python3 tools/ci/contracts.py "$group"; then
        echo "== Failed $group contracts"
        failed=1
      fi
    done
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
