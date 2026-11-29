#!/usr/bin/env bash
set -euo pipefail
readonly here=$(cd -- "$(dirname -- "$0")" && pwd)
readonly work="${RUNNER_TEMP:?}/intel-stock-profile"
readonly release=https://github.com/decryp2kanon/sugarchain-en/releases/download/v31.1.2-en.12
export LC_ALL=en_US.UTF-8 TZ=UTC GIT_TERMINAL_PROMPT=0
test "$(uname -s)" = Darwin
test "$(uname -m)" = x86_64
test ! -e "$work"
mkdir -p "$work/logs" "$work/assets" "$work/sender" "$work/gui" "$work/tmp"
export TMPDIR="$work/tmp"
source "$here/stage-lib.sh"
stage inputs python3 "$here/stock-diagnostic.py" verify-inputs "$work"
stage download-cli curl --fail --location --connect-timeout 30 --max-time 300 --retry 3 \
    --output "$work/assets/sugarchain-en-31.1.2-macos-x86_64-cli.tar.gz" \
    "$release/sugarchain-en-31.1.2-macos-x86_64-cli.tar.gz"
stage download-gui curl --fail --location --connect-timeout 30 --max-time 300 --retry 3 \
    --output "$work/assets/sugarchain-en-31.1.2-macos-x86_64.zip" \
    "$release/sugarchain-en-31.1.2-macos-x86_64.zip"
stage verify-archives python3 "$here/stock-diagnostic.py" verify-archives "$work"
stage extract-cli tar -xzf "$work/assets/sugarchain-en-31.1.2-macos-x86_64-cli.tar.gz" -C "$work/sender"
stage extract-gui /usr/bin/ditto -x -k "$work/assets/sugarchain-en-31.1.2-macos-x86_64.zip" "$work/gui"
stage identities python3 "$here/stock-diagnostic.py" identities "$work"
gzip -dc "$here/fixture/regtest-100000.dat.gz" >"$work/regtest-100000.dat"
stage stock-profiles python3 "$here/stock-diagnostic.py" profiles "$work"
