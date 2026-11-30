#!/usr/bin/env python3
"""One diagnostic-only G profile; never calculate or grant performance acceptance."""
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
SOURCE = '80ddaf2d56ce8b6b4dd387e5a4abd2e21a52ed6d'
TREE = '18b921d52019d19db151ada7d681a0dc1b92bea3'
SENDER_SOURCE = '12ed17dbb76b3d260aa24a1323ad43c91628eeb6'
CASE_ID = 'diagnostic-J-GUI-fullheaders-5s'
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
            shipping['scored_binaries_resigned'] is False, 'Wrong exact J shipping identity')
    manifest = h.read_manifest(work)
    executable = Path(shipping['gui']['path'])
    require(digest(executable) == manifest['programs']['gui']['sha256'] == shipping['gui']['sha256'],
            'Exact shipping GUI differs')
    identity = macho_runtime.identity(executable.read_bytes(), 'x86_64')
    section = identity['runtime_sections']['__TEXT,__text']
    image = {'uuid': identity['uuid'], 'executable_sha256': digest(executable),
             'text_section_sha256': section['sha256'], 'text_section_address': section['vm_address'],
             'text_section_bytes': section['bytes']}
    write(work / 'profile-identity.json', {'source': SOURCE, 'tree': TREE, 'path': str(executable),
          'sha256': digest(executable), 'archive_sha256': digest(work / 'packet' / manifest['programs']['gui']['archive']),
          'exact_shipping_binary_executed': True, 'resigned': False, 'image': image})
    write(work / 'complete-profile-identity.json', {'status': 'passed', 'diagnostic_only': True, 'source': SOURCE,
          'tree': TREE, 'reader_sha256': READER_SHA, 'shipping_gui_sha256': digest(executable),
          'exact_shipping_binary_executed': True, 'image': image, 'proof': identity,
          'scope': 'Exact immutable shipping GUI; full runtime/zero-fill layout/UUID identity. Symbols resolve locally from matched retained compilation; no raw replacement executes.'})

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
            '--archive-sha256', profile['archive_sha256'], '--runtime-label', 'diagnostic-only-J-GUI-v16', '--runtime-source', SOURCE,
            '--runtime-tree', TREE, '--sender-runtime-source', SENDER_SOURCE, '--sender-sha256', baseline['cli']['sha256'],
            '--receiver-sha256', profile['sha256'], '--profiler', str(HERE / 'profile-owned-G-5s.py'), '--gui', '--gui-arg=-choosedatadir=0']
    result = {'diagnostic_only': True, 'scored': False, 'performance_acceptance': False, 'model_or_index_computed': False,
              'source': SOURCE, 'tree': TREE, 'case_id': CASE_ID, 'expected_case_count': 1, 'status': 'running', 'argv': argv}
    try:
        with (work / 'logs/diagnostic-case.log').open('xb') as stream:
            completed = subprocess.run(argv, env=env, stdout=stream, stderr=subprocess.STDOUT)
        record = json.loads((work / CASE_ID / 'result.json').read_text())
        raw = single_profile_case(record)
        result['case'] = {'name': CASE_ID, 'interface': 'gui', 'arm': 'DIAGNOSTIC_J_GUI', 'pair': None, 'schedule_index': None,
                          'diagnostic_only': True, 'profiled': True, 'scored': False, 'runtime_source': SOURCE, 'runtime_tree': TREE,
                          **compact(raw), 'profile': raw.get('profile')}
        require(raw.get('profile', {}).get('status') == 'passed', 'Scoped sampler ownership/completion proof failed')
        sample = Path(raw['profile']['stack_path'])
        require(sample.resolve().is_relative_to((work / CASE_ID).resolve()), 'Sample path escaped the owned case')
        text = sample.read_text(errors='strict')
        uuid = macho_identity(receiver)['uuid'].replace('-', '').lower()
        images = text.split('Binary Images:', 1)[1]
        require(any(uuid in line.replace('-', '').lower() and 'Sugarchain-Qt' in line for line in images.splitlines()),
                'Sample Binary Images do not identify exact J shipping GUI code')
        result['sample'] = {'path': str(sample), 'sha256': digest(sample), 'bytes': sample.stat().st_size,
                            'uuid': uuid, 'diagnostic_only': True}
        require(clean(raw), 'Owned receiver/sender cleanup proof is incomplete')
        require(completed.returncode == 0 and record['status'] == raw['status'] == 'passed' and
                raw['two_header_passes_verified'] is True, 'Normal diagnostic correctness failed')
        require(raw['profile']['status'] == 'passed' and raw['profile']['seconds'] == 5 and raw['profile']['interval_ms'] == 1,
                'Owned fixed sampler proof failed')
        require(raw['profile']['target_pid'] == raw['cleanup']['receiver']['pid'], 'Profile sampled a different process')
        require(digest(sender) == baseline['cli']['sha256'] and digest(receiver) == profile['sha256'], 'Executable changed during profile')
        require(digest(Path(json.loads((work / 'shipping-identities.json').read_text())['gui']['path'])) == proof['shipping_gui_sha256'],
                'Exact shipping GUI bytes changed')
        result['status'] = 'diagnostic-correctness-and-profile-passed-not-performance-acceptance'
    except Exception as exc:
        result.update(status='failed', error=type(exc).__name__ + ': ' + str(exc))
        raise
    finally:
        write(work / 'diagnostic-result.json', result)

def event(kind, value):
    text = json.dumps(value, separators=(',', ':'))
    require(len(text.encode()) < 60000, 'Diagnostic frame exceeds bounded log transport')
    print('INTEL_J_GUI_DIAGNOSTIC_' + kind + '_JSON=' + text, flush=True)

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
    case = result.get('case') or {}
    profile = case.get('profile') or {}
    paths = [work / 'logs/diagnostic-case.log']
    if profile.get('stack_path'):
        paths.append(Path(profile['stack_path']).parent / 'sample-console.log')
    for path in paths:
        if path.is_file() and path.resolve().is_relative_to(work.resolve()):
            raw = path.read_bytes()
            event('LOG', {'path': str(path), 'bytes': len(raw), 'sha256': digest(path),
                          'tail': raw[-4096:].decode('utf-8', 'replace'), 'tail_truncated': len(raw) > 4096,
                          'diagnostic_only': True})
    event('RESULT', result)
    sample = result.get('sample')
    if sample:
        path = Path(sample['path'])
        require(digest(path) == sample['sha256'], 'Owned sample changed before export')
        raw = path.read_bytes()
        if len(raw) <= RAW_CAP:
            compressed = gzip.compress(raw, mtime=0)
            chunks = [compressed[i:i+16000] for i in range(0, len(compressed), 16000)]
            event('PROFILE', {**sample, 'diagnostic_only': True, 'compression': 'gzip', 'compressed_bytes': len(compressed),
                             'compressed_sha256': __import__('hashlib').sha256(compressed).hexdigest(), 'chunks': len(chunks),
                             'raw_cap_bytes': RAW_CAP, 'truncated': False})
            for i, chunk in enumerate(chunks):
                event('PROFILE_CHUNK', {'index': i, 'count': len(chunks), 'data_base64': base64.b64encode(chunk).decode('ascii')})
        else:
            event('PROFILE', {**sample, 'raw_cap_bytes': RAW_CAP, 'truncated': True, 'export_refused': True,
                              'reason': 'Preserved original length/hash; no repeat or favorable window'})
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
