#!/usr/bin/env bash
set -euo pipefail

here=$(cd -- "$(dirname -- "$0")" && pwd)
readonly here
readonly work="${RUNNER_TEMP:?}/intel-batch-ab"
readonly source_remote=https://github.com/decryp2kanon/sugarchain-en.git
baseline=$(python3 "$here/native-build-metadata.py" pin A source)
candidate=$(python3 "$here/native-build-metadata.py" pin B source)
baseline_tree=$(python3 "$here/native-build-metadata.py" pin A tree)
candidate_tree=$(python3 "$here/native-build-metadata.py" pin B tree)
readonly baseline candidate baseline_tree candidate_tree
readonly sender_archive_sha=af0509f58fdd1cb4b4ab01c36d70694ded68ee27d3c620bc7145b2b020bcc742
readonly sender_sha=3ad355587749716c2aa38bc4747e0a31ec044515087b9b4d22b5d2f0e2a4bdd0
readonly sender_url=https://github.com/decryp2kanon/sugarchain-en/releases/download/v31.1.2-en.12/sugarchain-en-31.1.2-macos-x86_64-cli.tar.gz
export LC_ALL=en_US.UTF-8
export TZ=UTC
export MACOSX_DEPLOYMENT_TARGET=14.0
export DEVELOPER_DIR=/Applications/Xcode_26.1.1.app/Contents/Developer
export CMAKE_BUILD_PARALLEL_LEVEL=2
export GIT_TERMINAL_PROMPT=0
export GIT_OPTIONAL_LOCKS=0

[[ $(uname -s) == Darwin && $(uname -m) == x86_64 ]]
[[ $(sysctl -in sysctl.proc_translated 2>/dev/null || true) != 1 ]]
test -d "$DEVELOPER_DIR"
test ! -e "$work"
mkdir -p "$work/logs" "$work/tmp" "$work/sources" "$work/packages"
export TMPDIR="$work/tmp"

source "$here/stage-lib.sh"

stage bootstrap brew install cmake make ninja pkgconf autoconf automake libtool bison xz
bison_prefix=$(brew --prefix bison)
export PATH="$bison_prefix/bin:$PATH"
sdk=$(xcrun --sdk macosx --show-sdk-path)
sdk_version=$(xcrun --sdk macosx --show-sdk-version)
cc=$(xcrun -f clang)
cxx=$(xcrun -f clang++)
readonly sdk sdk_version cc cxx
test -r "$sdk/SDKSettings.json"
xcodebuild -version >"$work/xcode-version.txt"
"$cc" --version >"$work/compiler-version.txt"
grep -q 'Xcode 26.1.1' "$work/xcode-version.txt"
grep -q 'Build version 17B100' "$work/xcode-version.txt"
"$cc" -dM -E -x c /dev/null >"$work/compiler-macros.txt"
grep -q '__x86_64__ 1' "$work/compiler-macros.txt"
stage native-host-preflight python3 "$here/native-build-metadata.py" host "$work"
cat "$work/logs/native-host-preflight.log"
cat >"$work/compiler-preflight.cpp" <<'CPP'
#include <thread>
int main()
{
    std::jthread worker([](std::stop_token stop) {
        while (!stop.stop_requested()) std::this_thread::yield();
    });
    worker.request_stop();
}
CPP
stage compiler-preflight "$cxx" -std=c++20 -O3 -flto=thin -isysroot "$sdk" \
    -mmacosx-version-min=14.0 "$work/compiler-preflight.cpp" -o "$work/compiler-preflight"
stage compiler-preflight-run "$work/compiler-preflight"

fetch_source() {
    local label=$1 sha=$2 tree=$3 dest="$work/sources/$1"
    git init -q "$dest"
    git -C "$dest" remote add origin "$source_remote"
    local attempt
    for attempt in 1 2 3; do
        if git -C "$dest" -c http.lowSpeedTime=60 -c http.lowSpeedLimit=1024 fetch --depth=1 origin "$sha"; then
            break
        fi
        if [[ "$attempt" == 3 ]]; then return 1; fi
        sleep "$attempt"
    done
    git -C "$dest" -c advice.detachedHead=false checkout --detach FETCH_HEAD
    test "$(git -C "$dest" rev-parse HEAD)" = "$sha"
    test "$(git -C "$dest" rev-parse 'HEAD^{tree}')" = "$tree"
    git -C "$dest" diff --quiet HEAD --
}
stage fetch-A fetch_source A "$baseline" "$baseline_tree"
stage fetch-B fetch_source B "$candidate" "$candidate_tree"
stage source-scope python3 "$here/native-build-metadata.py" scope "$work" "$here/timing"
stage active-source git clone --no-hardlinks "$work/sources/A" "$work/active-source"
stage active-candidate git -C "$work/active-source" fetch "$work/sources/B" HEAD

