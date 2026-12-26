#!/bin/bash
# Builds one put.gd package inside the cluster and puts it in the lab registry. The commands are those of put.gd's
# .github/workflows/package.yml. What makes it quick is /cache, which stays on the machine between builds:
#   PACKAGE/last   the source and build folder of the last good build. A new build starts from a copy, so only what
#                  changed since then is compiled. On this file system the copy shares its blocks and costs nothing.
#   ccache         every file compiled lately, for whatever that folder does not have.
set -euo pipefail
step() { echo "== $*"; }

# Only an explicit request in a private comparison compiler may omit PNGs.
if [[ -v PUTGD_PRIVATE_INVENTORY ]]; then
  [[ $PUTGD_PRIVATE_INVENTORY == 1 && $PRIVATE == true && ${COMPILER_SESSION:-} == worktree &&
     ( ${COMPILER_STAGE:-} == seed || ${COMPILER_STAGE:-} == build ) &&
     ${PREPARE_SEED:-false} == false && -z $VERIFY && -z $TAG && -z $BASE ]] || exit 2
  export -n PUTGD_PRIVATE_INVENTORY
fi

src=/work/src # always the same path: compilers and CMake write it into what they make
last=/cache/$PACKAGE/last
if [[ $PRIVATE == true ]]; then
  # A private build starts fresh and throws away its cache with the pod.
  unset CMAKE_C_COMPILER_LAUNCHER CMAKE_CXX_COMPILER_LAUNCHER
  export CCACHE_DISABLE=1
else
  export CCACHE_DIR=/cache/ccache CCACHE_BASEDIR=$src CCACHE_MAXSIZE=20G
  export CMAKE_C_COMPILER_LAUNCHER=ccache CMAKE_CXX_COMPILER_LAUNCHER=ccache
fi
git config --global --add safe.directory '*'
git config --global gc.autoDetach false
git config --global advice.detachedHead false
git config --global core.checkStat minimal # a copied folder has new inodes, but the same files
git config --global core.trustctime false
if [[ ${COMPILER_SESSION:-} == worktree ]]; then
  [[ $PRIVATE == true && -z $VERIFY && -z $TAG && -z $BASE && $IMAGE =~ @sha256:[0-9a-f]{64}$ ]] || exit 2
  [[ $COMMIT =~ ^[0-9a-f]{40}$ && $SOURCE_TREE =~ ^[0-9a-f]{40}$ && $COMMIT_COUNT =~ ^[1-9][0-9]*$ ]] || exit 2
  [[ ! -e $src && ! -e /work/source.pack && ! -e /work/private.tar ]] || exit 2
  cat > /work/source.pack
else
  mkdir -p "/cache/$PACKAGE"
  exec 9> "/cache/$PACKAGE/lock"
fi

if [[ $PRIVATE == true ]]; then
  git init --quiet "$src"
elif [ -d "$last" ]; then
  step "Copying the last build"
  flock --shared 9
  cp -a --reflink=auto "$last" "$src"
  flock --unlock 9
else
  step "First build of $PACKAGE: cloning"
  git clone --quiet --no-checkout "$REPOSITORY" "$src"
fi
cd "$src"

for _ in {1..120}; do [ ! -e /work/source.pack ] || break; sleep 1; done
if [[ $PRIVATE == true ]]; then
  # A partial checkout with no network fallback. Only the selected tree is
  # complete. Keep every commit for CalVer, and mark the real roots shallow
  # so this input can never qualify as a full release checkout.
  git index-pack --stdin --promisor < /work/source.pack > /dev/null
  git rev-list --max-parents=0 "$COMMIT" > .git/shallow
  if [[ ! -s .git/shallow || $(git rev-list --count "$COMMIT") != "$COMMIT_COUNT" ]]; then
    echo "Incomplete private source history" >&2
    exit 1
  fi
  git config remote.offline.url /dev/null
  git config remote.offline.promisor true
  # Even a timestamp-only git show can try to compare a removed blob.
  git config diff.renames false
else
  git cat-file -e "$BASE^{commit}" 2>/dev/null || git fetch --quiet origin
  git index-pack --stdin --fix-thin < /work/source.pack > /dev/null
