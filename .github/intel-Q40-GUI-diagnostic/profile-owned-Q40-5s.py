"""One bounded all-thread sample of the exact owned shipping receiver; diagnostic only."""
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import threading
import time

HERE = Path(__file__).resolve().parent
SAMPLE_CAP = 2 * 1024 * 1024
EXPECTED_UUID = '4c4c444355553144a15cc9f82d5798b7'
PRIVATE_RUNTIME_SHA = 'e2ead1f22e942cd2ff76d047fb6073f9acba3a18012c52a578a67035edf6f39f'

def require(value, reason):
    if not value:
        raise RuntimeError(reason)

def load(path, name):
    require(path.is_file() and not path.is_symlink(), 'Qualified local module required')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

require(hashlib.sha256((HERE / 'private_runtime.py').read_bytes()).hexdigest() == PRIVATE_RUNTIME_SHA,
        'Qualified private command differs')
private = load(HERE / 'private_runtime.py', 'Q40_private_runtime')
resources = load(HERE / 'frozen/resource_macos.py', 'Q40_owned_macos_resources')

def validate_sample(text, pid):
    require(len(text.encode()) <= SAMPLE_CAP, 'Sample text cap exceeded')
    require(re.search(r'(?m)^\s*Process:\s+.*\[' + str(pid) + r'\]\s*$', text), 'Sample names another PID')
    require('Call graph:' in text and 'Binary Images:' in text, 'Incomplete all-thread sample')
    images = text.split('Binary Images:', 1)[1]
    matching = [line for line in images.splitlines()
                if EXPECTED_UUID in line.replace('-', '').lower() and 'Sugarchain-Qt' in line]
    require(len(matching) == 1, 'Sample image UUID differs or is ambiguous')
    address = re.match(r'^\s*(0x[0-9a-fA-F]+)\s+-\s+(0x[0-9a-fA-F]+)\b', matching[0])
    require(address is not None, 'Missing actual main-image load range')
    roles = {name: bool(re.search(r'(?m)^.*Thread_[^\n]*\b' + re.escape(name) + r'\b', text))
             for name in ('b-msghand', 'b-scheduler', 'b-net')}
    require(all(roles.values()), 'Missing expected persistent node thread')
    return {'uuid': EXPECTED_UUID, 'load_address': int(address[1], 16), 'load_end': int(address[2], 16),
            'required_thread_roles': roles,
            'validation_worker_identification': 'Matched stack/address/TID only; no b-validation OS name assumed',
            'native_time_headers': [line for line in text.splitlines()
                                    if re.match(r'^\s*(Date/Time|Launch Time|Analysis Tool|OS Version):', line)]}

