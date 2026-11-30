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
import hashlib
import io
import resource
import stat
import tarfile
import traceback

# Process-local privacy default also covers the standalone emit invocation.
os.umask(0o077)
from native_inputs import digest, require, write, macho_identity
from normal_receipts import clean, compact
import macho_runtime

HERE = Path(__file__).resolve().parent
SOURCE = '979a1e40c9318ce0066c25b06e573829137fd316'
TREE = '1fc0e63e8b4c247eaca3c30035f53a1a11f4e319'
SENDER_SOURCE = '12ed17dbb76b3d260aa24a1323ad43c91628eeb6'
CASE_ID = 'diagnostic-L-GUI-CPU-v22-fullheaders-5s'
EXPECTED_IMAGE = {'uuid': '4c4c443b55553144a1e43c1b0af2284b', 'executable_sha256': '7406d36820e9f39d0170833882d79afc589c4781732f6076b7c56bc91dc6169c', 'text_section_sha256': '7bf97acdfd6ad07d602ff32093afaddbc977215d6b3a43803c17e5b252e5d9a2', 'text_section_address': 4294992752, 'text_section_bytes': 23502016}
READER_SHA = '66d5631b63040b672a52646d347a0d9e11654cc9ba6db0791874333475d80b3a'
RAW_CAP = 16 * 1024 * 1024
RECIPIENT_SHA = "07dec006bd452ba486efd0ebd575329a17af101ef8d4ca22703f73af9bef6b47"

def admit_private_work(work, create=False):
    os.umask(0o077)
    parent_value = os.environ.get('RUNNER_TEMP')
    require(isinstance(parent_value, str) and Path(parent_value).is_absolute(), 'Existing absolute runner directory required')
    parent = Path(parent_value)
    require(parent.is_dir() and not parent.is_symlink() and parent.stat().st_uid == os.getuid(), 'Owned runner directory required')
    expected = parent / 'intel-L-CPU-diagnostic-v22-r2'
    require(work.is_absolute() and work == expected and not work.is_symlink(), 'Exact private diagnostic work path required')
    if not work.exists():
        require(create, 'Diagnostic work directory missing')
        work.mkdir(mode=0o700)
    require(work.is_dir() and work.stat().st_uid == os.getuid() and work.stat().st_mode & 0o077 == 0,
            'Existing work directory must already be owned and private')
    for name in ['logs', 'tmp']:
        path = work / name
        if not path.exists(): path.mkdir(mode=0o700)
        require(path.is_dir() and not path.is_symlink() and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0,
                'Owned private diagnostic subdirectory required')
    return work

def runtime_environment(work, isolated=None):
    inherited_user_directory = os.environ.get('HOME')
    require(isinstance(inherited_user_directory, str) and Path(inherited_user_directory).is_absolute(), 'Existing absolute HOME required')
    private_config_dir = isolated or work / 'transport-config'
    private_config_dir.mkdir(mode=0o700, exist_ok=True)
    require(private_config_dir.is_dir() and not private_config_dir.is_symlink() and
            private_config_dir.stat().st_uid == os.getuid() and private_config_dir.stat().st_mode & 0o077 == 0,
            'Owned private configuration directory required')
    return {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LANG': 'en_US.UTF-8', 'LC_ALL': 'en_US.UTF-8',
            'TZ': 'UTC', 'TMPDIR': str(work / 'tmp'), 'HOME': inherited_user_directory, 'CFFIXED_USER_HOME': str(private_config_dir),
            'QT_QPA_PLATFORM': 'cocoa', 'PYTHONDONTWRITEBYTECODE': '1'}


def cms_command(source, target):
    return ['/usr/bin/openssl', 'cms', '-encrypt', '-binary', '-aes-256-cbc', '-outform', 'DER',
            '-in', str(source), '-out', str(target), '-recip', str(HERE / 'transport-recipient.pem'),
            '-keyopt', 'rsa_padding_mode:oaep', '-keyopt', 'rsa_oaep_md:sha256', '-keyopt', 'rsa_mgf1_md:sha256']

def private_command(argv, work, name, file_limit=65536):
    out, err = work / (name + '.stdout'), work / (name + '.stderr')
    require(not out.exists() and not err.exists(), 'Preserve private command output')
    def bounded_file_limit(): resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit, file_limit))
    with out.open('xb') as stdout, err.open('xb') as stderr:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                              env=runtime_environment(work), preexec_fn=bounded_file_limit, timeout=60)
    require(out.stat().st_size <= 65536 and err.stat().st_size <= 65536 and done.returncode == 0,
            'Private native capability/encryption command failed')
    return {'argv': argv, 'exit_code': done.returncode, 'stdout_sha256': digest(out), 'stderr_sha256': digest(err)}