fi
[ ! -e .git/index ] || step "Changed since the last build: $(git diff --name-only HEAD "$COMMIT" | wc -l) files"
git checkout --quiet --force --detach "$COMMIT"
git clean -fdq

if [[ -n $VERIFY ]]; then
  [[ $PRIVATE == true ]] || exit 2
  exec bash /lab/verify.sh
fi

if [[ ${COMPILER_SESSION:-} == worktree ]]; then
  [[ $(git rev-parse HEAD) == "$COMMIT" && $(git rev-parse HEAD^{tree}) == "$SOURCE_TREE" ]] || exit 2
  if [[ -v PUTGD_PRIVATE_INVENTORY && ! -f tools/ci/check_catalog_inventory.py ]]; then
    echo "This snapshot has no private inventory checker" >&2
    exit 2
  fi
  # Require the declared size, including headroom above ccache's advisory target.
  [[ $(stat -f -c %T /compiler) == tmpfs ]] || exit 2
  read -r blocks size < <(stat -f -c '%b %S' /compiler)
  (( blocks * size == 2 * 1024**3 )) || exit 2
  unset "${!CCACHE_@}"
  export CCACHE_CONFIGPATH=/dev/null CCACHE_DIR=/compiler CCACHE_UMASK=0077
  export CCACHE_MAXSIZE=1536MiB CCACHE_MAXFILES=50000 CCACHE_COMPILERCHECK=content CCACHE_NODIRECT=1
  export CCACHE_TEMPDIR=/compiler/tmp
  mkdir -m 700 "$CCACHE_TEMPDIR"
  export CMAKE_C_COMPILER_LAUNCHER=ccache CMAKE_CXX_COMPILER_LAUNCHER=ccache
  ccache --zero-stats
fi

# made NAME KEY: was this made from the same inputs? remember NAME KEY: it is now.
made() { [ "$(cat "build/.lab-$1" 2>/dev/null)" = "$2" ]; }
remember() { echo "$2" > "build/.lab-$1"; }
drop() { for folder in "$@"; do [ ! -e "$folder" ] || find "$folder" -delete; done; }

mkdir -p build
sdk=$(python3 tools/ci/sdk_cache.py key) # the AWS SDK's pinned version and every package in this image
if [[ ${COMPILER_SESSION:-} == worktree && -n ${COMPILER_SEED:-} ]]; then
  step "Checking dependencies from $(cat /dependencies/revision)"
  if [[ $(cat /dependencies/build/.lab-sdk) == "$sdk" ]]; then
    cp -a --reflink=auto /dependencies/build/sdk build/
    # CMake packages upstream notices, including comments from embedded sources.
    if [[ -d /dependencies/build/dependencies/aws-sdk-cpp ]]; then
      mkdir -p build/dependencies
      cp -a --reflink=auto /dependencies/build/dependencies/aws-sdk-cpp build/dependencies/
    else
      bash tools/ci/sdk-source.sh
    fi
    remember sdk "$sdk"
    step "Reused the AWS SDK"
    if [[ $(cat /dependencies/build/.lab-proton) == "$(git rev-parse HEAD:tools/proton)" ]]; then
      mkdir -p build/dependencies
      cp -a --reflink=auto /dependencies/build/dependencies/proton-runtime build/dependencies/
      remember proton "$(git rev-parse HEAD:tools/proton)"
      step "Reused the Proton helper"
    fi
  fi
fi
if ! made sdk "$sdk"; then
  step "Building the AWS SDK"
  drop build/release build/sdk build/aws build/dependencies/aws-sdk-cpp
  bash tools/ci/sdk-source.sh
  PUTGD_SDK_JOBS=$(nproc) bash tools/releases/provision-sdk.sh
  drop build/aws
  remember sdk "$sdk"
fi
proton=$(git rev-parse HEAD:tools/proton)
if ! made proton "$proton"; then
  step "Making the Proton helper"
  drop build/dependencies/proton-runtime
  npm_config_fetch_retries=5 python3 tools/proton/provision_runtime.py
  remember proton "$proton"
