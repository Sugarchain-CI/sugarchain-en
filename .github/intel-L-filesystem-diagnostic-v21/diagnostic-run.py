#!/usr/bin/env python3
"""One diagnostic-only L filesystem trace; no performance model or acceptance."""
import base64
import gzip
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from native_inputs import digest, require, write, macho_identity
from normal_receipts import clean, compact
import macho_runtime

HERE = Path(__file__).resolve().parent
SOURCE = '979a1e40c9318ce0066c25b06e573829137fd316'
TREE = '1fc0e63e8b4c247eaca3c30035f53a1a11f4e319'
SENDER_SOURCE = '12ed17dbb76b3d260aa24a1323ad43c91628eeb6'
CASE_ID = 'diagnostic-L-GUI-filesystem-v21-fullheaders-5s'
EXPECTED_IMAGE = {'uuid': '4c4c443b55553144a1e43c1b0af2284b', 'executable_sha256': '7406d36820e9f39d0170833882d79afc589c4781732f6076b7c56bc91dc6169c', 'text_section_sha256': '7bf97acdfd6ad07d602ff32093afaddbc977215d6b3a43803c17e5b252e5d9a2', 'text_section_address': 4294992752, 'text_section_bytes': 23502016}
READER_SHA = '66d5631b63040b672a52646d347a0d9e11654cc9ba6db0791874333475d80b3a'
RAW_CAP = 8 * 1024 * 1024

def host(work):
    require(platform.system() == 'Darwin' and platform.machine() == 'x86_64', 'Native Intel macOS required')
    values = {}
    for key in ('hw.model', 'hw.logicalcpu', 'hw.physicalcpu', 'hw.memsize', 'machdep.cpu.brand_string'):
        result = subprocess.run(['/usr/sbin/sysctl', '-n', key], text=True, capture_output=True)
        values[key] = {'exit_code': result.returncode, 'value': result.stdout.strip(), 'error': result.stderr.strip()}
    write(work / 'host.json', {'diagnostic_only': True, 'platform': platform.platform(), 'kernel_release': platform.release(),
          'loadavg': list(os.getloadavg()), 'sysctl': values, 'hardware_eligibility_tuning': False,
          'scope': 'Read-only pre-case metadata; no per-core clock or hypervisor steal-time measurement'})

