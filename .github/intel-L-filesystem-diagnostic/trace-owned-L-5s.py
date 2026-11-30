"""One fixed fs_usage filesys window on the normal adapter's owned GUI child."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import selectors
import subprocess
import threading
import time

spec = importlib.util.spec_from_file_location('diagnostic_macos_resources', Path(__file__).parent / 'frozen/resource_macos.py')
resources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resources)
TRACE_CAP = 8 * 1024 * 1024
STDERR_CAP = 64 * 1024

def require(value, reason):
    if not value:
        raise RuntimeError(reason)

def command_for(pid, sender_pid):
    require(type(pid) is int and pid > 1 and type(sender_pid) is int and sender_pid > 1 and pid != sender_pid,
            'Only a positive, independent owned receiver PID is admitted')
    return ['/usr/bin/sudo', '-n', '/usr/bin/fs_usage', '-w', '-f', 'filesys', '-t', '5', str(pid)]

def event_line_count(data):
    return len(re.findall(rb'(?m)^\d{2}:\d{2}:\d{2}\.\d+\s+\S+', data))

class BoundedSink:
    def __init__(self, path, cap):
        self.path, self.cap = Path(path), cap
        self.file = self.path.open('xb')
        self.observed_bytes = self.captured_bytes = 0
        self.observed_hash = hashlib.sha256()
    def accept(self, data):
        self.observed_hash.update(data)
        self.observed_bytes += len(data)
        part = data[:max(0, self.cap - self.captured_bytes)]
        self.file.write(part)
        self.captured_bytes += len(part)
    def close(self):
        self.file.close()
    def receipt(self):
        return {'path': str(self.path), 'bytes': self.path.stat().st_size,
                'sha256': hashlib.sha256(self.path.read_bytes()).hexdigest(), 'cap_bytes': self.cap,
                'observed_bytes': self.observed_bytes, 'observed_sha256': self.observed_hash.hexdigest(),
                'truncated': self.observed_bytes > self.captured_bytes}

class Profile:
    def __init__(self, directory, sender_proc):
        require(platform.system() == 'Darwin' and platform.machine() == 'x86_64', 'Native Intel macOS required')
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700)
        self.sender_pid = sender_proc.pid
        self.receiver = self.child = self.worker = None
        self.output = self.directory / 'receiver-filesystem.txt'
        self.stderr = self.directory / 'fs-usage-stderr.txt'
        self.identities = []
        self.resource_endpoints = []
        self.command = None
        self.finished = False
        self.started = self.hook_utc_ns = self.trace_launch_utc_ns = None
        self.capture = {}
        self.errors = []
        self.monitor_checks = 0
        self.stop_requests = []

    def identity(self, phase, record=True):
        require(self.receiver is not None and self.receiver.poll() is None, 'Owned receiver is no longer alive')
        require(self.receiver.pid != self.sender_pid, 'Never trace the independent sender')
        value = resources.sample(self.receiver.pid)
        birth = value['process_start_abstime']
        require(value['pid'] == self.receiver.pid and type(birth) is int and birth > 0, 'Missing native PID birth identity')
        if self.identities:
            require(birth == self.identities[0]['process_start_abstime'], 'Owned receiver PID was reused')
        result = {'phase': phase, 'pid': self.receiver.pid, 'process_start_abstime': birth,
                  'sampled_monotonic_ns': value['sampled_monotonic_ns'], 'source': value['source']}
        if record:
            self.identities.append(result)
            if phase != 'attached-owned-child':
                self.resource_endpoints.append({'phase': phase, 'sample': value})
        return result

    def attach(self, receiver_proc):
        self.receiver = receiver_proc
        self.identity('attached-owned-child')

    def stop_owned_tracer(self, reason):
        if self.child is None or self.child.poll() is not None or self.stop_requests:
            return
        # fs_usage is privileged; terminate only the exact child we created. No process-name/global kill.
        argv = ['/usr/bin/sudo', '-n', '/bin/kill', '-TERM', str(self.child.pid)]
        require(type(self.child.pid) is int and self.child.pid > 1 and
                self.child.pid not in (self.sender_pid, self.receiver.pid), 'Invalid tracer child PID')
        record = {'reason': reason, 'argv': argv, 'target_owned_child_pid': self.child.pid}
        self.stop_requests.append(record)
        try:
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=2)
            record['exit_code'] = done.returncode
        except Exception as exc:
            record['error'] = type(exc).__name__ + ': ' + str(exc)
        # Failure never triggers a privilege/configuration alternative; fs_usage still has its fixed -t 5 bound.

    def collect(self):
        sinks = {}
        selector = selectors.DefaultSelector()
        deadline = time.monotonic() + 12
        next_identity = 0
        try:
            sinks = {'trace': BoundedSink(self.output, TRACE_CAP), 'stderr': BoundedSink(self.stderr, STDERR_CAP)}
            for name, stream in (('trace', self.child.stdout), ('stderr', self.child.stderr)):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, name)
            while selector.get_map():
                now = time.monotonic()
                if now >= next_identity and self.child.poll() is None:
                    try:
                        self.identity('capture-monitor', record=False)
                        self.monitor_checks += 1
                    except Exception as exc:
                        self.errors.append(type(exc).__name__ + ': ' + str(exc))
                        self.stop_owned_tracer('receiver-exited-or-birth-changed')
                    next_identity = now + 0.1
                if now > deadline:
                    self.errors.append('Owned tracer exceeded its 12-second collection guard')
                    self.stop_owned_tracer('collection-timeout')
                    break
                for key, _ in selector.select(timeout=0.05):
                    try:
                        data = os.read(key.fileobj.fileno(), 65536)
                    except BlockingIOError:
                        continue
                    if not data:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    sink = sinks[key.data]
                    sink.accept(data)
                    if sink.observed_bytes > sink.cap:
                        message = key.data + ' output exceeded its fixed capture cap'
                        if message not in self.errors:
                            self.errors.append(message)
                        self.stop_owned_tracer('fixed-output-cap')
            self.child.wait(timeout=2)
        except Exception as exc:
            self.errors.append(type(exc).__name__ + ': ' + str(exc))
            self.stop_owned_tracer('capture-exception')
        finally:
            selector.close()
            for stream in (self.child.stdout, self.child.stderr):
                if not stream.closed:
                    stream.close()
            for name, sink in sinks.items():
                sink.close()
                self.capture[name] = sink.receipt()
            self.capture['finished_utc_ns'] = time.time_ns()

    def body_started(self):
        require(self.child is None and self.hook_utc_ns is None, 'Only one filesystem window is permitted')
        self.hook_utc_ns = time.time_ns()
        self.identity('full-headers-before-tracer')
        require(Path('/usr/bin/fs_usage').is_file() and Path('/usr/bin/sudo').is_file(), 'Required fixed native tools unavailable')
        self.command = command_for(self.receiver.pid, self.sender_pid)
        self.started = time.monotonic()
        self.trace_launch_utc_ns = time.time_ns()
        self.child = subprocess.Popen(self.command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, bufsize=0)
        self.worker = threading.Thread(target=self.collect, name='owned-fs-usage-capture', daemon=True)
        self.worker.start()

    def finish(self, timeout=30):
        require(not self.finished, 'Only one filesystem finish is permitted')
        self.finished = True
        receipt = {'diagnostic_only': True, 'scored': False, 'tool': '/usr/bin/fs_usage', 'seconds': 5,
                   'scope': 'Only exact numeric owned receiver PID; filesys events, not network/keyboard tracing',
                   'start_phase': 'first_full_headers', 'target_pid': self.receiver.pid if self.receiver else None,
                   'trace_path': str(self.output), 'stderr_path': str(self.stderr),
                   'hook_utc_ns': self.hook_utc_ns, 'trace_launch_utc_ns': self.trace_launch_utc_ns,
                   'identity_checks': self.identities, 'argv': self.command, 'trace_cap_bytes': TRACE_CAP,
                   'stderr_cap_bytes': STDERR_CAP, 'task_info_helper': 'not used; no guessed ABI/new compiler',
                   'monitor_checks': self.monitor_checks, 'stop_requests': self.stop_requests}
        try:
            require(self.worker is not None, 'Validated full-header hook was never reached')
            self.worker.join(timeout=min(timeout, 16))
            require(not self.worker.is_alive(), 'Owned filesystem capture did not finish; no retry')
            receipt['tracer_exit_code'] = self.child.poll()
            self.identity('tracer-finished-before-receiver-stop')
            require(not self.errors and self.child.returncode == 0,
                    'fs_usage failed or capture incomplete; permission/SIP failures are preserved without escalation')
            require(self.capture.get('trace', {}).get('bytes', 0) > 0 and self.monitor_checks > 0,
                    'No filesystem events or birth monitor proof')
            receipt['filesystem_event_lines'] = event_line_count(self.output.read_bytes())
            require(receipt['filesystem_event_lines'] > 0, 'No timestamped filesystem event rows; diagnostics are not events')
            require(all(not self.capture[k]['truncated'] for k in ('trace', 'stderr')), 'Capture cap reached')
            receipt['status'] = 'passed'
        except Exception as exc:
            receipt.update(status='failed', error=type(exc).__name__ + ': ' + str(exc))
        finally:
            receipt.update(capture=self.capture, errors=list(self.errors), identity_checks=list(self.identities),
                           monitor_checks=self.monitor_checks, stop_requests=list(self.stop_requests),
                           resource_endpoints=self.resource_endpoints, finished_utc_ns=time.time_ns(),
                           collection_seconds=time.monotonic() - self.started if self.started else None)
            (self.directory / 'filesystem-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        return receipt

def prepare(directory, sender_proc):
    return Profile(directory, sender_proc)