def transport_preflight(work):
    require(digest(HERE / 'transport-recipient.pem') == RECIPIENT_SHA, 'Recipient certificate differs')
    probe = work / 'cms-nonsecret-probe.txt'
    probe.write_bytes(b'L22 fixed nonsecret transport capability probe\n')
    proof = private_command(cms_command(probe, work / 'cms-probe.der'), work, 'cms-probe')
    write(work / 'transport-qualified.json', {'status': 'passed', 'recipient_sha256': RECIPIENT_SHA, 'proof': proof})
    for label, argv in [('xcode-version', ['/usr/bin/xcodebuild', '-version']),
                        ('xctrace-record-help', ['/usr/bin/xcrun', 'xctrace', 'help', 'record']),
                        ('xctrace-export-help', ['/usr/bin/xcrun', 'xctrace', 'help', 'export'])]:
        private_command(argv, work, label)

def seal_payload(work):
    require(digest(HERE / 'transport-recipient.pem') == RECIPIENT_SHA, 'Wrong recipient')
    transport = json.loads((work / 'transport-qualified.json').read_text())
    require(transport['status'] == 'passed' and transport['recipient_sha256'] == RECIPIENT_SHA, 'CMS capability unavailable')
    selected = {}
    def add(path, name):
        if not path.exists(): return
        require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1, 'Only owned regular nonlinked payload files')
        require(not name.startswith('/') and '..' not in Path(name).parts and name not in selected, 'Unsafe payload name')
        selected[name] = path
    for name in ['host.json', 'shipping-identities.json', 'profile-identity.json', 'complete-profile-identity.json',
                 'baseline-identities.json', 'diagnostic-result.json', 'transport-qualified.json', 'stages.jsonl',
                 'host-failure.json', 'prepare-profile-failure.json', 'run-failure.json']:
        add(work / name, 'metadata/' + name)
    add(work / CASE_ID / 'result.json', 'metadata/case-result.json')
    for path in sorted((work / 'logs').glob('*.log')): add(path, 'logs/' + path.name)
    for name in ['cms-probe', 'xcode-version', 'xctrace-record-help', 'xctrace-export-help']:
        for ext in ['stdout', 'stderr']: add(work / (name + '.' + ext), 'capabilities/' + name + '.' + ext)
    profile = work / CASE_ID / 'profile' / 'profile-evidence'
    for name in ['record.stdout', 'record.stderr', 'toc.stdout', 'toc.stderr', 'time-profile.stdout',
                 'time-profile.stderr', 'time-profiler-receipt.json']:
        add(profile / name, 'profile/' + name)
    trace = profile / 'receiver.trace'
    trace_items = []
    if trace.exists():
        bounds_spec = importlib.util.spec_from_file_location('sealed_trace_bounds', HERE / 'profile-owned-L-5s.py')
        bounds_module = importlib.util.module_from_spec(bounds_spec)
        bounds_spec.loader.exec_module(bounds_module)
        trace_items, trace_bytes = bounds_module.bundle_inventory(trace)
        for path, size in trace_items:
            add(path, 'trace/' + str(path.relative_to(trace)))
    require(0 < len(selected) <= 4096 and sum(p.stat().st_size for p in selected.values()) <= 176 * 1024 * 1024, 'Payload inventory cap exceeded')
    inner = {'schema': 1, 'source': SOURCE, 'tree': TREE, 'diagnostic_only': True, 'model_or_index_computed': False,
             'recipient_sha256': RECIPIENT_SHA, 'workflow_sha': os.environ.get('GITHUB_SHA'), 'run_id': int(os.environ.get('GITHUB_RUN_ID', '0')), 'run_attempt': int(os.environ.get('GITHUB_RUN_ATTEMPT', '0')), 'CPU_schema_interpretation': 'Pending observed-data review after authenticated private decryption',
             'files': {n: {'bytes': p.stat().st_size, 'sha256': digest(p)} for n, p in selected.items()}}
    manifest = json.dumps(inner, sort_keys=True, indent=2).encode() + b'\n'
    plain, cipher = work / 'private-payload.tar.gz', work / 'private-payload.cms'
    require(not plain.exists() and not cipher.exists(), 'Seal exactly once')
    if trace.exists():
        final_trace_items, final_trace_bytes = bounds_module.bundle_inventory(trace)
        require([(str(path.relative_to(trace)), size) for path, size in final_trace_items] ==
                [(str(path.relative_to(trace)), size) for path, size in trace_items], 'Trace inventory changed before sealing')
    with plain.open('xb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', mtime=0) as compressed, tarfile.open(fileobj=compressed, mode='w|') as archive:
        info = tarfile.TarInfo('inner-manifest.json'); info.size = len(manifest); info.mode = 0o600; archive.addfile(info, io.BytesIO(manifest))
        for name, path in selected.items():
            info = tarfile.TarInfo(name); info.size = path.stat().st_size; info.mode = 0o600
            with path.open('rb') as stream: archive.addfile(info, stream)
    require(plain.stat().st_size <= RAW_CAP - 65536, 'Compressed private payload transport cap exceeded')
    require(all(digest(path) == inner['files'][name]['sha256'] for name, path in selected.items()), 'Private inputs changed during sealing')
    private_command(cms_command(plain, cipher), work, 'cms-seal', file_limit=RAW_CAP)
    require(0 < cipher.stat().st_size <= RAW_CAP, 'Ciphertext transport cap exceeded')
    return cipher

