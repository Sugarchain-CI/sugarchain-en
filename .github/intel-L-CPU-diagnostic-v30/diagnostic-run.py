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
CASE_ID = 'diagnostic-L-GUI-CPU-v30-fullheaders-5s'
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
    expected = parent / 'intel-L-CPU-diagnostic-v30'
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

def private_command(argv, work, name, file_limit=65536, *, controlled_output=None, timeout=60, isolated=None):
    import selectors, signal, stat, sys, time
    work = Path(work)
    out, err = work / (name + '.stdout'), work / (name + '.stderr')
    require(not os.path.lexists(out) and not os.path.lexists(err), 'Preserve private command output')
    require(type(file_limit) is int and 0 < file_limit <= 16 * 1024 * 1024, 'Invalid controlled file cap')
    require(isinstance(timeout, (int, float)) and 0 < timeout <= 60, 'Invalid private command deadline')
    artifact = Path(controlled_output) if controlled_output is not None else None
    if artifact is not None:
        require(artifact.parent.resolve() == work.resolve() and not os.path.lexists(artifact), 'Fresh controlled output in private work required')
    def check_artifact():
        if artifact is not None and os.path.lexists(artifact):
            info = artifact.lstat()
            require(stat.S_ISREG(info.st_mode) and not artifact.is_symlink() and info.st_nlink == 1 and info.st_size <= file_limit,
                    'Controlled private output exceeded its file/type cap')
    # Keep the new session leader alive until group cleanup. Its unreaped PID
    # pins the PGID even when the actual tool exits before descendants do.
    supervisor = """import os,subprocess,sys,traceback
fd=int(sys.argv[1])
try:
    command=subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL,close_fds=True)
    code=command.wait()
except BaseException:
    traceback.print_exc()
    code=127
os.write(fd,(str(code)+'\\n').encode('ascii'))
os.close(fd)
sys.stdin.buffer.read(1)
"""
    stopped = False
    cleanup_attempted = False
    def zombie_only_owned_group(child):
        # The caller has not polled/waited/reaped this private session leader.
        # A failed signal is tolerated only with complete independent evidence.
        import re
        if sys.platform != 'darwin' or child.returncode is not None:
            return False
        probe = None
        probe_selector = None
        data = bytearray()
        try:
            probe = subprocess.Popen(['/bin/ps', '-A', '-o', 'pid=,pgid=,uid=,stat='],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, env=runtime_environment(work, isolated))
            probe_selector = selectors.DefaultSelector()
            probe_selector.register(probe.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + 3
            while probe_selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                for key, _ in probe_selector.select(remaining):
                    chunk = os.read(key.fd, min(4096, 65537 - len(data)))
                    if not chunk:
                        probe_selector.unregister(key.fileobj)
                        continue
                    data.extend(chunk)
                    if len(data) > 65536:
                        return False
            if probe.wait(timeout=max(.001, deadline - time.monotonic())) != 0:
                return False
            if not data.endswith(b'\n'):
                return False
            members = {}
            for line in data.splitlines():
                fields = line.split()
                if len(fields) != 4 or not all(x.isdigit() for x in fields[:3]) or re.fullmatch(rb'[A-Za-z+<>0-9?_-]{1,16}', fields[3]) is None:
                    return False
                pid, pgid, uid = map(int, fields[:3])
                if pgid != child.pid:
                    continue
                if pid in members or uid != os.getuid() or not fields[3].startswith(b'Z'):
                    return False
                members[pid] = fields[3]
            return child.pid in members and child.returncode is None
        except BaseException:
            return False
        finally:
            if probe_selector is not None:
                try:
                    probe_selector.close()
                except BaseException:
                    pass
            if probe is not None:
                if probe.poll() is None:
                    try:
                        probe.kill()
                        probe.wait(timeout=1)
                    except BaseException:
                        pass
                try:
                    probe.stdout.close()
                except BaseException:
                    pass
    def stop_owned_group(child):
        nonlocal stopped, cleanup_attempted
        if cleanup_attempted:
            return
        cleanup_attempted = True
        # Never poll/wait/reap this session leader before BOTH signals.
        # A zombie leader still reserves its PID, preventing PGID reuse.
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            if exc.errno != 1 or not zombie_only_owned_group(child):
                raise
        time.sleep(0.1)
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            if exc.errno != 1 or not zombie_only_owned_group(child):
                raise
        child.wait(timeout=2)
        stopped = True
    with out.open('xb') as stdout, err.open('xb') as stderr:
        status_read, status_write = os.pipe()
        try:
            child = subprocess.Popen([sys.executable, '-B', '-c', supervisor, str(status_write), *argv],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=runtime_environment(work, isolated), pass_fds=(status_write,), bufsize=0, start_new_session=True)
        except BaseException:
            os.close(status_read)
            raise
        finally:
            os.close(status_write)
        counts = {'stdout': 0, 'stderr': 0}; streams = {'stdout': stdout, 'stderr': stderr}
        deadline = time.monotonic() + timeout
        selector = selectors.DefaultSelector(); status_data = b''; code = None
        try:
            for label, pipe in (('stdout', child.stdout), ('stderr', child.stderr), ('status', status_read)):
                fd = pipe if isinstance(pipe, int) else pipe.fileno()
                os.set_blocking(fd, False); selector.register(pipe, selectors.EVENT_READ, label)
            while selector.get_map():
                require(time.monotonic() <= deadline, 'Private command timeout')
                check_artifact()
                for key, mask in selector.select(timeout=0.05):
                    fd = key.fileobj if isinstance(key.fileobj, int) else key.fileobj.fileno()
                    try:
                        data = os.read(fd, 65536)
                    except BlockingIOError:
                        continue
                    if not data:
                        selector.unregister(key.fileobj)
                        if key.data == 'status':
                            require(code is not None, 'Private command status missing')
                        continue
                    if key.data == 'status':
                        require(code is None and len(status_data) + len(data) <= 32, 'Invalid private command status')
                        status_data += data
                        if status_data.endswith(b'\n'):
                            code = int(status_data[:-1])
                            require(str(code).encode('ascii') + b'\n' == status_data, 'Invalid private command status')
                            stop_owned_group(child)
                    else:
                        previous = counts[key.data]; counts[key.data] += len(data)
                        streams[key.data].write(data[:max(0, 65536 - previous)])
                        require(counts[key.data] <= 65536, 'Private command console cap exceeded')
            require(code is not None, 'Private command status missing')
            check_artifact()
            require(code == 0, 'Private native capability/encryption command failed')
        except BaseException:
            stop_owned_group(child)
            raise
        finally:
            if not stopped:
                stop_owned_group(child)
            selector.close(); os.close(status_read)
            child.stdin.close(); child.stdout.close(); child.stderr.close()
    return {'argv': argv, 'exit_code': code, 'stdout_sha256': digest(out), 'stderr_sha256': digest(err)}

def transport_preflight(work):
    require(digest(HERE / 'transport-recipient.pem') == RECIPIENT_SHA, 'Recipient certificate differs')
    probe = work / 'cms-nonsecret-probe.txt'
    probe.write_bytes(b'L30 fixed nonsecret transport capability probe\n')
    proof = private_command(cms_command(probe, work / 'cms-probe.der'), work, 'cms-probe', controlled_output=work / 'cms-probe.der')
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
                 'host-failure.json', 'prepare-profile-failure.json', 'run-failure.json', 'device-discovery-warmup.json']:
        add(work / name, 'metadata/' + name)
    add(work / CASE_ID / 'result.json', 'metadata/case-result.json')
    for path in sorted((work / 'logs').glob('*.log')): add(path, 'logs/' + path.name)
    for name in ['cms-probe', 'xcode-version', 'xctrace-record-help', 'xctrace-export-help', 'xctrace-list-help', 'xctrace-devices-warmup']:
        for ext in ['stdout', 'stderr']: add(work / (name + '.' + ext), 'capabilities/' + name + '.' + ext)
    profile = work / CASE_ID / 'profile' / 'profile-evidence'
    for name in ['record.stdout', 'record.stderr', 'toc.stdout', 'toc.stderr', 'time-profile.stdout',
                 'time-profile.stderr', 'time-profiler-receipt.json']:
        add(profile / name, 'profile/' + name)
    for name, cap in [('recorder-8s-sample.txt', 2*1024*1024), ('recorder-sample.stdout', 16384), ('recorder-sample.stderr', 16384)]:
        observed = profile / name
        if observed.exists(): require(observed.stat().st_size <= cap, 'Owned recorder observation export cap exceeded')
        add(observed, 'profile/' + name)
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
    private_command(cms_command(plain, cipher), work, 'cms-seal', file_limit=RAW_CAP, controlled_output=cipher)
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

