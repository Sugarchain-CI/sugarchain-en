#!/usr/bin/env bash
# Copyright (c) 2026 The Sugarchain En developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.

export LC_ALL=C

set -euo pipefail

test "$(uname -s)" = Darwin
: "${RUNNER_TEMP:?}" "${GITHUB_ENV:?}" "${GITHUB_PATH:?}"
: "${CC:?}" "${CXX:?}" "${CXXFLAGS:?}" "${LDFLAGS:?}" "${SDKROOT:?}"
test -x "$CC"
test -x "$CXX"
test -d "$SDKROOT"
case "$CXX" in */bin/clang++) llvm_prefix=${CXX%/bin/clang++} ;; *) exit 1 ;; esac
test -f "${llvm_prefix}/lib/c++/libc++.1.dylib"

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
work_root=$(mktemp -d "${RUNNER_TEMP}/native-capnp.XXXXXX")
case "$work_root" in *"'"*|*$'\n'*) exit 1 ;; esac
prefix="${work_root}/prefix"
probe_source="${work_root}/probe-source"
mkdir "$probe_source"
cp "${repo_root}/ci/test/native_capnp_exception.cpp" "${probe_source}/probe.cpp"
cat > "${probe_source}/CMakeLists.txt" <<'CMAKE'
cmake_minimum_required(VERSION 3.22)
project(NativeCapnpExceptionProbe LANGUAGES CXX)
find_package(CapnProto 1.5 CONFIG REQUIRED)
add_executable(native-capnp-exception-probe probe.cpp)
target_compile_features(native-capnp-exception-probe PRIVATE cxx_std_20)
set_target_properties(native-capnp-exception-probe PROPERTIES CXX_EXTENSIONS OFF)
target_link_libraries(native-capnp-exception-probe PRIVATE CapnProto::kj)
file(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/capnp-origin.txt" CONTENT
"config=${CapnProto_DIR}\nkj=$<TARGET_FILE:CapnProto::kj>\ncapnp=$<TARGET_FILE:CapnProto::capnp_tool>\ncapnpc=$<TARGET_FILE:CapnProto::capnpc_cpp>\n")
CMAKE

run_stage() {
  local name=$1
  shift
  printf 'native CapnProto stage: %s; log: %s/%s.log\n' "$name" "$work_root" "$name"
  if "$@" > "${work_root}/${name}.log" 2>&1; then
    return 0
  else
    local status=$?
    tail -c 4096 "${work_root}/${name}.log"
    return "$status"
  fi
}

configure_probe() {
  cmake -S "$probe_source" -B "$2" -G Ninja \
    "-DCapnProto_DIR=$1/lib/cmake/CapnProto" \
    "-DCMAKE_CXX_COMPILER=$CXX" "-DCMAKE_CXX_FLAGS=$CXXFLAGS" \
    "-DCMAKE_EXE_LINKER_FLAGS=$LDFLAGS" "-DCMAKE_OSX_SYSROOT=$SDKROOT"
}

# Record the existing bottle separately. Its result never qualifies the repair.
baseline="${work_root}/before-bottle"
baseline_status=configure-failed
if run_stage before-configure configure_probe "$(brew --prefix capnp)" "$baseline"; then
  baseline_status=build-failed
  if run_stage before-build cmake --build "$baseline" --parallel 2; then
    baseline_status=exception-contract-mismatch
    if run_stage before-run "${baseline}/native-capnp-exception-probe"; then
      baseline_status=exception-contract-matched
    fi
    run_stage before-linkage otool -L "${baseline}/native-capnp-exception-probe" || true
  fi
fi
printf '%s\n' "$baseline_status" > "${work_root}/before-classification.txt"
printf 'Before-bottle classification (diagnostic only): %s\n' "$baseline_status"

archive="${work_root}/capnproto-1.5.0.tar.gz"
run_stage download curl --fail --location --silent --show-error --retry 3 \
  --output "$archive" https://github.com/capnproto/capnproto/archive/refs/tags/v1.5.0.tar.gz
printf '%s  %s\n' d5ebdf858e9885c33d4b3f765006d68bd66e9b002bf4d607ff4317ef9c1aac6a "$archive" | shasum -a 256 -c -
tar -xf "$archive" -C "$work_root"
# CapnProto requires extensions. Bootstrap test executables are separate from core tests.
# Keep the existing macOS bottle's OpenSSL/Zlib feature selection.
run_stage configure cmake -S "${work_root}/capnproto-1.5.0" -B "${work_root}/build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_STANDARD=20 -DCMAKE_CXX_EXTENSIONS=ON \
  -DBUILD_SHARED_LIBS=OFF -DBUILD_TESTING=OFF -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
  -DWITH_OPENSSL=OFF -DWITH_ZLIB=ON \
  "-DCMAKE_C_COMPILER=$CC" "-DCMAKE_CXX_COMPILER=$CXX" \
  "-DCMAKE_CXX_FLAGS=$CXXFLAGS" "-DCMAKE_OSX_SYSROOT=$SDKROOT" \
  "-DCMAKE_EXE_LINKER_FLAGS=$LDFLAGS" "-DCMAKE_SHARED_LINKER_FLAGS=$LDFLAGS" \
  "-DCMAKE_MODULE_LINKER_FLAGS=$LDFLAGS" "-DCMAKE_INSTALL_PREFIX=$prefix"
run_stage build cmake --build "${work_root}/build" --parallel 2
run_stage install cmake --install "${work_root}/build"
test -x "${prefix}/bin/capnp"
test -x "${prefix}/bin/capnpc-c++"

corrected="${work_root}/corrected"
run_stage corrected-configure configure_probe "$prefix" "$corrected"
run_stage corrected-build cmake --build "$corrected" --parallel 2
printf 'config=%s/lib/cmake/CapnProto\nkj=%s/lib/libkj.a\ncapnp=%s/bin/capnp\ncapnpc=%s/bin/capnpc-c++\n' \
  "$prefix" "$prefix" "$prefix" "$prefix" > "${work_root}/expected-origin.txt"
cmp "${work_root}/expected-origin.txt" "${corrected}/capnp-origin.txt"
run_stage corrected-linkage otool -L "${corrected}/native-capnp-exception-probe"
grep -F "${llvm_prefix}/lib/c++/libc++.1.dylib" "${work_root}/corrected-linkage.log"
run_stage corrected-run "${corrected}/native-capnp-exception-probe"
cat "${corrected}/capnp-origin.txt" "${work_root}/corrected-run.log"

# Publish selection only after the corrected exception and jthread probe passes.
printf 'SUGARCHAIN_NATIVE_CAPNP_PREFIX=%s\n' "$prefix" >> "$GITHUB_ENV"
printf '%s/bin\n' "$prefix" >> "$GITHUB_PATH"