def host(work):
    transport_preflight(work)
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
    env = runtime_environment(work, isolated)
    argv = [sys.executable, '-B', str(HERE / 'frozen/regtest-native-ab.py'), '--common', str(HERE / 'frozen/en8-regtest-presync.py'),
            '--resources', str(HERE / 'frozen/resource_metrics.py'), '--sender', str(sender), '--receiver', str(receiver),
            '--fixture', str(work / 'regtest-100000.dat'), '--fixture-info', str(HERE / 'fixture/fixture-info.json'),
            '--work-dir', str(work / CASE_ID), '--platform', 'macos', '--arch', 'x86_64', '--trials', '1', '--trial-seconds', '300',
            '--archive-sha256', profile['archive_sha256'], '--runtime-label', 'diagnostic-only-L-GUI-CPU-v22', '--runtime-source', SOURCE,
            '--runtime-tree', TREE, '--sender-runtime-source', SENDER_SOURCE, '--sender-sha256', baseline['cli']['sha256'],
            '--receiver-sha256', profile['sha256'], '--profiler', str(HERE / 'profile-owned-L-5s.py'), '--gui', '--gui-arg=-choosedatadir=0']
    result = {'diagnostic_only': True, 'scored': False, 'performance_acceptance': False, 'model_or_index_computed': False,
              'source': SOURCE, 'tree': TREE, 'case_id': CASE_ID, 'expected_case_count': 1, 'status': 'running', 'argv': argv}
    try:
        with (work / 'logs/diagnostic-case.log').open('xb') as stream:
            completed = subprocess.run(argv, env=env, stdout=stream, stderr=subprocess.STDOUT)
        record = json.loads((work / CASE_ID / 'result.json').read_text())
        raw = single_profile_case(record)
        result['case'] = {'name': CASE_ID, 'interface': 'gui', 'arm': 'DIAGNOSTIC_L_GUI_CPU_V22', 'pair': None, 'schedule_index': None,
                          'diagnostic_only': True, 'profiled': True, 'scored': False, 'runtime_source': SOURCE, 'runtime_tree': TREE,
                          **compact(raw), 'profile': raw.get('profile')}
        require(raw.get('profile', {}).get('status') == 'passed' and raw['profile'].get('CPU_schema_status') == 'private-unreviewed-no-CPU-percentage-claim', 'Private CPU collection did not complete')
        require(clean(raw), 'Owned receiver/sender cleanup proof is incomplete')
        require(completed.returncode == 0 and record['status'] == raw['status'] == 'passed' and
                raw['two_header_passes_verified'] is True, 'Normal diagnostic correctness failed')
        require(raw['profile']['status'] == 'passed' and raw['profile']['seconds'] == 5 and raw['profile']['tool'] == 'xctrace Time Profiler',
                'Owned fixed profiler tool proof failed')
        require(raw['profile']['target_pid'] == raw['cleanup']['receiver']['pid'], 'Trace used a different process')
        require(digest(sender) == baseline['cli']['sha256'] and digest(receiver) == profile['sha256'], 'Executable changed during profile')
        require(digest(Path(json.loads((work / 'shipping-identities.json').read_text())['gui']['path'])) == proof['shipping_gui_sha256'],
                'Exact shipping GUI bytes changed')
        result['status'] = 'diagnostic-correctness-and-private-CPU-profile-captured-not-performance-acceptance'
    except Exception as exc:
        result.update(status='failed', error=type(exc).__name__ + ': ' + str(exc))
        raise
    finally:
        write(work / 'diagnostic-result.json', result)

