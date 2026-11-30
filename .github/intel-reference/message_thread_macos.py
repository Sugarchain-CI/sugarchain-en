"""Owned-child Darwin USER CPU proof using unique thread IDs and nanoseconds."""
import ctypes
from functools import lru_cache
import importlib.util
import json
import os
from pathlib import Path
import resource
import sys
import time

LIST_UNIQUE_IDS = 28  # XNU PROC_PIDLISTTHREADIDS; not reusable cthread_self handles.
THREAD_UNIQUE_INFO = 15  # Public PROC_PIDTHREADID64INFO.


class ThreadInfo(ctypes.Structure):
    _fields_ = [("user_ns", ctypes.c_uint64), ("system_ns", ctypes.c_uint64)] + [
        (name, ctypes.c_int32) for name in ("cpu_usage", "policy", "run_state", "flags", "sleep_time", "curpri", "priority", "maxpriority")
    ] + [("name", ctypes.c_char * 64)]


@lru_cache(maxsize=1)
def api():
    if sys.platform != "darwin" or ctypes.sizeof(ThreadInfo) != 112 or ThreadInfo.name.offset != 48:
        raise RuntimeError("Unsupported Darwin proc_threadinfo ABI")
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    function = library.proc_pidinfo
    function.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
    function.restype = ctypes.c_int
    spec = importlib.util.spec_from_file_location("thread_probe_process_birth", Path(__file__).parent / "frozen/resource_macos.py")
    birth = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(birth)
    return function, birth


