#!/usr/bin/env python3
"""One immutable native unit diagnostic; never performance evidence."""
import argparse
import base64
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SOURCE = '5ce0d32d10a1b32319b51ebfc52a136afdfb1054'
TREE = '9db6861fae2e990fda1730a3928af371275fbb8b'
CASE = 'sendmessages_getdata_reservations_and_socket_lock_scope'
PACKET_COMMIT = '6b4befad835bd034d203e2a23663e19297193f8b'
PACKET_SHA = '3e4e191948e4a91c4d13128ed1444efe5bdebe360e6713068a325b0d94470a42'
MANIFEST_SHA = '55856ff57450a631a578ac58cd84a72c939e45c2d6806bb33ea02a92e82ce673'
FULL_STREAM_LIMIT = 65536
TAIL_BYTES = 8192
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location('immutable_I_packet', HERE / 'packet-helper.py')
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)

def require(value, reason):
    if not value:
        raise ValueError(reason)

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def write(path, row):
    path.write_text(json.dumps(row, indent=2) + '\n')

def arguments(binary):
    return [str(binary), '--run_test=net_tests/' + CASE, '--log_level=message', '--report_level=detailed']

def streams(path):
    if not path.is_file():
        return {'missing': True}, []
    data = path.read_bytes()
    receipt = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
               'complete': len(data) <= FULL_STREAM_LIMIT}
    if receipt['complete']:
        segments = [('complete', data)]
    else:
        segments = [('head-8192', data[:TAIL_BYTES]), ('tail-8192', data[-TAIL_BYTES:])]
    frames = []
    for label, value in segments:
        for offset in range(0, max(1, len(value)), 16384):
            frames.append({'segment': label, 'offset': offset,
                           'base64': base64.b64encode(value[offset:offset+16384]).decode('ascii')})
    receipt['bounded_stream_fallback'] = not receipt['complete']
    return receipt, frames

def run(work):
    require(sys.platform == 'darwin' and platform.machine() == 'x86_64', 'Native Intel Mac required')
    require(work.is_absolute() and not work.exists(), 'Use a new owned absolute work directory')
    work.mkdir(parents=True)
    (work / 'tmp').mkdir()
    os.environ['TMPDIR'] = str(work / 'tmp')
    state = {'schema': 1, 'diagnostic_only': True, 'scorer_eligible': False, 'performance_acceptance': False,
             'source': SOURCE, 'tree': TREE, 'packet_commit': PACKET_COMMIT, 'packet_sha256': PACKET_SHA,
             'manifest_sha256': MANIFEST_SHA, 'case': 'net_tests/' + CASE, 'status': 'preparing',
             'workflow_sha': os.environ.get('GITHUB_SHA'), 'timed_case_count': 0, 'calibration_run_count': 0}
    code = 1
    write(work / 'receipt.json', state)
    try:
        with (work / 'bootstrap.stdout').open('w') as out, (work / 'bootstrap.stderr').open('w') as err, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            pins = helper.config()
            require(pins['source'] == SOURCE and pins['tree'] == TREE and pins['packet_git_commit'] == PACKET_COMMIT and
                    pins['packet_sha256'] == PACKET_SHA and pins['manifest_sha256'] == MANIFEST_SHA, 'Immutable I packet pins differ')
            with (work / 'download.stderr').open('wb') as log:
                fetched = subprocess.run(['curl', '--fail', '--location', '--connect-timeout', '30', '--max-time', '600',
                                          '--retry', '3', '--output', str(work / 'cross-packet.tar.gz'), pins['packet_url']],
                                         stdout=subprocess.DEVNULL, stderr=log, timeout=660)
            require(fetched.returncode == 0, 'Immutable packet download failed')
            helper.extract(work)
            helper.prepare(work)
        binary = work / 'test_bitcoin'
        identity = json.loads((work / 'test-identity.json').read_text())
        require(identity['status'] == 'passed' and identity['source'] == SOURCE, 'Actual unit identity failed')
        state['test_identity'] = identity
        state['actual_executed_binary_sha256'] = sha(binary)
        with (work / 'discovery.stdout').open('wb') as out, (work / 'discovery.stderr').open('wb') as err:
            listed = subprocess.run([str(binary), '--list_content'], stdout=out, stderr=err, timeout=60)
        content = (work / 'discovery.stdout').read_text() + (work / 'discovery.stderr').read_text()
        require(listed.returncode == 0 and len(re.findall(r'^\s*' + re.escape(CASE) + r'\*\s*$', content, re.MULTILINE)) == 1,
                'Focused unit is not enabled exactly once')
        state['enabled_discovery'] = {'status': 'passed', 'case': CASE, 'exit_code': listed.returncode}
        state['argv'] = arguments(binary)
        started = time.monotonic()
        with (work / 'unit.stdout').open('wb') as out, (work / 'unit.stderr').open('wb') as err:
            completed = subprocess.run(state['argv'], stdout=out, stderr=err, timeout=180)
        code = completed.returncode
        state.update(status='unit-completed', exit_code=code, diagnostic_unit_wall_seconds=time.monotonic()-started)
        require(sha(binary) == state['actual_executed_binary_sha256'], 'Unit executable changed during diagnostic')
    except Exception as exc:
        code = 1
        state.update(status='diagnostic-failed', error=type(exc).__name__ + ': ' + str(exc))
    finally:
        write(work / 'receipt.json', state)
    return code

def emit(work):
    receipt = json.loads((work / 'receipt.json').read_text()) if (work / 'receipt.json').is_file() else {'status': 'work-not-created'}
    receipt.update(diagnostic_only=True, scorer_eligible=False, performance_acceptance=False)
    print('INTEL_I_UNIT_DIAG_RECEIPT_JSON=' + json.dumps(receipt, separators=(',', ':')))
    names = ['unit.stdout', 'unit.stderr'] if receipt.get('status') == 'unit-completed' else ['bootstrap.stdout', 'bootstrap.stderr', 'download.stderr', 'unit.stdout', 'unit.stderr']
    for name in names:
        identity, frames = streams(work / name)
        print('INTEL_I_UNIT_DIAG_STREAM_JSON=' + json.dumps({'file': name, **identity}, separators=(',', ':')))
        for frame in frames:
            print('INTEL_I_UNIT_DIAG_DATA_JSON=' + json.dumps({'file': name, **frame}, separators=(',', ':')))
    print('INTEL_I_UNIT_DIAG_END_JSON=' + json.dumps({'diagnostic_only': True, 'scorer_eligible': False,
          'source': SOURCE, 'tree': TREE, 'workflow_sha': os.environ.get('GITHUB_SHA'),
          'unit_exit_code': receipt.get('exit_code'), 'timed_cases': 0, 'calibration_runs': 0}, separators=(',', ':')))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('run', 'emit'))
    parser.add_argument('work', type=Path)
    args = parser.parse_args()
    if args.mode == 'run':
        raise SystemExit(run(args.work))
    emit(args.work)

if __name__ == '__main__':
    main()
