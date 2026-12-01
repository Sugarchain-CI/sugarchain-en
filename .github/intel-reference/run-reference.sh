#!/usr/bin/env bash
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
readonly here work="${RUNNER_TEMP:?}/intel-controlled-S-v42"
export DEVELOPER_DIR=/Applications/Xcode_26.1.1.app/Contents/Developer
export MACOSX_DEPLOYMENT_TARGET=14.0 LC_ALL=en_US.UTF-8 TZ=UTC GIT_TERMINAL_PROMPT=0 GIT_OPTIONAL_LOCKS=0
test "$(uname -s)" = Darwin
test "$(uname -m)" = x86_64
test -d "$DEVELOPER_DIR"
test ! -e "$work"
mkdir -p "$work/logs" "$work/tmp" "$work/sender"
export TMPDIR="$work/tmp"
source "$here/stage-lib.sh"
stage packet-configuration python3 "$here/packet-helper.py" config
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
packet_url=$(python3 "$here/packet-helper.py" url)
stage packet-download curl --fail --location --connect-timeout 30 --max-time 600 --retry 3 --output "$work/cross-packet.tar.gz" "$packet_url"
stage packet-extract python3 "$here/packet-helper.py" extract "$work"
stage shipping-verified python3 "$here/packet-helper.py" prepare "$work"
stage discovery python3 "$here/reference-metadata.py" discover "$work" "$work/test_bitcoin"
stage tests-validationinterface "$work/test_bitcoin" --run_test=validationinterface_tests:blockmanager_tests --report_level=short --log_level=test_suite
stage tests-scheduler "$work/test_bitcoin" --run_test=scheduler_tests --report_level=short --log_level=test_suite
stage tests-yield "$work/test_bitcoin" --run_test=scheduler_tests/serial_callbacks_yield_to_ready_scheduler_tasks --report_level=short --log_level=test_suite
stage tests-blocked-wake "$work/test_bitcoin" --run_test=scheduler_tests/scheduler_wakes_other_worker_while_callback_blocked --report_level=short --log_level=test_suite
stage tests-exception-stop "$work/test_bitcoin" --run_test=scheduler_tests/serial_callbacks_resume_after_exception_and_stop --report_level=short --log_level=test_suite
stage tests-getdata-lock-scope "$work/test_bitcoin" --run_test=net_tests/sendmessages_getdata_reservations_and_socket_lock_scope --report_level=short --log_level=test_suite
stage tests-message-wakes "$work/test_bitcoin" --run_test=net_tests/message_handler_pending_wakes_are_latched:net_tests/message_handler_signal_wakes_and_interrupts:net_tests/message_batches_bound_work_and_respect_termination:net_tests/accepted_peer_wakes_message_handler --report_level=short --log_level=test_suite
stage units-verified python3 "$here/reference-metadata.py" units "$work"
python3 "$here/n5-attester.py" --config "$here/N5-config.json" --work "$work" --output "$work/N5-unit-attestation.json" --bind-action-environment
stage baseline-cli-download curl --fail --location --connect-timeout 30 --max-time 300 --retry 3 --output "$work/baseline-cli.tar.gz" "$(python3 "$here/stock-a.py" url cli)"
stage baseline-gui-download curl --fail --location --connect-timeout 30 --max-time 300 --retry 3 --output "$work/baseline-gui.zip" "$(python3 "$here/stock-a.py" url gui)"
stage baseline-verified python3 "$here/stock-a.py" prepare "$work"
gzip -dc "$here/fixture/regtest-100000.dat.gz" >"$work/regtest-100000.dat"
stage identities python3 "$here/controlled-run.py" identities "$work"
for number in 1 2 3; do
    stage "warmup-$number" python3 "$here/calibration-run.py" "$work" "warmup-$number"
done
stage precheck python3 "$here/calibration-run.py" "$work" precheck
stage calibration-before python3 "$here/calibration-run.py" "$work" calibration-before
stage prelude-stability python3 "$here/stability-gate.py" "$work"
stage controlled-cases python3 "$here/controlled-run.py" run "$work"
stage calibration-after python3 "$here/calibration-run.py" "$work" calibration-after
stage post-stability python3 "$here/stability-gate.py" "$work" post