fi
extra_cmake=()
extra_native=()
[[ $OPTIONS != *-DPUTGD_KIO_PLUGIN=ON* ]] || extra_native+=(--require-kde)
if [[ $OPTIONS == *-DPUTGD_BUNDLE_ORT=ON* ]]; then
  ort=$(python3 tools/ci/sdk_cache.py key --contract tools/releases/provision-ort.py)
  if ! made ort "$ort"; then
    step "Building ONNX Runtime"
    drop build/release build/ort build/ort-build build/dependencies/onnxruntime
    PUTGD_ORT_JOBS=$(nproc) python3 tools/releases/provision-ort.py
    drop build/ort-build build/dependencies/onnxruntime
    remember ort "$ort"
  fi
  extra_cmake+=(-DPUTGD_ORT_RUNTIME_DIR="$src/build/ort/lib" -DPUTGD_ORT_NOTICE_DIR="$src/build/ort/share/doc/onnxruntime")
  extra_native+=(--require-ort --ort-manifest "$src/build/ort/ort-runtime-manifest.json")
fi

step "Compiling"
[[ $PRIVATE == true ]] || ccache --zero-stats > /dev/null
fast=()
# Compress quickly: this package only travels across the lab.
case $FORMAT in
  RPM) echo '%_binary_payload w1T0.zstdio' > ~/.rpmmacros ;;
  DEB) fast=(-DCPACK_DEBIAN_COMPRESSION_TYPE=zstd -DCPACK_THREADS=0) ;;
esac
# shellcheck disable=SC2086 # several options
cmake --preset release -DPUTGD_OCR=ON -DBUILD_TESTING=OFF -DPUTGD_LAB_FIXTURE=OFF -DPUTGD_PHYSICAL_BENCHMARKS=OFF \
  -DPUTGD_RELEASE_TAG= -DPUTGD_BUNDLE_PROTON=ON -DCMAKE_INSTALL_PREFIX=/usr -DPUTGD_PACKAGE_TARGET="$PACKAGE" \
  "${fast[@]}" $OPTIONS "${extra_cmake[@]}"
cmake --build --preset release --parallel "$(nproc)"
[[ $PRIVATE == true ]] || ccache --show-stats

step "Packaging"
drop build/release-packages
python3 tools/releases/native.py --build build/release --format "$FORMAT" --output "$src/build/release-packages" \
  --proton-manifest build/dependencies/proton-runtime/manifest.json --require-proton "${extra_native[@]}" \
  --package-target "$PACKAGE"

if [[ $PRIVATE == true ]]; then
  # Same checkout and build identity. Only the renderer needs the extra test targets.
  step "Rendering the private UI catalog"
  # Native test configuration requires both tools, even for an offscreen render.
  parallel_catalog=false
  if [[ -v PUTGD_PRIVATE_INVENTORY ]]; then
    if [[ $FORMAT == RPM ]]; then
      bash tools/ci/install-packages.sh xorg-x11-server-Xvfb libfaketime
    else
      bash tools/ci/install-packages.sh xvfb libfaketime
    fi
  elif [[ ${COMPILER_SESSION:-} == worktree && ( -n ${COMPILER_SEED:-} || ${PREPARE_SEED:-} == true ) ]]; then
    parallel_catalog=true
    bash tools/ci/install-packages.sh xvfb libfaketime
  elif ! command -v Xvfb >/dev/null || ! command -v xvfb-run >/dev/null; then
    if [[ $FORMAT == RPM ]]; then
      bash tools/ci/install-packages.sh xorg-x11-server-Xvfb
    else
      bash tools/ci/install-packages.sh xvfb
    fi
  fi

  # Changing Release flags or adding the test define to every library makes
  # Ninja rebuild the package's objects. Only the review timer needs a hook
  # for the catalog. Keep TextJob's class layout consistent with the package.
  cat > build/catalog.cmake <<'CMAKE'
