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
import base64, hashlib, json, re, sys
data=Path(sys.argv[1]).read_bytes()
ansi=re.compile(rb'\[[0-?]*[ -/]*[@-~]')
noise=re.compile(rb'^(?:[^:\r\n]+:[0-9]+: )?Test (?:suite|case) "[^"\r\n]*" is skipped because disabled$')
kept=[];removed=0
for line in data.splitlines(keepends=True):
    clean=ansi.sub(b'',line).strip()
    if noise.fullmatch(clean): removed+=1
    else: kept.append(line)
selected=b''.join(kept);limit=65536
complete=len(selected)<=limit
segments=[('complete',selected)] if complete else [('head-32768',selected[:32768]),('tail-32768',selected[-32768:])]
print('INTEL_STAGE_FAILURE_LOG_JSON='+json.dumps({'full_bytes':len(data),'full_sha256':hashlib.sha256(data).hexdigest(),'disabled_skip_lines_removed':removed,'relevant_bytes':len(selected),'relevant_complete':complete,'truncated':not complete,'original_private_log_unchanged':True},separators=(',',':')))
for segment,value in segments:
    for offset in range(0,max(1,len(value)),16384):
        print('INTEL_STAGE_FAILURE_DATA_JSON='+json.dumps({'segment':segment,'offset':offset,'base64':base64.b64encode(value[offset:offset+16384]).decode('ascii')},separators=(',',':')))
PY
    fi
    return "$code"
}
