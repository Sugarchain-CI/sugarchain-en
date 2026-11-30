#!/usr/bin/env bash
# Source from a driver with `set -euo pipefail` and an owned `$work/logs`.
stage() {
    local name=$1
    shift
    local started=$SECONDS code
    printf 'INTEL_NATIVE_STAGE_START %s elapsed_job_seconds=%s\n' "$name" "$SECONDS"
    # A conditional invocation of a shell function suppresses errexit within
    # that function. Run the strict subshell outside a conditional instead.
    set +e
    (set -e; "$@") >"$work/logs/$name.log" 2>&1
    code=$?
    set -e
    python3 - "$work/stages.jsonl" "$name" "$code" "$((SECONDS - started))" "$SECONDS" "$@" <<'PY'
import json, sys
with open(sys.argv[1], 'a') as stream:
    stream.write(json.dumps({'stage':sys.argv[2], 'exit_code':int(sys.argv[3]),
        'duration_seconds':int(sys.argv[4]), 'elapsed_job_seconds':int(sys.argv[5]), 'argv':sys.argv[6:]})+'\n')
PY
    if [[ "$code" == 0 ]]; then
        printf 'INTEL_NATIVE_STAGE_PASS %s duration_seconds=%s\n' "$name" "$((SECONDS - started))"
    else
        printf 'INTEL_NATIVE_STAGE_FAIL %s exit=%s duration_seconds=%s\n' "$name" "$code" "$((SECONDS - started))"
        python3 - "$work/logs/$name.log" <<'PY'
from pathlib import Path
import sys
print(Path(sys.argv[1]).read_bytes()[-6000:].decode('utf-8',errors='replace'))
PY
    fi
    return "$code"
}