def admit_list_devices_help(text):
    for line in text.splitlines():
        match = re.match(r'^\s*(?:usage:\s*)?(?:xcrun\s+)?xctrace\s+list\s+(.+?)\s*$', line, re.I)
        if match is None:
            continue
        syntax = match.group(1)
        if re.match(r'^devices(?:\s*$|\s+(?:\[|<|--))', syntax, re.I):
            return
        for group in re.findall(r'\[([^\]\r\n]*)\]|<([^>\r\n]*)>|\{([^}\r\n]*)\}|\(([^)\r\n]*)\)', syntax):
            payload = ''.join(group)
            alternatives = [value.strip().strip("'\"").lower() for value in re.split(r'[|,]', payload)]
            if 'devices' in alternatives and all(re.fullmatch(r'[a-z][a-z0-9_-]*', value) for value in alternatives):
                return
    require(False, 'Actual xctrace help list did not explicitly admit same-line list/devices grammar')


def device_discovery_warmup(work, isolated, expected_env):
    import time
    started = time.monotonic()
    receipt = {'status': 'running', 'query_intent': 'read-only device discovery; may initialize/cache Apple frameworks and services',
               'diagnostic_only': True, 'model_or_index_computed': False, 'commands_attempted': [],
               'same_profiler_environment': False, 'isolated_context_explicit': True}
    try:
        require(runtime_environment(work, isolated) == expected_env, 'Warmup environment differs from actual profiler environment')
        receipt['same_profiler_environment'] = True
        receipt['commands_attempted'].append('help-list')
        begin = time.monotonic()
        private_command(['/usr/bin/xcrun', 'xctrace', 'help', 'list'], work, 'xctrace-list-help', timeout=60, isolated=isolated)
        receipt['help_seconds'] = time.monotonic() - begin
        text = (work / 'xctrace-list-help.stdout').read_text()
        admit_list_devices_help(text)
        receipt['actual_list_devices_admitted'] = True
        receipt['help_stdout_sha256'] = digest(work / 'xctrace-list-help.stdout')
        require(runtime_environment(work, isolated) == expected_env, 'Profiler environment changed before device query')
        receipt['commands_attempted'].append('list-devices')
        begin = time.monotonic()
        private_command(['/usr/bin/xcrun', 'xctrace', 'list', 'devices'], work, 'xctrace-devices-warmup', timeout=60, isolated=isolated)
        receipt['query_seconds'] = time.monotonic() - begin
        receipt['query_stdout_sha256'] = digest(work / 'xctrace-devices-warmup.stdout')
        receipt['status'] = 'passed-query-only-no-recording-start-inferred'
    except Exception as exc:
        receipt.update(status='failed-before-case-no-retry', error=type(exc).__name__ + ': ' + str(exc))
        raise
    finally:
        receipt['elapsed_seconds'] = time.monotonic() - started
        write(work / 'device-discovery-warmup.json', receipt)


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
            '--archive-sha256', profile['archive_sha256'], '--runtime-label', 'diagnostic-only-L-GUI-CPU-v30', '--runtime-source', SOURCE,
            '--runtime-tree', TREE, '--sender-runtime-source', SENDER_SOURCE, '--sender-sha256', baseline['cli']['sha256'],
            '--receiver-sha256', profile['sha256'], '--profiler', str(HERE / 'profile-owned-L-5s.py'), '--gui', '--gui-arg=-choosedatadir=0']
    result = {'diagnostic_only': True, 'scored': False, 'performance_acceptance': False, 'model_or_index_computed': False,
              'source': SOURCE, 'tree': TREE, 'case_id': CASE_ID, 'expected_case_count': 1, 'status': 'running', 'argv': argv}
    try:
        device_discovery_warmup(work, isolated, env)
        with (work / 'logs/diagnostic-case.log').open('xb') as stream:
            completed = subprocess.run(argv, env=env, stdout=stream, stderr=subprocess.STDOUT)
        record = json.loads((work / CASE_ID / 'result.json').read_text())
        raw = single_profile_case(record)
        result['case'] = {'name': CASE_ID, 'interface': 'gui', 'arm': 'DIAGNOSTIC_L_GUI_CPU_V30', 'pair': None, 'schedule_index': None,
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
    print('INTEL_L_GUI_CPU_DIAGNOSTIC_V30_' + kind + '_JSON=' + text, flush=True)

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
            print('L30_STAGE_FAILED_NO_PUBLIC_ERROR_DETAILS')
        elif not work_admitted:
            event('END', {'status': 'PRIVATE_TRANSPORT_FAILED', 'source': SOURCE, 'tree': TREE,
                  'workflow_sha': os.environ.get('GITHUB_SHA'), 'run_id': int(os.environ.get('GITHUB_RUN_ID', '0')),
                  'run_attempt': int(os.environ.get('GITHUB_RUN_ATTEMPT', '0')), 'recipient_sha256': RECIPIENT_SHA,
                  'plaintext_published': False, 'scored_cases': 0, 'calibration_runs': 0, 'model_or_index_computed': False})
        raise SystemExit(1)