class Profile:
    def __init__(self, directory, sender_proc):
        require(platform.system() == 'Darwin' and platform.machine() == 'x86_64', 'Native Intel macOS required')
        self.directory = Path(directory)
        require(not os.path.lexists(self.directory), 'Fresh profile directory required')
        self.directory.mkdir(mode=0o700)
        (self.directory / 'tmp').mkdir(mode=0o700)
        self.sender_pid = sender_proc.pid
        self.receiver = self.worker = None
        self.identities = []
        self.finished = False
        self.receipt = {'diagnostic_only': True, 'scored': False, 'performance_acceptance': False,
                        'model_or_index_computed': False, 'tool': '/usr/bin/sample', 'seconds': 5, 'interval_ms': 1,
                        'scope': 'Whole owned receiver PID/all threads; no unrelated PID',
                        'start_phase': 'first_full_headers', 'overlap_status': 'UNREVIEWED_PRIVATE_CLOCK_EVIDENCE',
                        'interpretation': 'Stack frequencies include waiting threads and are not CPU shares',
                        'command_deadline_seconds': 30, 'cleanup_grace_seconds': 10}

    def identity(self, phase):
        require(self.receiver is not None and self.receiver.poll() is None, 'Owned receiver exited')
        require(self.receiver.pid != self.sender_pid, 'Never sample the sender')
        value = resources.sample(self.receiver.pid)
        birth = value['process_start_abstime']
        require(value['pid'] == self.receiver.pid and type(birth) is int and birth > 0, 'Missing owned PID birth')
        require(not self.identities or birth == self.identities[0]['process_start_abstime'], 'Owned PID reused')
        result = {'phase': phase, 'pid': self.receiver.pid, 'process_start_abstime': birth,
                  'utc_ns': time.time_ns(), 'monotonic_ns': time.monotonic_ns(),
                  'sampled_monotonic_ns': value['sampled_monotonic_ns'], 'source': value['source']}
        self.identities.append(result)
        return result

    def attach(self, receiver_proc):
        self.receiver = receiver_proc
        self.identity('attached-owned-child')

    def body_started(self):
        require(self.worker is None, 'Only one full-header sampler launch')
        self.identity('validated-full-headers-before-sampler')
        self.receipt.update(hook_utc_ns=time.time_ns(), hook_monotonic_ns=time.monotonic_ns(),
                            target_pid=self.receiver.pid)
        self.deadline = time.monotonic() + 30
        self.worker = threading.Thread(target=self.capture, name='Q40-owned-sampler')
        self.worker.start()

    def capture(self):
        native = self.directory / 'receiver-sample.native.txt'
        output = self.directory / 'receiver-sample.txt'
        try:
            self.identity('owned-child-before-native-command')
            remaining = self.deadline - time.monotonic()
            require(remaining > 0, 'Sampler launch missed its fixed deadline')
            argv = ['/usr/bin/sample', str(self.receiver.pid), '5', '1', '-file', str(native)]
            self.receipt.update(sample_request_utc_ns=time.time_ns(), sample_request_monotonic_ns=time.monotonic_ns(),
                                argv=argv)
            self.receipt['command'] = private.private_command(argv, self.directory, 'sample',
                file_limit=SAMPLE_CAP, controlled_output=native, timeout=min(30, remaining))
            self.receipt['capture_command_succeeded'] = True
        except BaseException as exc:
            self.receipt.update(capture_command_succeeded=False, error_private=type(exc).__name__ + ': ' + str(exc))
        finally:
            self.receipt.update(command_finished_utc_ns=time.time_ns(), command_finished_monotonic_ns=time.monotonic_ns())
            if native.exists():
                info = native.lstat()
                if stat.S_ISREG(info.st_mode) and not native.is_symlink() and info.st_nlink == 1 and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0:
                    with native.open('rb') as stream:
                        data = stream.read(SAMPLE_CAP + 1)
                    clipped = data[:SAMPLE_CAP]
                    with output.open('xb') as stream:
                        stream.write(clipped)
                    self.receipt.update(native_sample_bytes=info.st_size, sample_bytes=len(clipped),
                                        sample_truncated=info.st_size > SAMPLE_CAP,
                                        sample_sha256=hashlib.sha256(clipped).hexdigest(), stack_path=str(output))

    def finish(self, timeout=30):
        require(not self.finished, 'Only one sampler finish')
        self.finished = True
        try:
            require(self.worker is not None, 'Validated full-header hook was never reached')
            self.worker.join(timeout=max(0, self.deadline - time.monotonic()) + 10)
            require(not self.worker.is_alive(), 'Owned sampler cleanup did not finish within fixed budget')
            self.identity('sampler-finished-before-receiver-stop')
            require(self.receipt.get('capture_command_succeeded') is True, 'Owned sampler failed; no retry')
            require(self.receipt.get('sample_truncated') is False and self.receipt.get('sample_bytes', 0) > 0,
                    'Complete bounded sample unavailable')
            self.receipt.update(validate_sample((self.directory / 'receiver-sample.txt').read_text(), self.receiver.pid))
            self.receipt['status'] = 'passed'
        except BaseException as exc:
            self.receipt.update(status='failed', error_private=type(exc).__name__ + ': ' + str(exc))
        finally:
            self.receipt.update(identity_checks=self.identities, finished_utc_ns=time.time_ns(),
                                finished_monotonic_ns=time.monotonic_ns())
            (self.directory / 'sample-receipt.json').write_text(json.dumps(self.receipt, indent=2) + '\n')
        return self.receipt

def prepare(directory, sender_proc):
    return Profile(directory, sender_proc)
