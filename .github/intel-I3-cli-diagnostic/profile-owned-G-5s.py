"""Existing normal-adapter profiler hook, fixed five-second whole owned receiver sample."""
import importlib.util
import json
from pathlib import Path
import platform
import re
import subprocess
import time

spec = importlib.util.spec_from_file_location('diagnostic_macos_resources', Path(__file__).parent / 'frozen/resource_macos.py')
resources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resources)

def require(value, reason):
    if not value:
        raise RuntimeError(reason)

class Profile:
    def __init__(self, directory, sender_proc):
        require(platform.system() == 'Darwin' and platform.machine() == 'x86_64', 'Native Intel macOS required')
        self.directory = Path(directory)
        self.directory.mkdir()
        self.sender_pid = sender_proc.pid
        self.receiver = self.child = self.console = None
        self.output = self.directory / 'receiver-sample.txt'
        self.identities = []
        self.started = self.hook_utc_ns = self.sample_launch_utc_ns = None
        self.finished = False
        self.command = None

    def identity(self, phase):
        require(self.receiver is not None and self.receiver.poll() is None, 'Owned receiver is no longer alive')
        require(self.receiver.pid != self.sender_pid, 'Never sample the independent sender')
        value = resources.sample(self.receiver.pid)
        birth = value['process_start_abstime']
        require(value['pid'] == self.receiver.pid and isinstance(birth, int) and birth > 0, 'Missing native PID birth identity')
        if self.identities:
            require(birth == self.identities[0]['process_start_abstime'], 'Owned receiver PID was reused')
        result = {'phase': phase, 'pid': self.receiver.pid, 'process_start_abstime': birth,
                  'sampled_monotonic_ns': value['sampled_monotonic_ns'], 'source': value['source']}
        self.identities.append(result)
        return result

    def attach(self, receiver_proc):
        self.receiver = receiver_proc
        self.identity('attached-owned-child')

    def body_started(self):
        if self.child is not None:
            return
        self.hook_utc_ns = time.time_ns()
        self.identity('full-headers-before-sampler')
        self.console = (self.directory / 'sample-console.log').open('wb')
        self.started = time.monotonic()
        self.sample_launch_utc_ns = time.time_ns()
        self.command = ['/usr/bin/sample', str(self.receiver.pid), '5', '1', '-file', str(self.output)]
        self.child = subprocess.Popen(self.command, stdout=self.console, stderr=subprocess.STDOUT)

    def finish(self, timeout=30):
        require(not self.finished, 'Only one sampler finish is permitted')
        self.finished = True
        receipt = {'diagnostic_only': True, 'scored': False, 'tool': '/usr/bin/sample', 'seconds': 5, 'interval_ms': 1,
                   'scope': 'Whole owned receiver PID, all threads; no sender or unrelated process',
                   'start_phase': 'first_full_headers', 'target_pid': self.receiver.pid if self.receiver else None,
                   'stack_path': str(self.output), 'hook_utc_ns': self.hook_utc_ns, 'sample_launch_utc_ns': self.sample_launch_utc_ns,
                   'identity_checks': self.identities, 'argv': self.command}
        try:
            require(self.child is not None, 'Full-header sampling hook was never reached')
            try:
                code = self.child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.child.terminate()
                try:
                    self.child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait(timeout=5)
                raise RuntimeError('Owned sampler timed out; no retry')
            receipt['sampler_exit_code'] = code
            self.identity('sampler-finished-before-receiver-stop')
            require(code == 0 and self.output.is_file() and self.output.stat().st_size > 0, 'Owned sample output failed')
            text = self.output.read_text(errors='strict')
            require(re.search(r'(?m)^\s*Process:\s+.*\[' + str(self.receiver.pid) + r'\]\s*$', text), 'Sample names a different PID')
            require('Call graph:' in text and 'Binary Images:' in text, 'Incomplete native sample')
            roles = {name: bool(re.search(r'(?m)^.*Thread_[^\n]*\b' + re.escape(name) + r'\b', text))
                     for name in ('b-msghand', 'b-scheduler', 'b-net')}
            require(all(roles.values()), 'Whole-receiver sample omitted an expected node thread')
            receipt.update(status='passed', sampler_exit_code=code, sample_bytes=self.output.stat().st_size,
                           collection_seconds=time.monotonic() - self.started, finished_utc_ns=time.time_ns(),
                           required_thread_roles=roles, interpretation='Diagnostic stacks only; no performance acceptance or index')
        except Exception as exc:
            receipt.update(status='failed', error=type(exc).__name__ + ': ' + str(exc), finished_utc_ns=time.time_ns())
        finally:
            if self.console is not None:
                self.console.close()
        (self.directory / 'sample-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        return receipt

def prepare(directory, sender_proc):
    return Profile(directory, sender_proc)