def snapshot(process):
    if process.poll() is not None:
        raise RuntimeError("Owned receiver is not alive")
    function, birth = api()
    pid = process.pid
    identity = str(birth.sample(pid)["process_start_abstime"])
    values = (ctypes.c_uint64 * 512)()
    begin = time.perf_counter()
    count = function(pid, LIST_UNIQUE_IDS, 0, ctypes.byref(values), ctypes.sizeof(values))
    listed = time.perf_counter()
    if count <= 0 or count % 8 or count >= ctypes.sizeof(values):
        raise RuntimeError("Incomplete unique thread ID enumeration: " + str((count, ctypes.get_errno())))
    ids = [int(values[index]) for index in range(count // 8)]
    if not all(ids) or len(set(ids)) != len(ids):
        raise RuntimeError("Invalid unique thread ID enumeration")
    threads, errors = {}, {}
    for tid in ids:
        info = ThreadInfo()
        size = function(pid, THREAD_UNIQUE_INFO, tid, ctypes.byref(info), ctypes.sizeof(info))
        sampled = time.perf_counter()
        if size == ctypes.sizeof(info):
            threads[str(tid)] = {"name": bytes(info.name).decode("utf-8", errors="replace"),
                "user_ns": int(info.user_ns), "system_ns": int(info.system_ns),
                "run_state": int(info.run_state), "flags": int(info.flags), "sampled_perf": sampled}
        else:
            errors[str(tid)] = {"returned_bytes": size, "errno": ctypes.get_errno()}
    if process.poll() is not None or str(birth.sample(pid)["process_start_abstime"]) != identity:
        raise RuntimeError("Owned receiver identity changed during thread sampling")
    return {"pid": pid, "process_start_identity": identity, "complete_unique_ids": [str(tid) for tid in ids],
            "list_begin_perf": begin, "list_end_perf": listed, "probe_end_perf": time.perf_counter(),
            "threads": threads, "errors": errors, "counter_unit": "ns", "thread_id_kind": "system-wide unique64"}


class Observer:
    def __init__(self, node, directory):
        self.node = node
        self.directory = Path(directory)
        self.first = self.end = None
        self.first_anchor = self.end_anchor = None
        self.errors = []

    def first_rpc(self, anchor):
        self.first_anchor = anchor
        try:
            self.first = snapshot(self.node.proc)
        except Exception as exc:
            self.errors.append("firstRPC: " + type(exc).__name__ + ": " + str(exc))

    def endpoint(self, anchor):
        self.end_anchor = anchor
        try:
            self.end = snapshot(self.node.proc)
        except Exception as exc:
            self.errors.append("endpoint: " + type(exc).__name__ + ": " + str(exc))

    def result(self):
        result = {"status": "unqualified", "user_cpu_seconds": None, "user_cpu_interval_seconds": None,
                  "counter_unit": "ns", "thread_name": "b-msghand", "first_rpc_anchor_perf": self.first_anchor,
                  "endpoint_anchor_perf": self.end_anchor, "errors": self.errors,
                  "first_ids_complete": self.first is not None,
                  "whole_process_cpu_fallback": False, "api": {"list_unique_ids": 28, "unique_thread_info": 15}}
        try:
            if self.first is None or self.end is None or self.first_anchor is None or self.end_anchor is None:
                raise RuntimeError("Missing firstRPC or endpoint thread snapshot")
            if any(self.first[key] != self.end[key] for key in ("pid", "process_start_identity")):
                raise RuntimeError("Receiver process identity differs")
            targets = [(tid, row) for tid, row in self.end["threads"].items() if row["name"] == "b-msghand"]
            if len(targets) != 1:
                raise RuntimeError("Missing or ambiguous endpoint b-msghand")
            tid, finish = targets[0]
            start = self.first["threads"].get(tid)
            result["raw_counter_diagnostics"] = {"unique_tid": tid, "first": start, "endpoint": finish,
                "first_complete_unique_ids": self.first["complete_unique_ids"]}
            wall = self.end_anchor - self.first_anchor
            if wall <= 0:
                raise RuntimeError("Invalid RPC observation interval")
            origin = self.node.started
            if not 0 < origin <= self.first_anchor < self.end_anchor:
                raise RuntimeError("Missing or invalid parent pre-Popen lifetime anchor")
            if not self.first_anchor <= self.first["list_begin_perf"] <= self.first["list_end_perf"]:
                raise RuntimeError("First unique-ID enumeration predates the RPC anchor")
            if finish["sampled_perf"] < self.end_anchor:
                raise RuntimeError("Endpoint counter predates the endpoint anchor")
            initial_targets = [key for key, row in self.first["threads"].items() if row["name"] == "b-msghand"]
            if any(key != tid for key in initial_targets):
                raise RuntimeError("Message-handler role changed thread identity")
            rounding = 2e-6
            def at_anchor(row, anchor):
                if row["run_state"] not in (1, 2, 3, 4, 5):
                    raise RuntimeError("Unknown kernel thread state")
                if row["sampled_perf"] < anchor:
                    raise RuntimeError("Counter predates its observation anchor")
                reported = row["user_ns"] / 1e9
                lag = row["sampled_perf"] - anchor
                lifetime = anchor - origin
                if reported > row["sampled_perf"] - origin + rounding:
                    raise RuntimeError("Reported CPU exceeds single-thread wall lifetime")
                lower = max(0.0, reported - lag - rounding)
                upper = lifetime
                if row["run_state"] in (2, 3, 4):
                    upper = min(upper, reported + rounding)
                if not 0 <= lower <= upper:
                    raise RuntimeError("Invalid anchored lifetime/counter bounds")
                return [lower, upper], lag
            end_bounds, end_lag = at_anchor(finish, self.end_anchor)
            if start is not None:
                if start["sampled_perf"] < self.first["list_end_perf"]:
                    raise RuntimeError("First counter predates complete unique-ID enumeration")
                if finish["user_ns"] < start["user_ns"]:
                    raise RuntimeError("Thread USER CPU counter decreased")
                reported_delta = (finish["user_ns"] - start["user_ns"]) / 1e9
                start_bounds, start_lag = at_anchor(start, self.first_anchor)
                source = "matched-firstRPC-thread"
            elif tid not in self.first["complete_unique_ids"]:
                reported_delta = finish["user_ns"] / 1e9
                start_bounds = [0.0, 0.0]
                start_lag = 0.0
                source = "birth-after-firstRPC"
            else:
                raise RuntimeError("First unique ID exists but its starting counter is unavailable")
            lower, upper = max(0.0, end_bounds[0] - start_bounds[1]), min(wall, end_bounds[1] - start_bounds[0])
            if not 0 <= lower <= upper <= wall:
                raise RuntimeError("Anchored CPU difference interval is inconsistent")
            result.update(status="qualified", user_cpu_seconds=(lower + upper) / 2,
                user_cpu_interval_seconds=[lower, upper], first_ids_complete=True,
                point_kind="midpoint of proved interval, not exact USER delta",
                observed_reported_delta_seconds=reported_delta, checkpoint_user_bounds_seconds={"first": start_bounds, "endpoint": end_bounds},
                parent_pre_popen_perf=origin,
                source=source, identity={"pid": self.end["pid"], "process_start_identity": self.end["process_start_identity"],
                    "unique_tid": tid, "thread_name": "b-msghand", "counter_unit": "ns"}, first_complete_unique_ids=self.first["complete_unique_ids"],
                first_list_end_perf=self.first["list_end_perf"], first_counter=start, endpoint_counter=finish,
                probe_lags_seconds={"first": start_lag, "endpoint": end_lag}, wall_interval_seconds=wall)
        except Exception as exc:
            result["errors"] = self.errors + [type(exc).__name__ + ": " + str(exc)]
        self.directory.joinpath("message-handler-user-cpu.json").write_text(json.dumps(result, indent=2) + "\n")
        return result


def self_test():
    class OwnProcess:
        pid = os.getpid()
        def poll(self): return None
    first = snapshot(OwnProcess())
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    identify = library.pthread_threadid_np
    identify.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64))
    identify.restype = ctypes.c_int
    tid = ctypes.c_uint64()
    if identify(None, ctypes.byref(tid)) != 0 or str(tid.value) not in first["threads"]:
        raise RuntimeError("Unique-ID enumeration does not match pthread_threadid_np")
    before = resource.getrusage(resource.RUSAGE_SELF).ru_utime
    value = 1
    while resource.getrusage(resource.RUSAGE_SELF).ru_utime - before < 0.12:
        for index in range(32768): value = (value + index) & 0xffffffff
    after = resource.getrusage(resource.RUSAGE_SELF).ru_utime
    last = snapshot(OwnProcess())
    user = (last["threads"][str(tid.value)]["user_ns"] - first["threads"][str(tid.value)]["user_ns"]) / 1e9
    expected = after - before
    if expected < 0.12 or abs(user - expected) > 0.01 + expected * 0.2:
        raise RuntimeError("Thread ns counters do not agree with independent POSIX USER CPU")
    return {"status": "passed", "unique_thread_id": str(tid.value), "counter_unit": "ns",
            "thread_user_seconds": user, "independent_posix_user_seconds": expected, "api_sizes": {"threadinfo": ctypes.sizeof(ThreadInfo)}}


if __name__ == "__main__":
    print(json.dumps(self_test(), separators=(",", ":")))
