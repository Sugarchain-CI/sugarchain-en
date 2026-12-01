#!/usr/bin/env bash
set -euo pipefail
umask 077
here=$(cd -- "$(dirname -- "$0")" && pwd)
readonly here work="${RUNNER_TEMP:?}/intel-Q40-GUI-diagnostic"
export LC_ALL=en_US.UTF-8 TZ=UTC GIT_TERMINAL_PROMPT=0 GIT_OPTIONAL_LOCKS=0
export PYTHONDONTWRITEBYTECODE=1
test "$(uname -s)" = Darwin
test "$(uname -m)" = x86_64
test -d "${RUNNER_TEMP:?}"
test ! -L "$RUNNER_TEMP"
test -O "$RUNNER_TEMP"
test ! -e "$work"
test ! -L "$work"
mkdir -m 700 "$work"
mkdir -m 700 "$work/logs" "$work/tmp"
export TMPDIR="$work/tmp"
source "$here/stage-lib.sh"
stage packet-configuration python3 -B "$here/packet-helper.py" config
stage host python3 -B "$here/diagnostic-run.py" host "$work"
packet_url=$(python3 -B "$here/packet-helper.py" url)
stage packet-download curl --fail --location --connect-timeout 30 --max-time 600 --retry 3 --output "$work/cross-packet.tar.gz" "$packet_url"
stage packet-extract python3 -B "$here/packet-helper.py" extract "$work"
stage shipping-verified python3 -B "$here/packet-helper.py" prepare "$work"
stage shipping-Q-gui-identity python3 -B "$here/diagnostic-run.py" prepare-profile "$work"
stage sender-cli-download curl --fail --location --connect-timeout 30 --max-time 300 --retry 3 --output "$work/baseline-cli.tar.gz" "$(python3 -B "$here/stock-a.py" url cli)"
stage baseline-gui-download curl --fail --location --connect-timeout 30 --max-time 300 --retry 3 --output "$work/baseline-gui.zip" "$(python3 -B "$here/stock-a.py" url gui)"
stage published-baseline-verified python3 -B "$here/stock-a.py" prepare "$work"
gzip -dc "$here/fixture/regtest-100000.dat.gz" >"$work/regtest-100000.dat"
stage ONE-unscored-Q40-GUI-sample-case python3 -B "$here/diagnostic-run.py" run "$work"
