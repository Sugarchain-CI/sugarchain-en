#!/usr/bin/env bash
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
readonly here work="${RUNNER_TEMP:?}/intel-current-reference"
readonly source_sha=9a9dc6c2e12c9f9b3179d50b056e07a2def1b761
export DEVELOPER_DIR=/Applications/Xcode_26.1.1.app/Contents/Developer
export MACOSX_DEPLOYMENT_TARGET=14.0 LC_ALL=en_US.UTF-8 TZ=UTC GIT_TERMINAL_PROMPT=0 GIT_OPTIONAL_LOCKS=0
test "$(uname -s)" = Darwin
test "$(uname -m)" = x86_64
test -d "$DEVELOPER_DIR"
test ! -e "$work"
mkdir -p "$work/logs" "$work/tmp" "$work/package/bin" "$work/sender"
export TMPDIR="$work/tmp"
source "$here/stage-lib.sh"
stage host python3 "$here/reference-metadata.py" host "$work"
cc=$(xcrun -f clang)
cxx=$(xcrun -f clang++)
sdk=$(xcrun --sdk macosx --show-sdk-path)
sdk_version=$(xcrun --sdk macosx --show-sdk-version)
xcodebuild -version >"$work/xcode-version.txt"
grep -q 'Xcode 26.1.1' "$work/xcode-version.txt"
grep -q 'Build version 17B100' "$work/xcode-version.txt"
cat >"$work/thread-api-abi.c" <<'C'
#include <libproc.h>
#include <stddef.h>
#include <stdio.h>
int main(void) {
    printf("{\"bytes\":%zu,\"user_offset\":%zu,\"system_offset\":%zu,\"name_offset\":%zu,\"id64_flavor\":%d}\n",
        sizeof(struct proc_threadinfo), offsetof(struct proc_threadinfo,pth_user_time),
        offsetof(struct proc_threadinfo,pth_system_time), offsetof(struct proc_threadinfo,pth_name), PROC_PIDTHREADID64INFO);
    return 0;
}
C
stage thread-api-abi-build "$cc" -isysroot "$sdk" -mmacosx-version-min=14.0 "$work/thread-api-abi.c" -o "$work/thread-api-abi"
stage thread-api-abi "$work/thread-api-abi"
stage thread-api-selftest python3 "$here/message_thread_macos.py"
stage thread-api-verified python3 "$here/reference-metadata.py" thread-abi "$work"
stage calibrator-inputs python3 "$here/reference-metadata.py" calibrator-inputs "$work" "$here/calibration"
stage calibrator-signature codesign --verify --strict "$here/calibration/cpu-calibrator-macos-x86_64"
stage calibrator-kat "$here/calibration/cpu-calibrator-macos-x86_64" --kat
stage calibrator-verified python3 "$here/reference-metadata.py" calibrator "$work" "$here/calibration"
cat >"$work/compiler-smoke.cpp" <<'CPP'
#include <thread>
int main() { std::jthread worker([](std::stop_token stop) { while (!stop.stop_requested()) std::this_thread::yield(); }); worker.request_stop(); }
CPP
stage compiler-smoke "$cxx" -std=c++20 -O3 -flto=thin -isysroot "$sdk" -mmacosx-version-min=14.0 "$work/compiler-smoke.cpp" -o "$work/compiler-smoke"
stage compiler-smoke-run "$work/compiler-smoke"
stage bootstrap brew install cmake make ninja pkgconf autoconf automake libtool bison xz
bison_prefix=$(brew --prefix bison)
export PATH="$bison_prefix/bin:$PATH"
stage source-init git init -q "$work/source"
stage source-remote git -C "$work/source" remote add origin https://github.com/decryp2kanon/sugarchain-en.git
stage source-fetch git -C "$work/source" -c http.lowSpeedTime=60 -c http.lowSpeedLimit=1024 fetch --no-tags --depth=1 origin "$source_sha"
stage source-checkout git -C "$work/source" -c advice.detachedHead=false checkout --detach FETCH_HEAD
stage source-verified python3 "$here/reference-metadata.py" source "$work"
cp -R "$work/source/depends" "$work/depends"
host=$("$work/depends/config.guess")
[[ "$host" == x86_64-apple-darwin* ]]
prefix="$work/depends/$host"
stage depends gmake -C "$work/depends" -j2 HOST="$host" NO_IPC=1 NO_USDT=1 OSX_SDK="$sdk" OSX_SDK_VERSION="$sdk_version" \
    SOURCES_PATH="$work/dependency-sources" LOG=1 DOWNLOAD_RETRIES=3 DOWNLOAD_CONNECT_TIMEOUT=30