def helper():
    spec = importlib.util.spec_from_file_location('I3_packet_helper', HERE / 'packet-helper.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def prepare_profile(work):
    require(digest(HERE / 'macho_runtime.py') == READER_SHA, 'Complete runtime-section reader differs')
    h = helper()
    shipping = json.loads((work / 'shipping-identities.json').read_text())
    require(shipping['source'] == SOURCE and shipping['tree'] == TREE and
            shipping['scored_binaries_resigned'] is False, 'Wrong exact L shipping identity')
    manifest = h.read_manifest(work)
    executable = Path(shipping['gui']['path'])
    require(digest(executable) == manifest['programs']['gui']['sha256'] == shipping['gui']['sha256'],
            'Exact shipping GUI differs')
    identity = macho_runtime.identity(executable.read_bytes(), 'x86_64')
    section = identity['runtime_sections']['__TEXT,__text']
    image = {'uuid': identity['uuid'], 'executable_sha256': digest(executable),
             'text_section_sha256': section['sha256'], 'text_section_address': section['vm_address'],
             'text_section_bytes': section['bytes']}
    require(image == EXPECTED_IMAGE, 'Actual L shipping GUI image differs')
    write(work / 'profile-identity.json', {'source': SOURCE, 'tree': TREE, 'path': str(executable),
          'sha256': digest(executable), 'archive_sha256': digest(work / 'packet' / manifest['programs']['gui']['archive']),
          'exact_shipping_binary_executed': True, 'resigned': False, 'image': image})
    write(work / 'complete-profile-identity.json', {'status': 'passed', 'diagnostic_only': True, 'source': SOURCE,
          'tree': TREE, 'reader_sha256': READER_SHA, 'shipping_gui_sha256': digest(executable),
          'exact_shipping_binary_executed': True, 'image': image, 'proof': identity,
          'scope': 'Exact immutable L shipping GUI; full runtime/zero-fill layout/UUID identity. Symbols resolve locally from matched retained compilation; no raw replacement executes.'})

def single_profile_case(record):
    require(record.get('profiled') is True and record.get('trials') == 1 and len(record.get('cases', [])) == 1,
            'Only one explicitly profiled diagnostic case is allowed')
    return record['cases'][0]

def run(work):
    baseline = json.loads((work / 'baseline-identities.json').read_text())
    profile = json.loads((work / 'profile-identity.json').read_text())
    proof = json.loads((work / 'complete-profile-identity.json').read_text())
    require(baseline['source'] == SENDER_SOURCE and baseline['resigned'] is False and
            profile['source'] == proof['source'] == SOURCE and proof['tree'] == TREE and proof['status'] == 'passed',
            'Diagnostic source pins failed')
    sender, receiver = Path(baseline['cli']['path']), Path(profile['path'])
    require(digest(sender) == baseline['cli']['sha256'] and digest(receiver) == profile['sha256'], 'Pinned executable changed')
    isolated = work / 'diagnostic-home'
    isolated.mkdir(mode=0o700)
    env = {key: value for key, value in os.environ.items() if not key.startswith(('DYLD_', 'QT_', 'XDG_'))}
    env.update(HOME=str(isolated), CFFIXED_USER_HOME=str(isolated), QT_QPA_PLATFORM='cocoa')
    argv = [sys.executable, '-B', str(HERE / 'frozen/regtest-native-ab.py'), '--common', str(HERE / 'frozen/en8-regtest-presync.py'),
            '--resources', str(HERE / 'frozen/resource_metrics.py'), '--sender', str(sender), '--receiver', str(receiver),
            '--fixture', str(work / 'regtest-100000.dat'), '--fixture-info', str(HERE / 'fixture/fixture-info.json'),
            '--work-dir', str(work / CASE_ID), '--platform', 'macos', '--arch', 'x86_64', '--trials', '1', '--trial-seconds', '300',
            '--archive-sha256', profile['archive_sha256'], '--runtime-label', 'diagnostic-only-L-GUI-filesystem-v20', '--runtime-source', SOURCE,
            '--runtime-tree', TREE, '--sender-runtime-source', SENDER_SOURCE, '--sender-sha256', baseline['cli']['sha256'],
            '--receiver-sha256', profile['sha256'], '--profiler', str(HERE / 'trace-owned-L-5s.py'), '--gui', '--gui-arg=-choosedatadir=0']
    result = {'diagnostic_only': True, 'scored': False, 'performance_acceptance': False, 'model_or_index_computed': False,
              'source': SOURCE, 'tree': TREE, 'case_id': CASE_ID, 'expected_case_count': 1, 'status': 'running', 'argv': argv}
    try:
        with (work / 'logs/diagnostic-case.log').open('xb') as stream:
            completed = subprocess.run(argv, env=env, stdout=stream, stderr=subprocess.STDOUT)
        record = json.loads((work / CASE_ID / 'result.json').read_text())
        raw = single_profile_case(record)
        result['case'] = {'name': CASE_ID, 'interface': 'gui', 'arm': 'DIAGNOSTIC_L_GUI_FILESYSTEM_V21', 'pair': None, 'schedule_index': None,
                          'diagnostic_only': True, 'profiled': True, 'scored': False, 'runtime_source': SOURCE, 'runtime_tree': TREE,
                          **compact(raw), 'profile': raw.get('profile')}
        for kind, key, cap in (('trace', 'trace_path', RAW_CAP), ('stderr', 'stderr_path', 65536)):
            path = Path(raw['profile'][key])
            require(path.resolve().is_relative_to((work / CASE_ID).resolve()), 'Filesystem capture escaped owned case')
            if path.is_file():
                meta = raw['profile'].get('capture', {}).get(kind, {})
                require(path.stat().st_size <= cap and digest(path) == meta.get('sha256'), 'Capture bytes changed')
                result[kind] = {**meta, 'diagnostic_only': True, 'complete': raw['profile']['status'] == 'passed'}
        require(raw.get('profile', {}).get('status') == 'passed', 'Owned filesystem trace failed; no fallback/retry')
        require(clean(raw), 'Owned receiver/sender cleanup proof is incomplete')
        require(completed.returncode == 0 and record['status'] == raw['status'] == 'passed' and
                raw['two_header_passes_verified'] is True, 'Normal diagnostic correctness failed')
        require(raw['profile']['status'] == 'passed' and raw['profile']['seconds'] == 5 and raw['profile']['argv'] == ['/usr/bin/sudo', '-n', '/usr/bin/fs_usage', '-w', '-f', 'filesys', '-t', '5', str(raw['profile']['target_pid'])],
                'Owned fixed filesystem argv proof failed')
        require(raw['profile']['target_pid'] == raw['cleanup']['receiver']['pid'], 'Trace used a different process')
        require(digest(sender) == baseline['cli']['sha256'] and digest(receiver) == profile['sha256'], 'Executable changed during profile')
        require(digest(Path(json.loads((work / 'shipping-identities.json').read_text())['gui']['path'])) == proof['shipping_gui_sha256'],
                'Exact shipping GUI bytes changed')
        result['status'] = 'diagnostic-correctness-and-filesystem-passed-not-performance-acceptance'
    except Exception as exc:
        result.update(status='failed', error=type(exc).__name__ + ': ' + str(exc))
        raise
    finally:
        write(work / 'diagnostic-result.json', result)

def event(kind, value):
    text = json.dumps(value, separators=(',', ':'))
    require(len(text.encode()) < 60000, 'Diagnostic frame exceeds bounded log transport')
    print('INTEL_L_FILESYSTEM_DIAGNOSTIC_V21_' + kind + '_JSON=' + text, flush=True)

def emit(work):
    stages = work / 'stages.jsonl'
    if stages.is_file():
        for line in stages.read_text().splitlines(): event('STAGE', json.loads(line))
    for name in ('host.json', 'shipping-identities.json', 'profile-identity.json', 'complete-profile-identity.json', 'baseline-identities.json'):
        path = work / name
        if path.is_file():
            event('EVIDENCE', {'file': name, 'value': json.loads(path.read_text()), 'diagnostic_only': True})
    result_path = work / 'diagnostic-result.json'
    result = json.loads(result_path.read_text()) if result_path.is_file() else {'status': 'failed-before-case', 'diagnostic_only': True}
    log = work / 'logs/diagnostic-case.log'
    if log.is_file():
        raw = log.read_bytes()
        event('LOG', {'path': str(log), 'bytes': len(raw), 'sha256': digest(log), 'tail': raw[-4096:].decode('utf-8', 'replace'), 'tail_truncated': len(raw) > 4096, 'diagnostic_only': True})
    event('RESULT', result)
    for kind, cap in (('trace', RAW_CAP), ('stderr', 65536)):
        item = result.get(kind)
        if item:
            path = Path(item['path'])
            require(path.resolve().is_relative_to((work / CASE_ID).resolve()) and digest(path) == item['sha256'], 'Owned capture changed before export')
            raw = path.read_bytes()
            require(len(raw) <= cap, 'Captured prefix exceeds fixed cap')
            compressed = gzip.compress(raw, mtime=0)
            chunks = [compressed[i:i+16000] for i in range(0, len(compressed), 16000)]
            event(kind.upper(), {**item, 'compression': 'gzip', 'compressed_bytes': len(compressed), 'compressed_sha256': __import__('hashlib').sha256(compressed).hexdigest(), 'chunks': len(chunks), 'raw_cap_bytes': cap})
            for i, chunk in enumerate(chunks):
                event(kind.upper() + '_CHUNK', {'index': i, 'count': len(chunks), 'data_base64': base64.b64encode(chunk).decode('ascii')})
    event('END', {'diagnostic_only': True, 'performance_acceptance': False, 'scored_cases': 0, 'profiled_cases': 1 if result.get('case') else 0,
                  'candidate_source': SOURCE, 'candidate_tree': TREE, 'workflow_sha': os.environ.get('GITHUB_SHA'),
                  'calibration_runs': 0, 'model_or_index_computed': False, 'unchanged_source_timing_retry': False})


if __name__ == '__main__':
    action, work = sys.argv[1], Path(sys.argv[2])
    if action == 'host': host(work)
    elif action == 'prepare-profile': prepare_profile(work)
    elif action == 'run': run(work)
    elif action == 'emit': emit(work)
    else: raise SystemExit('Unknown diagnostic action')
