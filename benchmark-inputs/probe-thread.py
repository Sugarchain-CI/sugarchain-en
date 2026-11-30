"""Read user CPU only from the uniquely named thread of a directly owned child."""
import argparse
import ctypes
from ctypes import wintypes as W
import json
import os
import subprocess
import sys
import time


class IdentityUnavailable(RuntimeError):
    pass


class ProcessEntry(ctypes.Structure):
    _fields_ = [('size', W.DWORD), ('usage', W.DWORD), ('pid', W.DWORD),
                ('heap', ctypes.c_size_t), ('module', W.DWORD), ('threads', W.DWORD),
                ('parent', W.DWORD), ('priority', W.LONG), ('flags', W.DWORD),
                ('exe', W.WCHAR * 260)]


class ThreadEntry(ctypes.Structure):
    _fields_ = [('size', W.DWORD), ('usage', W.DWORD), ('tid', W.DWORD),
                ('pid', W.DWORD), ('priority', W.LONG), ('delta', W.LONG), ('flags', W.DWORD)]


def api():
    if sys.platform != 'win32':
        raise IdentityUnavailable('Native Windows is required')
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    declarations = {
        'CreateToolhelp32Snapshot': ([W.DWORD, W.DWORD], W.HANDLE),
        'Process32FirstW': ([W.HANDLE, ctypes.POINTER(ProcessEntry)], W.BOOL),
        'Process32NextW': ([W.HANDLE, ctypes.POINTER(ProcessEntry)], W.BOOL),
        'Thread32First': ([W.HANDLE, ctypes.POINTER(ThreadEntry)], W.BOOL),
        'Thread32Next': ([W.HANDLE, ctypes.POINTER(ThreadEntry)], W.BOOL),
        'OpenProcess': ([W.DWORD, W.BOOL, W.DWORD], W.HANDLE),
        'OpenThread': ([W.DWORD, W.BOOL, W.DWORD], W.HANDLE),
        'GetProcessTimes': ([W.HANDLE] + [ctypes.POINTER(W.FILETIME)] * 4, W.BOOL),
        'GetThreadTimes': ([W.HANDLE] + [ctypes.POINTER(W.FILETIME)] * 4, W.BOOL),
        'GetThreadDescription': ([W.HANDLE, ctypes.POINTER(ctypes.c_void_p)], W.LONG),
        'GetSystemTimeAdjustment': ([ctypes.POINTER(W.DWORD), ctypes.POINTER(W.DWORD), ctypes.POINTER(W.BOOL)], W.BOOL),
        'LocalFree': ([ctypes.c_void_p], ctypes.c_void_p),
        'CloseHandle': ([W.HANDLE], W.BOOL),
    }
    for name, (args, result) in declarations.items():
        try:
            function = getattr(k, name)
        except AttributeError as exc:
            raise IdentityUnavailable('Required thread-description API unavailable') from exc
        function.argtypes, function.restype = args, result
    return k


def snapshot(k, flag, entry_type, first_name, next_name):
    handle = k.CreateToolhelp32Snapshot(flag, 0)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        row = entry_type()
        row.size = ctypes.sizeof(row)
        ok = getattr(k, first_name)(handle, ctypes.byref(row))
        while ok:
            yield entry_type.from_buffer_copy(row)
            row.size = ctypes.sizeof(row)
            ok = getattr(k, next_name)(handle, ctypes.byref(row))
        if ctypes.get_last_error() not in (0, 18):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k.CloseHandle(handle)


def times(k, handle, function):
    values = [W.FILETIME() for _ in range(4)]
    if not getattr(k, function)(handle, *(ctypes.byref(v) for v in values)):
        raise ctypes.WinError(ctypes.get_last_error())
    return [int(v.dwLowDateTime) | (int(v.dwHighDateTime) << 32) for v in values]