# One verified dependency build and one installed prefix are reused unchanged.
cp -R "$work/sources/A/depends" "$work/depends"
host=$("$work/depends/config.guess")
readonly host
[[ "$host" == x86_64-apple-darwin* ]]
stage depends gmake -C "$work/depends" -j2 HOST="$host" NO_IPC=1 NO_USDT=1 \
    OSX_SDK="$sdk" OSX_SDK_VERSION="$sdk_version" \
    SOURCES_PATH="$work/dependency-sources" LOG=1 DOWNLOAD_RETRIES=3 DOWNLOAD_CONNECT_TIMEOUT=30
readonly prefix="$work/depends/$host"
test -f "$prefix/toolchain.cmake"
stage qt-installed-preflight python3 "$here/native-build-metadata.py" qt-inventory "$work" "$prefix"
cat "$work/logs/qt-installed-preflight.log"
stage input-fingerprints python3 "$here/native-build-metadata.py" inputs "$work" "$sdk" "$prefix" "$cc" "$cxx"

build_variant() {
    local label=$1 src="$work/active-source" build="$work/build-shared" package="$work/packages/$1"
    local sha tree
    if [[ "$label" == A ]]; then
        sha=$baseline tree=$baseline_tree
    else
        sha=$candidate tree=$candidate_tree
    fi
    git -C "$src" diff --quiet HEAD --
    git -C "$src" -c advice.detachedHead=false checkout --detach "$sha"
    test "$(git -C "$src" rev-parse HEAD)" = "$sha"
    test "$(git -C "$src" rev-parse 'HEAD^{tree}')" = "$tree"
    test -z "$(git -C "$src" status --porcelain --untracked-files=normal)"
    mkdir -p "$package/bin"
    cmake -S "$src" -B "$build" -G Ninja \
        -DCMAKE_TOOLCHAIN_FILE="$prefix/toolchain.cmake" \
        -DCMAKE_C_COMPILER="$cc" -DCMAKE_CXX_COMPILER="$cxx" \
        -DCMAKE_OBJCXX_COMPILER="$cxx" -DCMAKE_OSX_SYSROOT="$sdk" \
        -DCMAKE_OSX_ARCHITECTURES=x86_64 -DCMAKE_OSX_DEPLOYMENT_TARGET=14.0 \
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
        -DCMAKE_C_FLAGS_RELEASE=-O3 -DCMAKE_CXX_FLAGS_RELEASE=-O3 \
        -DCMAKE_OBJCXX_FLAGS_RELEASE=-O3 -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=ON \
        -DCMAKE_JOB_POOLS=link=1 -DCMAKE_JOB_POOL_LINK=link \
        -DCMAKE_INSTALL_PREFIX="$work/installed-shared" \
        -DBUILD_SHARED_LIBS=OFF -DREDUCE_EXPORTS=ON \
        -DBUILD_GUI=ON -DENABLE_WALLET=ON -DENABLE_IPC=OFF \
        -DBUILD_TESTS=ON -DBUILD_GUI_TESTS=OFF -DBUILD_BENCH=OFF \
        -DBUILD_FUZZ_BINARY=OFF -DBUILD_TX=OFF -DBUILD_UTIL=OFF \
        -DBUILD_WALLET_TOOL=OFF -DINSTALL_MAN=OFF -DWITH_USDT=OFF
    python3 "$here/native-build-metadata.py" verify-config "$work" "$label" "$prefix"
    cmake --build "$build" --parallel 2 --target bitcoind bitcoin-cli bitcoin-qt test_bitcoin
    python3 "$here/native-build-metadata.py" verify-build "$work" "$label" "$prefix"
    cmake --build "$build" --parallel 2 --target deploydir
    test -x "$build/dist/Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt"
    cp "$build/bin/sugarchaind" "$package/bin/"
    cp "$build/bin/sugarchain-cli" "$package/bin/"
    cp "$build/bin/test_bitcoin" "$package/bin/"
    cp "$build/src/bitcoin-build-info.h" "$work/build-info-$label.h"
    cp "$build/compile_commands.json" "$work/compile-commands-$label.json"
    cp -R "$build/dist/Sugarchain-Qt.app" "$package/"
    python3 "$here/native-build-metadata.py" preserve-gui "$work" "$label" \
        "$build/bin/sugarchain-qt" "$build/dist/Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt" \
        "$package/Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt"
    codesign --force --sign - "$package/bin/sugarchaind"
    codesign --force --sign - "$package/bin/sugarchain-cli"
    codesign --force --deep --sign - "$package/Sugarchain-Qt.app"
    codesign --verify --strict "$package/bin/sugarchaind"
    codesign --verify --deep --strict "$package/Sugarchain-Qt.app"
    python3 "$here/native-build-metadata.py" verify-gui "$work" "$label" \
        "$package/Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt"
    otool -L "$package/Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt" >"$work/otool-$label.txt"
    if grep -Eq '/(opt/homebrew|usr/local|Qt[^/]*\.framework)/|/Qt[^/]*\.framework/' "$work/otool-$label.txt"; then
        printf 'Unexpected nonstatic Qt or Homebrew runtime dependency\n' >&2
        return 1
    fi
    tar -czf "$package/archive.tar.gz" -C "$package" bin Sugarchain-Qt.app
}
stage build-A build_variant A
stage test-presence-A python3 "$here/native-build-metadata.py" test-presence "$work" A "$work/packages/A/bin/test_bitcoin"
stage tests-A-validationinterface "$work/packages/A/bin/test_bitcoin" \
    --run_test=validationinterface_tests --report_level=short --log_level=test_suite