def event(kind, value):
    text = json.dumps(value, separators=(',', ':'))
    require(len(text.encode()) < 60000, 'Diagnostic frame exceeds bounded log transport')
    print('INTEL_L_GUI_CPU_DIAGNOSTIC_V22_' + kind + '_JSON=' + text, flush=True)

def emit(work):
    try:
        cipher = seal_payload(work)
        data = cipher.read_bytes()
        chunks = [data[i:i+16000] for i in range(0, len(data), 16000)]
        event('ENVELOPE', {'schema': 1, 'protocol': 'CMS-DER-RSAOAEP-SHA256-MGF1SHA256-AES256CBC',
              'source': SOURCE, 'tree': TREE, 'workflow_sha': os.environ.get('GITHUB_SHA'), 'run_id': int(os.environ.get('GITHUB_RUN_ID', '0')), 'run_attempt': int(os.environ.get('GITHUB_RUN_ATTEMPT', '0')),
              'recipient_sha256': RECIPIENT_SHA, 'bytes': len(data), 'sha256': digest(cipher),
              'cap_bytes': RAW_CAP, 'chunks': len(chunks), 'diagnostic_only': True,
              'plaintext_published': False, 'model_or_index_computed': False})
        for index, chunk in enumerate(chunks):
            event('CIPHER_CHUNK', {'index': index, 'count': len(chunks), 'bytes': len(chunk), 'sha256': hashlib.sha256(chunk).hexdigest(), 'data_base64': base64.b64encode(chunk).decode('ascii')})
        event('END', {'status': 'encrypted-diagnostic-ready', 'source': SOURCE, 'tree': TREE,
              'workflow_sha': os.environ.get('GITHUB_SHA'), 'run_id': int(os.environ.get('GITHUB_RUN_ID', '0')), 'run_attempt': int(os.environ.get('GITHUB_RUN_ATTEMPT', '0')), 'recipient_sha256': RECIPIENT_SHA,
              'cipher_sha256': digest(cipher), 'cipher_bytes': len(data), 'plaintext_published': False,
              'scored_cases': 0, 'calibration_runs': 0, 'model_or_index_computed': False})
    except BaseException:
        event('END', {'status': 'PRIVATE_TRANSPORT_FAILED', 'source': SOURCE, 'tree': TREE,
              'workflow_sha': os.environ.get('GITHUB_SHA'), 'run_id': int(os.environ.get('GITHUB_RUN_ID', '0')), 'run_attempt': int(os.environ.get('GITHUB_RUN_ATTEMPT', '0')), 'recipient_sha256': RECIPIENT_SHA,
              'plaintext_published': False, 'scored_cases': 0, 'calibration_runs': 0, 'model_or_index_computed': False})
        raise SystemExit(1)



if __name__ == '__main__':
    action, work = sys.argv[1], Path(sys.argv[2])
    work_admitted = False
    try:
        admit_private_work(work, create=action == 'emit')
        work_admitted = True
        if action == 'host': host(work)
        elif action == 'prepare-profile': prepare_profile(work)
        elif action == 'run': run(work)
        elif action == 'emit': emit(work)
        else: raise ValueError('Unknown action')
    except BaseException:
        if action != 'emit':
            if work_admitted:
                try: write(work / (action + '-failure.json'), {'error_private': traceback.format_exc()})
                except BaseException: pass
            print('L22_STAGE_FAILED_NO_PUBLIC_ERROR_DETAILS')
        elif not work_admitted:
            event('END', {'status': 'PRIVATE_TRANSPORT_FAILED', 'source': SOURCE, 'tree': TREE,
                  'workflow_sha': os.environ.get('GITHUB_SHA'), 'run_id': int(os.environ.get('GITHUB_RUN_ID', '0')),
                  'run_attempt': int(os.environ.get('GITHUB_RUN_ATTEMPT', '0')), 'recipient_sha256': RECIPIENT_SHA,
                  'plaintext_published': False, 'scored_cases': 0, 'calibration_runs': 0, 'model_or_index_computed': False})
        raise SystemExit(1)