def sample(pid):
    """Call inside the actual launcher; refuse existing or unrelated processes."""
    pid = int(pid)
    k = api()
    owners = [p.parent for p in snapshot(k, 2, ProcessEntry, 'Process32FirstW', 'Process32NextW') if p.pid == pid]
    if owners != [os.getpid()]:
        raise IdentityUnavailable('Target is not a direct child of this launcher')
    process = k.OpenProcess(0x1000, False, pid)
    if not process:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        process_times = times(k, process, 'GetProcessTimes')
        birth = process_times[0]
        if process_times[1]:
            raise IdentityUnavailable('Owned process already exited')
        matches = []
        snapshot_started = time.perf_counter_ns()
        rows = [row for row in snapshot(k, 4, ThreadEntry, 'Thread32First', 'Thread32Next') if row.pid == pid]
        snapshot_finished = time.perf_counter_ns()
        unqueried = []
        for row in rows:
            thread = k.OpenThread(0x0800, False, row.tid)
            if not thread:
                unqueried.append(int(row.tid))
                continue
            try:
                description = ctypes.c_void_p()
                code = k.GetThreadDescription(thread, ctypes.byref(description))
                if code < 0:
                    unqueried.append(int(row.tid))
                    continue
                try:
                    name = ctypes.wstring_at(description) if description else ''
                finally:
                    if description:
                        k.LocalFree(description)
                if name == 'b-msghand':
                    query_start = time.perf_counter_ns()
                    created, exited, kernel, user = times(k, thread, 'GetThreadTimes')
                    query_finish = time.perf_counter_ns()
                    if exited:
                        raise IdentityUnavailable('Message-handler thread already exited')
                    matches.append(dict(thread_id=int(row.tid), thread_created_100ns=created,
                                        thread_name=name, thread_user_100ns=user, thread_kernel_100ns=kernel,
                                        counter_query_started_perf_counter_ns=query_start,
                                        counter_query_finished_perf_counter_ns=query_finish,
                                        counter_observed_utc_ns=time.time_ns()))
            finally:
                k.CloseHandle(thread)
        adjustment, increment, disabled = W.DWORD(), W.DWORD(), W.BOOL()
        if not k.GetSystemTimeAdjustment(ctypes.byref(adjustment), ctypes.byref(increment), ctypes.byref(disabled)):
            raise ctypes.WinError(ctypes.get_last_error())
        record = dict(process_id=pid, parent_id=os.getpid(), process_created_100ns=birth,
                      probe_return_perf_counter_ns=time.perf_counter_ns(),
                      counter_unit='100ns', accounting_tick_100ns=int(increment.value),
                      accounting_tick_semantics='System timer increment; conservative accounting allowance, not a claim of CPU counter accuracy',
                      ownership_verified=True, owned_thread_snapshot_complete=True,
                      owned_thread_ids=sorted(int(row.tid) for row in rows), unqueried_thread_ids=unqueried,
                      thread_snapshot_started_perf_counter_ns=snapshot_started,
                      thread_snapshot_finished_perf_counter_ns=snapshot_finished)
        if len(matches) != 1 or unqueried:
            state = 'unknown' if unqueried else ('absent' if not matches else 'nonunique')
            return dict(record, status='unqualified', thread_status=state,
                        named_thread_count=len(matches), reason='Expected exactly one named b-msghand thread')
        return dict(record, status='observed', thread_status='present',
                    observed_perf_counter_ns=matches[0]['counter_query_finished_perf_counter_ns'], **matches[0])
    finally:
        k.CloseHandle(process)


def delta(first, last):
    identity = ('process_id', 'parent_id', 'process_created_100ns', 'thread_id', 'thread_created_100ns', 'thread_name')
    if any(first[k] != last[k] for k in identity):
        raise IdentityUnavailable('PID/TID or process/thread birth identity changed')
    elapsed = (last['observed_perf_counter_ns'] - first['observed_perf_counter_ns']) / 1e9
    user = (last['thread_user_100ns'] - first['thread_user_100ns']) / 1e7
    kernel = (last['thread_kernel_100ns'] - first['thread_kernel_100ns']) / 1e7
    if elapsed <= 0 or min(user, kernel) < 0 or user > elapsed * 1.02 + .02:
        raise IdentityUnavailable('Invalid single-thread CPU interval')
    return dict(status='passed', interval_seconds=elapsed, message_handler_user_seconds=user,
                message_handler_kernel_seconds=kernel, identity={k: first[k] for k in identity},
                correction_scope='USER only; kernel/I/O/scheduler wait are not corrected')