function(private_catalog)
  get_target_property(definitions putgd_build_options INTERFACE_COMPILE_DEFINITIONS)
  if("PUTGD_TESTING_HOOKS=1" IN_LIST definitions)
    list(REMOVE_ITEM definitions PUTGD_TESTING_HOOKS=1)
    set_property(TARGET putgd_build_options PROPERTY INTERFACE_COMPILE_DEFINITIONS "${definitions}")
    set_property(SOURCE src/record/ReviewWindow.cpp APPEND PROPERTY COMPILE_DEFINITIONS PUTGD_TESTING_HOOKS=1)
  endif()
  set_property(SOURCE tests/gui/ui_catalog.cpp src/record/ReviewWindow.cpp APPEND PROPERTY COMPILE_OPTIONS -O0 -g0)
endfunction()
cmake_language(DEFER CALL private_catalog)
CMAKE
  cmake -S . -B build/release -DBUILD_TESTING=ON -DCMAKE_PROJECT_putgd_INCLUDE="$src/build/catalog.cmake"
  cmake --build --preset release --target putgd-ui-catalog --parallel "$(nproc)"
  if [[ -v PUTGD_PRIVATE_INVENTORY ]]; then
    step "Generating the private widget inventory"
    PUTGD_PRIVATE_INVENTORY="$PUTGD_PRIVATE_INVENTORY" python3 -IB /lab/private-inventory.py
  else
    if $parallel_catalog; then
      python3 tools/ci/check_catalog_render.py --catalog build/release/putgd-ui-catalog \
        --scheme dark --output /work/catalog --sharded
    else
      QT_QPA_PLATFORM=offscreen PUTGD_CATALOG_THEME=dark build/release/putgd-ui-catalog /work/catalog
    fi
    python3 -c 'from pathlib import Path
from tools.ci.check_catalog_render import render_problem
problem = render_problem(Path("/work/catalog"))
if problem:
    raise SystemExit(problem)'
  fi
  mkdir /work/putgd
  (cd build/release-packages && cp SHA256SUMS build-info.json ./*."${FORMAT,,}" /work/putgd/)
  tar -C /work -cf /work/private.tar putgd catalog
  if [[ ${COMPILER_SESSION:-} == worktree ]]; then
    ccache --show-stats
    cd /work
    if [[ ${PREPARE_SEED:-} == true ]]; then
      step "Saving compiler and dependency inputs"
      printf "%s\n" "$IMAGE" > /work/image
      printf "%s\n" "$COMMIT" > /work/revision
      drop "$CCACHE_TEMPDIR"
      # Keep only the runtime outputs and the pinned SDK packaging inputs.
      tar --owner=0 --group=0 -cf /work/seed.tar -C /work image revision -C / compiler -C "$src" \
        build/.lab-sdk build/sdk build/.lab-proton \
        build/dependencies/proton-runtime/{putgd-proton-runtime,manifest.json,THIRD-PARTY-NOTICES.txt,redistribution}
      cd "$src"
      find build/dependencies/aws-sdk-cpp -type f \
        \( -name LICENSE -o -name NOTICE -o -name NOTICE.txt -o -name THIRD-PARTY-LICENSES.txt \
           -o -name cJSON.cpp -o -name tinyxml2.cpp -o -name xxhash.h \) -print0 |
        tar --owner=0 --group=0 -rf /work/seed.tar --null -T -
      cd /work
      sha256sum /work/seed.tar
    fi
    drop "$src" "$CCACHE_TEMPDIR"
    exit 0
  fi
  step "Private build ready"
  sleep 600 # the controller deletes this job after taking the archive
  exit 1
fi

export DOCKER_CONFIG=/login
step "Storing the package"
cd build/release-packages
tar -cf /work/package.tar --owner=0 --group=0 ./*."${FORMAT,,}"
/crane/ko-app/crane append --insecure --oci-empty-base --new_layer /work/package.tar --new_tag "$REGISTRY/$TAG"
step "Ready: $TAG"

# The desktops can start now. Keep this folder for the next build.
cd "$src"
drop build/release-packages
find "/cache/$PACKAGE" -maxdepth 1 -name 'new.*' -mmin +120 -exec find {} -delete \;
new=/cache/$PACKAGE/new.$HOSTNAME old=/cache/$PACKAGE/old.$HOSTNAME
cp -a --reflink=auto "$src" "$new"
flock 9
[ ! -d "$last" ] || mv "$last" "$old"
mv "$new" "$last"
flock --unlock 9
drop "$old"
step "Kept this build for the next one"