stage tests-A-scheduler "$work/packages/A/bin/test_bitcoin" \
    --run_test=scheduler_tests --report_level=short --log_level=test_suite
stage build-B build_variant B
stage test-presence-B python3 "$here/native-build-metadata.py" test-presence "$work" B "$work/packages/B/bin/test_bitcoin"
stage tests-B-validationinterface "$work/packages/B/bin/test_bitcoin" \
    --run_test=validationinterface_tests --report_level=short --log_level=test_suite
stage tests-B-scheduler "$work/packages/B/bin/test_bitcoin" \
    --run_test=scheduler_tests --report_level=short --log_level=test_suite
stage tests-B-yield "$work/packages/B/bin/test_bitcoin" \
    --run_test=scheduler_tests/serial_callbacks_yield_to_ready_scheduler_tasks --report_level=short --log_level=test_suite
stage unit-gates python3 "$here/native-build-metadata.py" unit-gates "$work"

stage published-sender-download curl --fail --location --connect-timeout 30 --max-time 300 \
    --retry 3 --output "$work/sender.tar.gz" "$sender_url"
printf '%s  %s\n' "$sender_archive_sha" "$work/sender.tar.gz" | shasum -a 256 -c -
mkdir "$work/sender"
tar -xzf "$work/sender.tar.gz" -C "$work/sender"
readonly sender="$work/sender/sugarchain-en-31.1.2-macos-x86_64-cli/bin/sugarchaind"
printf '%s  %s\n' "$sender_sha" "$sender" | shasum -a 256 -c -
codesign --verify --strict "$sender"
gzip -dc "$here/fixture/regtest-100000.dat.gz" >"$work/regtest-100000.dat"
stage finalize-pins python3 "$here/native-build-metadata.py" pins "$work" "$here/timing" "$sender_archive_sha" "$sender_sha"

# This is the only scored schedule. Profiling cases run separately afterward.
stage paired-timing python3 "$here/timing/native-intel-paired.py" \
    --baseline-bin "$work/packages/A" --candidate-bin "$work/packages/B" \
    --sender-bin "$sender" --pins "$work/pins.json" \
    --fixture "$work/regtest-100000.dat" --fixture-info "$here/fixture/fixture-info.json" \
    --output "$work/measurement" --execute