class Observer:
    """Canonical adapter ABI; absolute perf-counter anchors precede each probe."""
    def __init__(self, receiver_node, case_directory):
        self.node = receiver_node
        self.directory = case_directory
        self.records = {}

    def _capture(self, phase, anchor_perf):
        before = time.perf_counter_ns()
        utc = time.time_ns()
        after = time.perf_counter_ns()
        anchor = int(anchor_perf * 1e9)
        stamp = dict(perf_counter_ns=anchor, utc_lower_ns=utc - (after - anchor),
                     utc_upper_ns=utc - (before - anchor), clock_pair_span_ns=after - before)
        try:
            if self.node.proc is None or self.node.proc.poll() is not None:
                raise IdentityUnavailable('Receiver is not a live launcher-owned child')
            raw = sample(self.node.proc.pid)
        except Exception as exc:
            raw = dict(status='unqualified', reason=type(exc).__name__ + ': ' + str(exc))
        self.records[phase] = dict(anchor=stamp, raw=raw)

    def first_rpc(self, anchor_perf):
        self._capture('first_rpc', anchor_perf)

    def endpoint(self, anchor_perf):
        self._capture('endpoint', anchor_perf)

    def result(self):
        result = dict(status='unqualified', source='Windows GetThreadTimes USER CPU only',
                      probes=self.records, reason='No matched, bounded message-handler CPU interval')
        try:
            first, last = (self.records[name] for name in ('first_rpc', 'endpoint'))
            start, end = first['raw'], last['raw']
            a, b = first['anchor']['perf_counter_ns'], last['anchor']['perf_counter_ns']
            wall = (b - a) / 1e9
            if wall <= 0 or end.get('thread_status') != 'present' or not all(x.get('ownership_verified') for x in (start, end)):
                return result
            if end.get('thread_name') != 'b-msghand':
                return result
            if start.get('process_id') != end['process_id'] or start.get('process_created_100ns') != end['process_created_100ns']:
                return result
            if start.get('thread_status') == 'present':
                point = delta(start, end)['message_handler_user_seconds']
                if any(start[k] != end[k] for k in ('thread_id', 'thread_created_100ns', 'thread_name')):
                    return result
                q0 = start['accounting_tick_100ns'] / 1e7
                lag0 = (start['counter_query_finished_perf_counter_ns'] - a) / 1e9
                if start['counter_query_started_perf_counter_ns'] < a or lag0 < 0:
                    return result
                lower0, upper0 = max(0, start['thread_user_100ns'] / 1e7 - lag0 - q0), start['thread_user_100ns'] / 1e7 + q0
                source = 'matched-firstRPC-thread'
            elif start.get('thread_status') in ('absent', 'unknown'):
                # Missing initial CPU is zero only if birth is proved after the anchor.
                birth_ns = (end['thread_created_100ns'] - 116444736000000000) * 100
                qbirth = end['accounting_tick_100ns'] * 100
                absent_from_snapshot = (start.get('owned_thread_snapshot_complete') is True and
                    end['thread_id'] not in start.get('owned_thread_ids', []) and
                    start.get('thread_snapshot_started_perf_counter_ns', -1) >= a)
                if not absent_from_snapshot and birth_ns - qbirth < first['anchor']['utc_upper_ns']:
                    return result
                lower0 = upper0 = 0
                lag0 = 0
                point = end['thread_user_100ns'] / 1e7
                source = 'birth-after-firstRPC'
            else:
                return result
            q1 = end['accounting_tick_100ns'] / 1e7
            lag1 = (end['counter_query_finished_perf_counter_ns'] - b) / 1e9
            if end['counter_query_started_perf_counter_ns'] < b or lag1 < 0:
                return result
            lower1, upper1 = max(0, end['thread_user_100ns'] / 1e7 - lag1 - q1), end['thread_user_100ns'] / 1e7 + q1
            low, high = max(0, lower1 - upper0), min(wall, upper1 - lower0)
            if low > high:
                return result
            identity = dict(pid=end['process_id'], process_start_identity=str(end['process_created_100ns']),
                            unique_tid=end['thread_id'], thread_start_identity=str(end['thread_created_100ns']),
                            thread_name=end['thread_name'], counter_unit='100ns')
            result.update(status='qualified', source=source, user_cpu_seconds=min(high, max(low, point)),
                          user_cpu_interval_seconds=[low, high], identity=identity,
                          first_rpc_anchor=first['anchor'], endpoint_anchor=last['anchor'],
                          probe_lags=dict(first_rpc_seconds=lag0, endpoint_seconds=lag1),
                          reason=None)
        except (KeyError, ValueError, IdentityUnavailable) as exc:
            result['reason'] = type(exc).__name__ + ': ' + str(exc)
        return result


def selftest():
    child_code = """import ctypes,json,os,sys
k=ctypes.WinDLL('kernel32');k.GetCurrentThread.restype=ctypes.c_void_p
k.SetThreadDescription.argtypes=[ctypes.c_void_p,ctypes.c_wchar_p]
assert k.SetThreadDescription(k.GetCurrentThread(),'b-msghand')>=0
print('ready',flush=True);sys.stdin.readline()
x=1
for i in range(2000000):x=(x*6364136223846793005+1)&0xffffffffffffffff
print('done',flush=True);sys.stdin.readline()
"""
    child = subprocess.Popen([sys.executable, '-I', '-c', child_code], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        if child.stdout.readline().strip() != 'ready':
            raise IdentityUnavailable('Owned selftest child did not become ready')
        first = sample(child.pid)
        child.stdin.write('go\n');child.stdin.flush()
        if child.stdout.readline().strip() != 'done':
            raise IdentityUnavailable('Owned selftest workload failed')
        last = sample(child.pid)
        result = delta(first, last)
        if result['message_handler_user_seconds'] <= 0:
            raise IdentityUnavailable('Selftest did not observe positive user CPU')
        changed = dict(last, thread_created_100ns=last['thread_created_100ns'] + 1)
        try:
            delta(first, changed)
        except IdentityUnavailable:
            result['changed_birth_rejected'] = True
        else:
            raise AssertionError('Changed thread birth was accepted')
        try:
            sample(os.getpid())
        except IdentityUnavailable:
            result['nonchild_rejected'] = True
        else:
            raise AssertionError('Nonchild process was accepted')
        return result
    finally:
        if child.poll() is None:
            child.stdin.write('quit\n');child.stdin.flush()
        child.communicate(timeout=10)
        if child.returncode:
            raise IdentityUnavailable('Owned selftest child exited unsuccessfully')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--selftest', action='store_true', required=True)
    p.parse_args()
    print(json.dumps(selftest(), separators=(',', ':')))