stage inputs python3 "$here/reference-metadata.py" inputs "$work" "$sdk" "$prefix" "$cc" "$cxx"
stage configure cmake -S "$work/source" -B "$work/build" -G Ninja -DCMAKE_TOOLCHAIN_FILE="$prefix/toolchain.cmake" \
    -DCMAKE_C_COMPILER="$cc" -DCMAKE_CXX_COMPILER="$cxx" -DCMAKE_OBJCXX_COMPILER="$cxx" -DCMAKE_OSX_SYSROOT="$sdk" \
    -DCMAKE_OSX_ARCHITECTURES=x86_64 -DCMAKE_OSX_DEPLOYMENT_TARGET=14.0 -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DCMAKE_C_FLAGS_RELEASE=-O3 -DCMAKE_CXX_FLAGS_RELEASE=-O3 \
    -DCMAKE_INSTALL_PREFIX="$work/installed" \
    -DCMAKE_OBJCXX_FLAGS_RELEASE=-O3 -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=ON -DCMAKE_JOB_POOLS=link=1 -DCMAKE_JOB_POOL_LINK=link \
    -DBUILD_SHARED_LIBS=OFF -DREDUCE_EXPORTS=ON -DBUILD_GUI=ON -DENABLE_WALLET=ON -DENABLE_IPC=OFF \
    -DBUILD_TESTS=ON -DBUILD_GUI_TESTS=OFF -DBUILD_BENCH=OFF -DBUILD_FUZZ_BINARY=OFF -DBUILD_TX=OFF -DBUILD_UTIL=OFF \
    -DBUILD_WALLET_TOOL=OFF -DINSTALL_MAN=OFF -DWITH_USDT=OFF
stage configure-verified python3 "$here/reference-metadata.py" verify-config "$work" "$prefix"
stage build cmake --build "$work/build" --parallel 2 --target bitcoind bitcoin-cli bitcoin-qt test_bitcoin
stage build-verified python3 "$here/reference-metadata.py" verify-build "$work" "$prefix"
stage discovery python3 "$here/reference-metadata.py" discover "$work" "$work/build/bin/test_bitcoin"
stage tests-validationinterface "$work/build/bin/test_bitcoin" --run_test=validationinterface_tests --report_level=short --log_level=test_suite
stage tests-scheduler "$work/build/bin/test_bitcoin" --run_test=scheduler_tests --report_level=short --log_level=test_suite
stage tests-yield "$work/build/bin/test_bitcoin" --run_test=scheduler_tests/serial_callbacks_yield_to_ready_scheduler_tasks --report_level=short --log_level=test_suite
stage tests-blocked-wake "$work/build/bin/test_bitcoin" --run_test=scheduler_tests/scheduler_wakes_other_worker_while_callback_blocked --report_level=short --log_level=test_suite
stage tests-exception-stop "$work/build/bin/test_bitcoin" --run_test=scheduler_tests/serial_callbacks_resume_after_exception_and_stop --report_level=short --log_level=test_suite
stage units-verified python3 "$here/reference-metadata.py" units "$work"
stage deploy cmake --build "$work/build" --parallel 2 --target deploydir
cp "$work/build/bin/sugarchaind" "$work/package/bin/"
cp -R "$work/build/dist/Sugarchain-Qt.app" "$work/package/"
stage gui-symbols python3 "$here/gui-symbols.py" preserve "$work" "$work/build/bin/sugarchain-qt" \
    "$work/build/dist/Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt" "$work/package/Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt"
stage sign-cli codesign --force --sign - "$work/package/bin/sugarchaind"
stage sign-gui codesign --force --deep --sign - "$work/package/Sugarchain-Qt.app"
stage gui-verified python3 "$here/gui-symbols.py" verify "$work" "$work/package/Sugarchain-Qt.app/Contents/MacOS/Sugarchain-Qt"
stage reference-archive tar -czf "$work/package/reference.tar.gz" -C "$work/package" bin Sugarchain-Qt.app
stage download-sender curl --fail --location --connect-timeout 30 --max-time 300 --retry 3 --output "$work/sender.tar.gz" \
    https://github.com/decryp2kanon/sugarchain-en/releases/download/v31.1.2-en.12/sugarchain-en-31.1.2-macos-x86_64-cli.tar.gz
printf '%s  %s\n' af0509f58fdd1cb4b4ab01c36d70694ded68ee27d3c620bc7145b2b020bcc742 "$work/sender.tar.gz" | shasum -a 256 -c -
stage sender-extract tar -xzf "$work/sender.tar.gz" -C "$work/sender"
gzip -dc "$here/fixture/regtest-100000.dat.gz" >"$work/regtest-100000.dat"
stage identities python3 "$here/reference-run.py" identities "$work"
stage calibration-before "$here/calibration/cpu-calibrator-macos-x86_64" --run
stage reference python3 "$here/reference-run.py" reference "$work"
stage calibration-after "$here/calibration/cpu-calibrator-macos-x86_64" --run
stage profiles python3 "$here/reference-run.py" profiles "$work"
